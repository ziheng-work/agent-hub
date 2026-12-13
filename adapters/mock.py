"""离线假工人：不调用任何 CLI，输出确定，方便 demo 和测试。

评审行为由环境变量 AGENT_HUB_MOCK_REVIEW 控制：
  revise_once（默认）第 1 轮打回、第 2 轮通过
  approve            总是通过
  reject             总是打回（用来演示 2 轮上限）
"""
from __future__ import annotations

import os
import re

from .base import Adapter, usage


class MockAdapter(Adapter):
    is_mock = True

    def __init__(self, agent: str = "mock"):
        self.name = agent
        self.binary = agent

    def available(self) -> bool:
        return True

    def run(self, prompt: str, cwd: str | None = None, timeout: int = 300) -> dict:
        role = (re.search(r"^# ROLE: (\w+)", prompt, re.M) or [None, "agent"])[1]
        rnd = int((re.search(r"^# ROUND: (\d+)", prompt, re.M) or [None, "1"])[1])
        m = re.search(r"^## 任务\n(.+?)(?=\n## |\Z)", prompt, re.M | re.S)
        task = (m.group(1).strip() if m else "").splitlines()[0][:60] if m else ""

        if role == "reviewer":
            mode = os.environ.get("AGENT_HUB_MOCK_REVIEW", "revise_once")
            ok = mode == "approve" or (mode == "revise_once" and rnd >= 2)
            text = ("APPROVED\n稿件已按意见修改，可以采用。" if ok
                    else "REVISE\n1. 补充边界情况的说明。\n2. 给出一个可运行的例子。")
        elif rnd > 1:
            text = f"[mock:{self.name}] 第 {rnd} 稿：{task}\n已按评审意见补充边界情况和示例。"
        else:
            text = f"[mock:{self.name}] 第 1 稿：{task}\n这是离线模式生成的占位内容。"
        if os.environ.get("AGENT_HUB_MOCK_MEMORY"):     # 测试用：假工人也写一条记忆
            text += "\nMEMORY: " + os.environ["AGENT_HUB_MOCK_MEMORY"]
        return {
            "text": text,
            "usage": usage(len(prompt) // 4, len(text) // 4),
            "raw": {"mock": True, "agent": self.name, "role": role, "round": rnd},
        }
