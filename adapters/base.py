"""适配器基类：把一个 CLI 包成 run(prompt) -> {text, usage, raw}。"""
from __future__ import annotations

import shutil
import subprocess
from typing import Any


class AdapterError(RuntimeError):
    """CLI 不存在、超时、非零退出或输出无法解析。"""


class NoOutput(AdapterError):
    """输出里根本没有可解析的内容：这时真正的原因多半在标准错误里。"""


def usage(input_tokens: Any = 0, output_tokens: Any = 0) -> dict[str, int]:
    return {"input_tokens": int(input_tokens or 0), "output_tokens": int(output_tokens or 0)}


class Adapter:
    name = "base"      # 适配器名
    binary = ""        # 可执行文件名
    is_mock = False
    model: str | None = None   # routes.yaml 里给这个工人指定的模型；None 用 CLI 自己的默认

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def build_cmd(self, prompt: str) -> list[str]:
        raise NotImplementedError

    def parse(self, stdout: str) -> dict[str, Any]:
        """把 CLI 的标准输出解析成 {text, usage, raw}。"""
        raise NotImplementedError

    def explain(self, stdout: str) -> str:
        """非零退出时，从标准输出或标准错误里找出 CLI 自己给的失败原因（没登录、模型不可用等）。"""
        if not stdout.strip():
            return ""
        try:
            self.parse(stdout)
        except NoOutput:
            return ""
        except AdapterError as e:
            return str(e)
        except Exception:
            pass
        return ""

    def run(self, prompt: str, cwd: str | None = None, timeout: int = 300) -> dict[str, Any]:
        cmd = self.build_cmd(prompt)
        try:
            # stdin 关掉，避免 CLI 等待输入；不加任何跳过权限确认的参数
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                               timeout=timeout, stdin=subprocess.DEVNULL)
        except FileNotFoundError as e:
            raise AdapterError(f"{self.binary} 未安装") from e
        except subprocess.TimeoutExpired as e:
            raise AdapterError(f"{self.binary} 超时（{timeout}s）") from e
        if p.returncode != 0:
            why = self.explain(p.stdout) or self.explain(p.stderr) or p.stderr.strip()[-500:]
            raise AdapterError(f"{self.binary} 退出码 {p.returncode}: {why}")
        try:
            return self.parse(p.stdout)
        except AdapterError:
            raise
        except Exception as e:  # 输出格式和预期不符
            raise AdapterError(f"{self.binary} 输出无法解析: {e}") from e
