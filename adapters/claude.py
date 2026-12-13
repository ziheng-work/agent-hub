"""claude -p <prompt> --output-format json"""
from __future__ import annotations

import json

from .base import Adapter, AdapterError, NoOutput, usage


class ClaudeAdapter(Adapter):
    name = "claude"
    binary = "claude"

    def build_cmd(self, prompt: str) -> list[str]:
        cmd = ["claude", "-p", prompt, "--output-format", "json"]
        return cmd + ["--model", self.model] if self.model else cmd

    def parse(self, stdout: str) -> dict:
        raw = json.loads(stdout)
        # 新版本可能输出事件数组，取最后一个 result 事件
        if isinstance(raw, list):
            results = [e for e in raw if isinstance(e, dict) and e.get("type") == "result"]
            if not results:
                raise NoOutput("claude 输出里没有 result 事件")
            obj = results[-1]
        else:
            obj = raw
        if obj.get("is_error"):
            raise AdapterError(f"claude 返回错误: {str(obj.get('result'))[:300]}")
        u = obj.get("usage") or {}
        return {
            "text": obj.get("result") or "",
            "usage": usage(u.get("input_tokens"), u.get("output_tokens")),
            "raw": raw,
        }
