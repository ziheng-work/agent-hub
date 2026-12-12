"""gemini -p <prompt> --output-format json"""
from __future__ import annotations

import json

from .base import Adapter, AdapterError, usage


class GeminiAdapter(Adapter):
    name = "gemini"
    binary = "gemini"

    def build_cmd(self, prompt: str) -> list[str]:
        cmd = ["gemini", "-p", prompt, "--output-format", "json"]
        return cmd + ["-m", self.model] if self.model else cmd

    def parse(self, stdout: str) -> dict:
        # 有些版本会在 JSON 前打印日志，从第一个 { 开始解析
        start = stdout.find("{")
        if start < 0:
            raise AdapterError("gemini 输出里没有 JSON")
        raw = json.loads(stdout[start:])
        if raw.get("error"):
            err = raw["error"]
            msg = err.get("message") if isinstance(err, dict) else err
            raise AdapterError(f"gemini 返回错误: {str(msg)[:300]}")
        inp = out = 0
        for m in ((raw.get("stats") or {}).get("models") or {}).values():
            t = m.get("tokens") or {}
            inp += int(t.get("prompt") or 0)
            out += int(t.get("candidates") or 0)
        return {"text": raw.get("response") or "", "usage": usage(inp, out), "raw": raw}
