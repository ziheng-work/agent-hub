"""接入任意命令行 AI（自己的 agent、ollama、别家 CLI……），不用写代码。

routes.yaml 里这样写：
  myagent:
    adapter: command
    cmd: ollama run qwen3 {prompt}     # {prompt} 是问题放的位置；不写就从标准输入喂进去
    billing: 本地免费

命令把回答打印到标准输出就行，整段输出就是它的回答。可以用 {model} 代表当前选的模型。
"""
from __future__ import annotations

import shlex
import shutil
import subprocess
from typing import Any

from .base import Adapter, AdapterError, usage


class CommandAdapter(Adapter):
    name = "command"
    cmd: list[str] = []

    def configure(self, conf: dict) -> None:
        cmd = conf.get("cmd") or []
        self.cmd = shlex.split(cmd) if isinstance(cmd, str) else [str(c) for c in cmd]
        self.binary = self.cmd[0] if self.cmd else ""

    def available(self) -> bool:
        return bool(self.binary) and shutil.which(self.binary) is not None

    def build_cmd(self, prompt: str) -> list[str]:
        if not self.cmd:
            raise AdapterError("routes.yaml 里这个工人没写 cmd")
        model = self.model or ""
        return [c.replace("{prompt}", prompt).replace("{model}", model) for c in self.cmd]

    def parse(self, stdout: str) -> dict[str, Any]:
        text = stdout.strip()
        if not text:
            raise AdapterError(f"{self.binary} 没有输出任何内容")
        return {"text": text, "usage": usage(), "raw": stdout}

    def run(self, prompt: str, cwd: str | None = None, timeout: int = 300) -> dict[str, Any]:
        cmd = self.build_cmd(prompt)
        stdin = None if any("{prompt}" in c for c in self.cmd) else prompt
        try:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                               timeout=timeout, input=stdin if stdin is not None else "")
        except FileNotFoundError as e:
            raise AdapterError(f"{self.binary} 未安装或不在 PATH 里") from e
        except subprocess.TimeoutExpired as e:
            raise AdapterError(f"{self.binary} 超时（{timeout}s）") from e
        if p.returncode != 0:
            raise AdapterError(f"{self.binary} 退出码 {p.returncode}: {p.stderr.strip()[-500:]}")
        return self.parse(p.stdout)
