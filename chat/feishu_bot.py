"""飞书接入：一个自建应用机器人，用长连接收消息和卡片按钮，不需要公网地址。

飞书 SDK 的长连接一个进程只能跑一个应用，所以三个工人共用这个机器人，
每条回复用不同颜色的卡片标题区分是谁写的。工人名写在任务开头：
  @agent-hub codex claude 实现一个排序函数

环境变量：
  FEISHU_APP_ID=cli_...  FEISHU_APP_SECRET=...
  FEISHU_ALLOWED_USERS=ou_...    只有这些用户（open_id）能派活、点按钮（逗号分隔）

主机在线状态：在想看状态的会话里给机器人发「在线状态」，它会在这里发一张状态卡片，
之后每分钟更新这同一张卡片；服务被正常停掉时改成离线。位置记在 feishu_status.json。
"""
from __future__ import annotations

import json
import os
import re
import signal
import threading
import time
from pathlib import Path

from .core import Bridge, Platform, model_panel

HEARTBEAT_SEC = 60
STATUS_CMD = re.compile(r"^\s*(在线)?状态\s*$")

COLOR = {"claude": "orange", "codex": "indigo", "gemini": "turquoise", None: "blue"}


def clean_text(content: str, mentions: list) -> str:
    """去掉消息里的 @机器人 占位符（@_user_1 这种）。"""
    text = json.loads(content or "{}").get("text", "")
    for m in mentions or []:
        text = text.replace(getattr(m, "key", "") or "", " ")
    return text


FENCE = re.compile(r"(```.*?```)", re.S)
INLINE = re.compile(r"`([^`\n]+)`")


def fix_inline_code(text: str) -> str:
    """飞书卡片不认行内代码，反引号会原样显示；代码块之外的改成加粗。"""
    parts = FENCE.split(text)
    return "".join(p if i % 2 else INLINE.sub(r"**\1**", p) for i, p in enumerate(parts))


def card(agent: str | None, title: str, text: str, buttons: str | None,
         forget: str | None = None, options: list | None = None) -> dict:
    els = [{"tag": "markdown", "content": fix_inline_code(text[:3800])}]
    for row in options or []:
        els.append({"tag": "action", "actions": [
            {"tag": "button", "type": "primary" if b.get("primary") else "default",
             "text": {"tag": "plain_text", "content": b["text"]},
             "value": {"agenthub": b["act"], "tid": b["value"]}} for b in row]})
    if buttons:
        els.append({"tag": "action", "actions": [
            {"tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": "通过"},
             "value": {"agenthub": "approve", "tid": buttons}},
            {"tag": "button", "type": "danger", "text": {"tag": "plain_text", "content": "否决"},
             "value": {"agenthub": "reject", "tid": buttons}},
        ]})
    if forget:
        els.append({"tag": "action", "actions": [
            {"tag": "button", "type": "default",
             "text": {"tag": "plain_text", "content": "删除这条记忆"},
             "value": {"agenthub": "forget", "tid": forget}},
        ]})
    return {"config": {"wide_screen_mode": True},
            "header": {"template": COLOR.get(agent, "blue"),
                       "title": {"tag": "plain_text", "content": title}},
            "elements": els}


def done_card(kind: str, reply: str, user: str) -> dict:
    """点过按钮后替换原卡片：去掉按钮，免得重复点。"""
    what = {"approve": "通过", "reject": "否决"}.get(kind)
    text = f"🗑️ {reply}" if kind == "forget" else f"已选择「{what}」"
    c = card(None, "已处理", f"{text}\n由 <at id={user}></at> 操作", None)
    c["header"]["template"] = "grey"
    return c


def status_card(online: bool, now: float, since: float) -> dict:
    """主机状态卡片。飞书卡片不会自己算「几分钟前」，所以写主机上的时钟时间。"""
    hm = time.strftime("%H:%M", time.localtime(now))
    at = time.strftime("%m-%d %H:%M", time.localtime(since))
    if online:
        title, color = "🟢 主机在线 · 可以派活", "green"
        text = (f"最后心跳：**{hm}**（每分钟更新一次）· 本次上线：{at}\n"
                "如果「最后心跳」比现在早 2 分钟以上，说明主机已经离线（电脑休眠、关机、断网或服务退出），"
                "这时发消息不会有回应，也不会补发。")
    else:
        title, color = "🔴 主机离线 · 发消息不会有回应", "red"
        text = f"停止时间：**{hm}** · 上次上线：{at}\n在主机上运行 python hub.py serve feishu 重新上线。"
    c = card(None, title, text, None)
    c["config"]["update_multi"] = True     # 只有共享卡片才能被后续更新
    c["header"]["template"] = color
    return c


