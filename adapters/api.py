"""接入「兼容 OpenAI 接口」的模型（DeepSeek、通义、智谱、LM Studio、Ollama 的 /v1……），不用写代码。

routes.yaml 里这样写：
  deepseek:
    adapter: api
    url: https://api.deepseek.com          # 接口地址，到 /chat/completions 之前为止
    model: deepseek-chat
    key_env: AGENTHUB_KEY_DEEPSEEK         # 密钥放在 .env 的这个变量里；本地模型不用密钥可以不写
    billing: 付费

密钥只从环境变量或 .env 里读，不写进 routes.yaml。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .base import Adapter, AdapterError, usage

ROOT = Path(__file__).resolve().parent.parent


def read_key(name: str, env_file: Path | None = None) -> str:
    """先看环境变量，再看 .env（机器人运行期间新加的密钥也能读到）。"""
    if not name:
        return ""
    if os.environ.get(name):
        return os.environ[name]
    f = env_file or ROOT / ".env"
    if f.is_file():
        for line in f.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip().strip('"').strip("'")
    return ""


def call(url: str, key: str = "", body: dict | None = None, timeout: int = 300) -> dict:
    """请求一次接口，返回 JSON；出错时把原因说成人话。"""
    headers = {"Content-Type": "application/json", "User-Agent": "agent-hub"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers),
                                    timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        why = {401: "密钥不对或没填", 403: "密钥没有权限", 404: "地址或模型名不对",
               429: "额度用完或请求太频繁"}.get(e.code, "接口报错")
        raise AdapterError(f"{why}（HTTP {e.code}）：{detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AdapterError(f"连不上 {url}：{getattr(e, 'reason', e)}") from e
    except ValueError as e:
        raise AdapterError(f"{url} 返回的不是 JSON，地址可能不对") from e


def list_models(url: str, key: str = "", timeout: int = 15) -> list[str]:
    """问接口有哪些模型；不支持就返回空列表。"""
    try:
        data = call(url.rstrip("/") + "/models", key, timeout=timeout).get("data") or []
        return sorted(str(m["id"]) for m in data if isinstance(m, dict) and m.get("id"))
    except (AdapterError, AttributeError, TypeError):
        return []


class ApiAdapter(Adapter):
    name = "api"
    url = ""
    key_env = ""

    def configure(self, conf: dict) -> None:
        self.url = str(conf.get("url") or "").rstrip("/")
        self.key_env = str(conf.get("key_env") or "")
        self.binary = self.url

    def available(self) -> bool:
        return bool(self.url)

    def run(self, prompt: str, cwd: str | None = None, timeout: int = 300) -> dict[str, Any]:
        if not self.model:
            raise AdapterError("routes.yaml 里这个工人没写 model")
        key = read_key(self.key_env, Path(cwd) / ".env" if cwd else None) or read_key(self.key_env)
        if self.key_env and not key:
            raise AdapterError(f".env 里没有 {self.key_env}，先把密钥填进去")
        out = call(self.url + "/chat/completions", key,
                   {"model": self.model, "messages": [{"role": "user", "content": prompt}]}, timeout)
        try:
            text = (out["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as e:
            raise AdapterError(f"接口返回的格式不认识：{str(out)[:300]}") from e
        if not text:
            raise AdapterError("接口没有返回任何内容")
        u = out.get("usage") or {}
        return {"text": text, "usage": usage(u.get("prompt_tokens"), u.get("completion_tokens")), "raw": out}
