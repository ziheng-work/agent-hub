"""Slack 接入：每个工人一个 Slack App（各有名字和头像），用 Socket Mode 连接，不需要公网地址。

环境变量（每个工人一组，没配的工人就不上线）：
  SLACK_CLAUDE_BOT_TOKEN=xoxb-...   SLACK_CLAUDE_APP_TOKEN=xapp-...
  SLACK_CODEX_BOT_TOKEN=...         SLACK_CODEX_APP_TOKEN=...
  SLACK_GEMINI_BOT_TOKEN=...        SLACK_GEMINI_APP_TOKEN=...
  SLACK_ALLOWED_USERS=U01ABCDEF     只有这些用户能派活、点按钮（逗号分隔）
  SLACK_STATUS_CHANNEL=C01ABCDEF    可选：在这个频道里放一条主机在线状态，每分钟更新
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

MENTION = re.compile(r"<@([A-Z0-9]+)>")


USER_REF = re.compile(r"&lt;@([UW][A-Z0-9]+)&gt;")


def escape(s: str) -> str:
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return USER_REF.sub(r"<@\1>", s)      # 保留 @用户，其余尖括号一律转义


def strip_buttons(blks: list[dict]) -> list[dict]:
    """点过按钮后把按钮那一行去掉，免得再点。"""
    return [b for b in blks if b.get("type") != "actions"]


def parse_mention(event: dict, bot_agents: dict[str, str]) -> dict | None:
    """把 app_mention 事件变成 on_message 的参数；机器人自己发的消息返回 None。"""
    if event.get("type") != "app_mention" or event.get("bot_id"):
        return None
    text = event.get("text", "")
    mentioned = [bot_agents[u] for u in MENTION.findall(text) if u in bot_agents]
    ts = event["ts"]
    return {"msg_id": f"{event['channel']}:{ts}", "user": event.get("user", ""),
            "text": MENTION.sub(" ", text), "mentioned": mentioned,
            "thread": {"channel": event["channel"], "ts": event.get("thread_ts") or ts}}


def blocks(title: str, text: str, buttons: str | None, forget: str | None = None,
           options: list | None = None) -> list[dict]:
    out = [{"type": "section",
            "text": {"type": "mrkdwn", "text": f"*{escape(title)}*\n{escape(text)}"[:2950]}}]
    for r, row in enumerate(options or []):    # 同一块里 action_id 不能重复，用 __序号 区分
        out.append({"type": "actions", "elements": [
            {"type": "button", "action_id": f"agenthub_{b['act']}__{r}_{i}",
             "text": {"type": "plain_text", "text": b["text"]}, "value": b["value"],
             **({"style": "primary"} if b.get("primary") else {})} for i, b in enumerate(row)]})
    if buttons:
        out.append({"type": "actions", "elements": [
            {"type": "button", "style": "primary", "action_id": "agenthub_approve",
             "text": {"type": "plain_text", "text": "通过"}, "value": buttons},
            {"type": "button", "style": "danger", "action_id": "agenthub_reject",
             "text": {"type": "plain_text", "text": "否决"}, "value": buttons},
        ]})
    if forget:
        out.append({"type": "actions", "elements": [
            {"type": "button", "action_id": "agenthub_forget",
             "text": {"type": "plain_text", "text": "删除这条记忆"}, "value": forget},
        ]})
    return out


HEARTBEAT_SEC = 60


def status_blocks(online: bool, now: float, since: float) -> list[dict]:
    """主机状态消息。时间用 Slack 的 <!date> 写，客户端会按看的人的时区显示，「几分钟前」也会自己走。"""
    ago = f"<!date^{int(now)}^{{ago}}|{time.strftime('%H:%M', time.localtime(now))}>"
    at = f"<!date^{int(since)}^{{date_short_pretty}} {{time}}|{time.strftime('%m-%d %H:%M', time.localtime(since))}>"
    if online:
        head = "🟢 *主机在线* 可以 @ 工人派活"
        body = (f"最后心跳：{ago}（每分钟更新一次）· 本次上线：{at}\n"
                f"如果「最后心跳」超过 2 分钟，说明主机已经离线（电脑休眠、关机、断网或服务退出），"
                "这时 @ 工人不会有回应，消息也不会补发。")
    else:
        head = "🔴 *主机离线* 服务已停止，@ 工人不会有回应"
        body = f"停止时间：{ago} · 上次上线：{at}\n在主机上运行 `python hub.py serve slack` 重新上线。"
    return [{"type": "section", "text": {"type": "mrkdwn", "text": head}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": body}]}]


class SlackPlatform(Platform):
    name = "slack"
    allow_env = "SLACK_ALLOWED_USERS"

    def __init__(self, agents: list[str]):
        from slack_sdk.socket_mode import SocketModeClient
        from slack_sdk.web import WebClient

        self.web, self.sockets, self.bot_agents = {}, {}, {}
        for a in agents:
            bot = os.environ.get(f"SLACK_{a.upper()}_BOT_TOKEN")
            app = os.environ.get(f"SLACK_{a.upper()}_APP_TOKEN")
            if not (bot and app):
                continue
            web = WebClient(token=bot)
            self.bot_agents[web.auth_test()["user_id"]] = a     # 机器人用户 ID → 工人
            self.web[a] = web
            self.sockets[a] = SocketModeClient(app_token=app, web_client=web)
        if not self.web:
            raise SystemExit("没有配置任何 Slack 机器人：在 .env 里填 SLACK_<工人>_BOT_TOKEN 和 "
                             "SLACK_<工人>_APP_TOKEN")
        self.default = next(iter(self.web))

    def post(self, agent, thread, title, text, buttons=None, forget=None, options=None) -> None:
        web = self.web.get(agent) or self.web[self.default]   # 没配机器人的工人由默认机器人代发
        web.chat_postMessage(channel=thread["channel"], thread_ts=thread["ts"],
                             text=f"{title}：{text}"[:3000],
                             blocks=blocks(title, text, buttons, forget, options))

    def user_ref(self, user: str) -> str:
        return f"<@{user}>"

    @staticmethod
    def _refresh_models(web, payload: dict, bridge: Bridge, reply: str) -> None:
        """点了模型按钮：把那条消息换成刷新后的模型面板。"""
        box = payload.get("container", {})
        title, text, rows = model_panel(bridge.hub())
        try:
            web.chat_update(channel=box["channel_id"], ts=box["message_ts"], text=title,
                            blocks=blocks(title, f"{text}\n\n✅ {reply}", None, options=rows))
        except Exception as e:
            print(f"[slack] 刷新模型面板失败：{type(e).__name__}")

    @staticmethod
    def _remove_buttons(web, payload: dict, note: str = "") -> None:
        box, msg = payload.get("container", {}), payload.get("message", {})
        blks = strip_buttons(msg.get("blocks", []))
        if note:
            blks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": escape(note)}]})
        try:
            web.chat_update(channel=box["channel_id"], ts=box["message_ts"],
                            text=msg.get("text", ""), blocks=blks)
        except Exception as e:      # 去不掉按钮不影响任务本身
            print(f"[slack] 去掉按钮失败：{type(e).__name__}")

    # ---------- 主机在线状态 ----------
    def _status(self, channel: str, state: Path, online: bool, since: float) -> None:
        """更新（没有就新发）频道里那条状态消息；消息位置存在 slack_status.json，重启后还改同一条。"""
        web = self.web[self.default]
        now = time.time()
        blks = status_blocks(online, now, since)
        text = "主机在线" if online else "主机离线"
        saved = json.loads(state.read_text()) if state.exists() else {}
        try:
            if saved.get("channel") == channel and saved.get("ts"):
                web.chat_update(channel=channel, ts=saved["ts"], text=text, blocks=blks)
                return
        except Exception:
            pass    # 原消息被删了之类：下面重新发一条
        ts = web.chat_postMessage(channel=channel, text=text, blocks=blks)["ts"]
        state.write_text(json.dumps({"channel": channel, "ts": ts}))

    def _heartbeat(self, channel: str, state: Path, since: float) -> None:
        while True:
            time.sleep(HEARTBEAT_SEC)
            try:
                self._status(channel, state, True, since)
            except Exception as e:      # 断网时更新失败：恢复后下一次会补上
                print(f"[slack] 心跳更新失败：{type(e).__name__}")

    def serve(self, bridge: Bridge) -> None:
        from slack_sdk.socket_mode.response import SocketModeResponse

        def handle(client, req):
            client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
            if req.type == "events_api":
                m = parse_mention(req.payload.get("event", {}), self.bot_agents)
                if m:
                    bridge.on_message(**m)
            elif req.type == "interactive" and req.payload.get("type") == "block_actions":
                for act in req.payload.get("actions", []):
                    if act.get("action_id", "").startswith("agenthub_"):
                        user = req.payload["user"]["id"]
                        kind = act["action_id"].removeprefix("agenthub_").split("__")[0]
                        reply = bridge.on_action(user, act["value"], kind)
                        if kind == "model" and user in bridge.allowed:
                            self._refresh_models(client.web_client, req.payload, bridge, reply)
                        elif user in bridge.allowed:
                            note = f"🗑️ {reply}（由 <@{user}> 操作）" if kind == "forget" else ""
                            self._remove_buttons(client.web_client, req.payload, note)

        for a, sock in self.sockets.items():
            sock.socket_mode_request_listeners.append(handle)
            sock.connect()
            print(f"[slack] {a} 已上线")

        channel = os.environ.get("SLACK_STATUS_CHANNEL", "").strip()
        state = Path(bridge.state or bridge.root) / "slack_status.json"
        since = time.time()
        if channel:
            self._status(channel, state, True, since)
            threading.Thread(target=self._heartbeat, args=(channel, state, since), daemon=True).start()
            print(f"[slack] 在线状态每 {HEARTBEAT_SEC} 秒更新一次")
        # 被正常停掉（Ctrl-C 或 kill）时把状态改成离线；断电、休眠来不及改，靠「最后心跳」的时间判断
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        try:
            threading.Event().wait()
        finally:
            if channel:
                try:
                    self._status(channel, state, False, since)
                    print("[slack] 已把状态改成离线")
                except Exception as e:
                    print(f"[slack] 改离线状态失败：{type(e).__name__}")
