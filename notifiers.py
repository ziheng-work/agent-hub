"""把任务结果推送到飞书 / Slack 群机器人（incoming webhook）。

只用标准库。webhook 地址和签名密钥只从环境变量或 .env 读取，绝不写进仓库。
推送失败只打印并记账，不影响任务本身。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.request
from pathlib import Path

STATUS = {   # 状态 → (中文标题, 飞书卡片颜色, emoji)
    "completed":     ("已完成",        "green",  "✅"),
    "waiting_human": ("等你确认",      "orange", "⏸️"),
    "needs_human":   ("2 轮评审未通过", "red",    "⚠️"),
    "hop_limit":     ("达到跳数上限",   "red",    "🛑"),
    "error":         ("出错",          "red",    "❌"),
    "rejected":      ("已被人否决",     "grey",   "🚫"),
}


def load_dotenv(path: Path) -> None:
    """读取 KEY=VALUE 格式的 .env，不覆盖已有的环境变量。"""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _post(url: str, body: dict, timeout: int = 10) -> str:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _lines(ev: dict) -> list[tuple[str, str]]:
    rows = [("任务", ev["task"]), ("路由", ev["route"]), ("任务 ID", ev["task_id"])]
    if ev.get("note"):
        rows.append(("说明", ev["note"]))
    if ev["status"] == "waiting_human":
        rows.append(("下一步", f"python hub.py approve {ev['task_id']}"))
    return rows


class Feishu:
    """飞书自定义机器人。设置了签名校验时需要提供 secret。"""

    def __init__(self, url: str, secret: str = ""):
        self.url, self.secret = url, secret

    def payload(self, ev: dict) -> dict:
        title, color, emoji = STATUS.get(ev["status"], (ev["status"], "blue", "ℹ️"))
        md = "\n".join(f"**{k}**：{v}" for k, v in _lines(ev))
        body = {"msg_type": "interactive", "card": {
            "header": {"template": color,
                       "title": {"tag": "plain_text", "content": f"{emoji} agent-hub · {title}"}},
            "elements": [{"tag": "markdown", "content": md}],
        }}
        if self.secret:
            ts = str(int(time.time()))
            key = f"{ts}\n{self.secret}".encode()
            body["timestamp"] = ts
            body["sign"] = base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()
        return body

    def send(self, ev: dict) -> None:
        resp = json.loads(_post(self.url, self.payload(ev)) or "{}")
        code = resp.get("code", resp.get("StatusCode", 0))
        if code != 0:
            raise RuntimeError(f"飞书返回 {code}: {resp.get('msg') or resp.get('StatusMessage')}")


class Slack:
    """Slack Incoming Webhook。"""

    def __init__(self, url: str):
        self.url = url

    def payload(self, ev: dict) -> dict:
        title, _, emoji = STATUS.get(ev["status"], (ev["status"], "", "ℹ️"))
        fields = [{"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in _lines(ev)]
        return {"text": f"{emoji} agent-hub · {title}：{ev['task']}",   # 通知栏里显示的摘要
                "blocks": [
                    {"type": "header",
                     "text": {"type": "plain_text", "text": f"{emoji} agent-hub · {title}"}},
                    {"type": "section", "fields": fields[:10]},
                ]}

    def send(self, ev: dict) -> None:
        resp = _post(self.url, self.payload(ev))
        if resp.strip() != "ok":
            raise RuntimeError(f"Slack 返回: {resp[:200]}")


def build(cfg: dict | None) -> tuple[list, set]:
    """按 routes.yaml 的 notify 段建通知渠道；没配环境变量的渠道直接跳过。"""
    cfg = cfg or {}
    events = set(cfg.get("on") or STATUS)
    channels = []
    for ch in cfg.get("channels") or []:
        url = os.environ.get(ch.get("webhook_env", ""), "")
        if not url:
            continue
        if ch["type"] == "feishu":
            channels.append(Feishu(url, os.environ.get(ch.get("secret_env", ""), "")))
        elif ch["type"] == "slack":
            channels.append(Slack(url))
        else:
            raise ValueError(f"未知通知渠道: {ch['type']}")
    return channels, events
