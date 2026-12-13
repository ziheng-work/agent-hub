"""三个 CLI 工人的统一入口。所有适配器的 run() 都返回 {text, usage, raw}。"""
from __future__ import annotations

from .api import ApiAdapter
from .base import Adapter, AdapterError
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .command import CommandAdapter
from .gemini import GeminiAdapter
from .mock import MockAdapter

REAL: dict[str, type[Adapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "gemini": GeminiAdapter,
    "command": CommandAdapter,     # 接入任意命令行 AI：routes.yaml 里写 cmd
    "api": ApiAdapter,             # 接入兼容 OpenAI 接口的模型：routes.yaml 里写 url 和 model
}


def get_adapter(name: str, mock: str = "auto", model: str | None = None,
                conf: dict | None = None) -> Adapter:
    """mock: auto=CLI 没装就用 mock | always=一律 mock | never=必须用真 CLI。"""
    if name not in REAL:
        raise AdapterError(f"未知适配器: {name}")
    if mock == "always":
        return MockAdapter(name)
    real = REAL[name]()
    real.model = model
    if hasattr(real, "configure"):
        real.configure(conf or {})
    if real.available():
        return real
    if mock == "never":
        raise AdapterError(f"{name} 未安装，且 mock=never")
    return MockAdapter(name)


__all__ = ["Adapter", "AdapterError", "MockAdapter", "REAL", "get_adapter"]
