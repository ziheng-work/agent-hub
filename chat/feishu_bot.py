"""飞书接入：一个自建应用机器人，用长连接收消息和卡片按钮，不需要公网地址。

飞书 SDK 的长连接一个进程只能跑一个应用，所以三个工人共用这个机器人，
每条回复用不同颜色的卡片标题区分是谁写的。工人名写在任务开头：
  @agent-hub codex claude 实现一个排序函数

环境变量：
  FEISHU_APP_ID=cli_...  FEISHU_APP_SECRET=...
  FEISHU_ALLOWED_USERS=ou_...    只有这些用户（open_id）能派活、点按钮（逗号分隔）
"""
from __future__ import annotations

import json
import os
import re

from .core import Bridge, Platform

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
         forget: str | None = None) -> dict:
    els = [{"tag": "markdown", "content": fix_inline_code(text[:3800])}]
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
    text = f"🗑️ {reply}" if kind == "forget" else f"已选择「{what}」：{reply}"
    c = card(None, "已处理", f"{text}\n由 <at id={user}></at> 操作", None)
    c["header"]["template"] = "grey"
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

    def post(self, agent, thread, title, text, buttons=None, forget=None) -> None:
        from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

        body = (ReplyMessageRequestBody.builder()
                .content(json.dumps(card(agent, title, text, buttons, forget), ensure_ascii=False))
                .msg_type("interactive").reply_in_thread(thread.get("in_thread", True)).build())
        resp = self.client.im.v1.message.reply(
            ReplyMessageRequest.builder().message_id(thread["root"]).request_body(body).build())
        if not resp.success():
            print(f"[feishu] 回复失败 {resp.code}: {resp.msg}")

    def serve(self, bridge: Bridge) -> None:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            P2CardActionTriggerResponse,
        )
        lark = self.lark

        def on_message(data) -> None:
            m = data.event.message
            if m.message_type != "text":
                return
            bridge.on_message(
                msg_id=m.message_id, user=data.event.sender.sender_id.open_id,
                text=clean_text(m.content, m.mentions), mentioned=[],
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
                resp["card"] = {"type": "raw", "data": done_card(kind, msg, user)}
            return P2CardActionTriggerResponse(resp)

        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_im_message_receive_v1(on_message)
                   .register_p2_card_action_trigger(on_card).build())
        print("[feishu] 正在连接…")
        lark.ws.Client(self.app_id, self.secret, event_handler=handler,
                       log_level=lark.LogLevel.INFO).start()
