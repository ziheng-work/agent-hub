"""只追加账本：一行一个 JSON，永不改写旧行。状态以每个步骤的最后一条记录为准。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)

    def append(self, **entry: Any) -> dict:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:   # 只用追加模式
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def entries(self, task_id: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue   # 写到一半被打断的坏行直接忽略
            if task_id is None or e.get("task_id") == task_id:
                out.append(e)
        return out

    def last(self, task_id: str, step: str, rnd: int | None = None) -> dict | None:
        for e in reversed(self.entries(task_id)):
            if e.get("step") == step and (rnd is None or e.get("round") == rnd):
                return e
        return None

    def done(self, task_id: str, step: str, rnd: int) -> dict | None:
        """该步骤该轮已完成则返回记录，用于重跑时跳过。"""
        e = self.last(task_id, step, rnd)
        return e if e and e.get("status") == "done" else None

    def hops(self, task_id: str) -> int:
        """该任务已经用掉的工人调用次数（跨多次运行累计）。"""
        return sum(1 for e in self.entries(task_id) if e.get("status") == "done")