class FeishuPlatform(Platform):
    name = "feishu"
    allow_env = "FEISHU_ALLOWED_USERS"

    def __init__(self):
        import lark_oapi as lark

        self.app_id = os.environ.get("FEISHU_APP_ID", "")
        self.secret = os.environ.get("FEISHU_APP_SECRET", "")
        if not (self.app_id and self.secret):
            raise SystemExit("没有配置飞书应用：在 .env 里填 FEISHU_APP_ID 和 FEISHU_APP_SECRET")
        self.lark = lark
        self.client = lark.Client.builder().app_id(self.app_id).app_secret(self.secret).build()

    def user_ref(self, user: str) -> str:
        return f"<at id={user}></at>"   # 卡片 markdown 里会显示成 @名字

    def post(self, agent, thread, title, text, buttons=None, forget=None, options=None) -> None:
        from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

        body = (ReplyMessageRequestBody.builder()
                .content(json.dumps(card(agent, title, text, buttons, forget, options), ensure_ascii=False))
                .msg_type("interactive").reply_in_thread(thread.get("in_thread", True)).build())
        resp = self.client.im.v1.message.reply(
            ReplyMessageRequest.builder().message_id(thread["root"]).request_body(body).build())
        if not resp.success():
            print(f"[feishu] 回复失败 {resp.code}: {resp.msg}")

    # ---------- 主机在线状态 ----------
    def _status(self, state: Path, online: bool, since: float, chat_id: str | None = None) -> None:
        """更新状态卡片；给了 chat_id（有人发了「在线状态」）就在那个会话里新发一张。"""
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest, CreateMessageRequestBody,
            PatchMessageRequest, PatchMessageRequestBody,
        )
        content = json.dumps(status_card(online, time.time(), since), ensure_ascii=False)
        saved = json.loads(state.read_text()) if state.exists() else {}
        if not chat_id and saved.get("message_id"):
            resp = self.client.im.v1.message.patch(
                PatchMessageRequest.builder().message_id(saved["message_id"]).request_body(
                    PatchMessageRequestBody.builder().content(content).build()).build())
            if resp.success():
                return
            chat_id = saved.get("chat_id")     # 原卡片被删了之类：在原会话里重发一张
        if not chat_id:
            return
        resp = self.client.im.v1.message.create(
            CreateMessageRequest.builder().receive_id_type("chat_id").request_body(
                CreateMessageRequestBody.builder().receive_id(chat_id).msg_type("interactive")
                .content(content).build()).build())
        if resp.success():
            state.write_text(json.dumps({"chat_id": chat_id, "message_id": resp.data.message_id}))
        else:
            print(f"[feishu] 发状态卡片失败 {resp.code}: {resp.msg}")

    def _heartbeat(self, state: Path, since: float) -> None:
        while True:
            time.sleep(HEARTBEAT_SEC)
            try:
                self._status(state, True, since)
            except Exception as e:      # 断网时更新失败：恢复后下一次会补上
                print(f"[feishu] 心跳更新失败：{type(e).__name__}")

    def serve(self, bridge: Bridge) -> None:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )
        lark = self.lark
        state = Path(bridge.state or bridge.root) / "feishu_status.json"
        since = time.time()

        def on_message(data) -> None:
            m = data.event.message
            if m.message_type != "text":
                return
            user, text = data.event.sender.sender_id.open_id, clean_text(m.content, m.mentions)
            if STATUS_CMD.match(text) and user in bridge.allowed:
                self._status(state, True, since, chat_id=m.chat_id)
                return
            bridge.on_message(
                msg_id=m.message_id, user=user, text=text, mentioned=[],
                # 群聊里回在话题中；单聊直接回复
                thread={"root": m.root_id or m.message_id, "in_thread": m.chat_type == "group"})

        def on_card(data):
            v = data.event.action.value or {}
            if "agenthub" not in v:
                return P2CardActionTriggerResponse({})
            user, kind = data.event.operator.open_id, v["agenthub"]
            msg = bridge.on_action(user, v.get("tid", ""), kind)
            resp = {"toast": {"type": "info", "content": msg}}
            if user in bridge.allowed:
                if kind == "model":     # 换成刷新后的模型卡片，高亮跟着变
                    title, text, rows = model_panel(bridge.hub())
                    data = card(None, title, f"{text}\n\n✅ {msg}", None, options=rows)
                else:
                    data = done_card(kind, msg, user)
                resp["card"] = {"type": "raw", "data": data}
            return P2CardActionTriggerResponse(resp)

        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(on_message)
                   .register_p2_card_action_trigger(on_card).build())
        if state.exists():
            self._status(state, True, since)
            print(f"[feishu] 在线状态每 {HEARTBEAT_SEC} 秒更新一次")
        else:
            print("[feishu] 想看主机在线状态：在会话里给机器人发「在线状态」")
        threading.Thread(target=self._heartbeat, args=(state, since), daemon=True).start()
        # 被正常停掉（Ctrl-C 或 kill）时把状态改成离线；断电、休眠来不及改，靠「最后心跳」的时间判断
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        print("[feishu] 正在连接…")
        try:
            lark.ws.Client(self.app_id, self.secret, event_handler=handler,
                           log_level=lark.LogLevel.INFO).start()
        finally:
            try:
                self._status(state, False, since)
                print("[feishu] 已把状态改成离线")
            except Exception as e:
                print(f"[feishu] 改离线状态失败：{type(e).__name__}")
