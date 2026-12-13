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
        # 前面可能有日志（日志里也可能带花括号），依次从每个以 { 开头的行试着解析
        raw = None
        for start in [i for i in range(len(stdout)) if stdout[i] == "{" and (i == 0 or stdout[i - 1] == "\n")]:
            try:
                raw = json.loads(stdout[start:])
                break
            except json.JSONDecodeError:
                continue
        if raw is None:
            raise NoOutput("gemini 输出里没有 JSON")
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
