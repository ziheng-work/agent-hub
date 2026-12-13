"""codex exec --json <prompt>：输出是 JSONL 事件流，一行一个事件。"""
from __future__ import annotations

import json

from .base import Adapter, AdapterError, NoOutput, usage


class CodexAdapter(Adapter):
    name = "codex"
    binary = "codex"

    def build_cmd(self, prompt: str) -> list[str]:
        cmd = ["codex", "exec", "--json"]
        return cmd + (["-m", self.model] if self.model else []) + [prompt]

    def parse(self, stdout: str) -> dict:
        events, texts, u, errors = [], [], {}, []
        for line in stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            events.append(ev)
            # 新格式：{"type":"item.completed","item":{"type":"agent_message","text":...}}
            item = ev.get("item") or {}
            if ev.get("type") == "item.completed" and item.get("type") == "agent_message":
                texts.append(item.get("text") or "")
            if ev.get("type") == "turn.failed":
                errors.append(str((ev.get("error") or {}).get("message") or "未知原因"))
            if ev.get("type") == "turn.completed":
                u = ev.get("usage") or u
            # 旧格式：{"msg":{"type":"agent_message","message":...}}
            msg = ev.get("msg") or {}
            if msg.get("type") == "agent_message":
                texts.append(msg.get("message") or "")
            if msg.get("type") == "token_count":
                u = (msg.get("info") or {}).get("total_token_usage") or u
        if not events:
            raise NoOutput("codex 没有输出任何 JSON 事件")
        if errors and not texts:
            raise AdapterError(f"codex 返回错误: {errors[-1][:300]}")
        return {
            "text": texts[-1] if texts else "",   # 最后一条 agent 消息是最终回答
            "usage": usage(u.get("input_tokens"), u.get("output_tokens")),
            "raw": events,
        }
