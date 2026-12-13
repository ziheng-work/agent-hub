"""gemini -p <prompt> --output-format json --skip-trust

无界面模式下，gemini 要求先信任工作目录才肯运行。--skip-trust 只信任本次运行的
工作目录（总控所在的项目目录），不写入 gemini 的信任列表，也不跳过工具权限确认。
"""
from __future__ import annotations

import json

from .base import Adapter, AdapterError, NoOutput, usage


class GeminiAdapter(Adapter):
    name = "gemini"
    binary = "gemini"

    def build_cmd(self, prompt: str) -> list[str]:
        cmd = ["gemini", "-p", prompt, "--output-format", "json", "--skip-trust"]
        return cmd + ["-m", self.model] if self.model else cmd

    def parse(self, stdout: str) -> dict:
        # 有些版本会在 JSON 前打印日志，从第一个 { 开始解析
        start = stdout.find("{")
        if start < 0:
            raise NoOutput("gemini 输出里没有 JSON")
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
