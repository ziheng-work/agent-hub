"""Slack 接入：每个工人一个 Slack App（各有名字和头像），用 Socket Mode 连接，不需要公网地址。

环境变量（每个工人一组，没配的工人就不上线）：
  SLACK_CLAUDE_BOT_TOKEN=xoxb-...   SLACK_CLAUDE_APP_TOKEN=xapp-...
  SLACK_CODEX_BOT_TOKEN=...         SLACK_CODEX_APP_TOKEN=...
  SLACK_GEMINI_BOT_TOKEN=...        SLACK_GEMINI_APP_TOKEN=...
  SLACK_ALLOWED_USERS=U01ABCDEF     只有这些用户能派活、点按钮（逗号分隔）
"""
from __future__ import annotations

import os
import re
import threading

from .core import Bridge, Platform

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


def blocks(title: str, text: str, buttons: str | None, forget: str | None = None) -> list[dict]:
    out = [{"type": "section",
            "text": {"type": "mrkdwn", "text": f"*{escape(title)}*\n{escape(text)}"[:2950]}}]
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

    def post(self, agent, thread, title, text, buttons=None, forget=None) -> None:
        web = self.web.get(agent) or self.web[self.default]   # 没配机器人的工人由默认机器人代发
        web.chat_postMessage(channel=thread["channel"], thread_ts=thread["ts"],
                             text=f"{title}：{text}"[:3000],
                             blocks=blocks(title, text, buttons, forget))

    def user_ref(self, user: str) -> str:
        return f"<@{user}>"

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
                        kind = act["action_id"].removeprefix("agenthub_")
                        reply = bridge.on_action(user, act["value"], kind)
                        if user in bridge.allowed:
                            note = f"🗑️ {reply}（由 <@{user}> 操作）" if kind == "forget" else ""
                            self._remove_buttons(client.web_client, req.payload, note)

        for a, sock in self.sockets.items():
            sock.socket_mode_request_listeners.append(handle)
            sock.connect()
            print(f"[slack] {a} 已上线")
        threading.Event().wait()     # 一直挂着，Ctrl-C 退出
