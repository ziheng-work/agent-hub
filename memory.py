"""共享记忆：shared/memory.md，一行一条，所有工人每次调用都会读到。

谁能写：人（命令行 remember、聊天里「记住：…」）和工人（输出末尾的 `MEMORY: 一句话`），
工人写入不需要人确认。谁能删：人（命令行 forget、聊天里「忘记 编号」或点「删除」按钮）。
编号由那一行的内容算出来，手写进文件的行也有编号。
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path

MARK = re.compile(r"^\s*MEMORY[:：]\s*(.+?)\s*$")
META = re.compile(r"\s*〔([^〔〕]*)〕$")
# 长得像密钥的内容一律不记（Slack、Google、OpenAI/Anthropic、GitHub 的常见前缀）
SECRET = re.compile(r"xox[abprs]-|xapp-|AIza[0-9A-Za-z_\-]{10}|sk-[A-Za-z0-9_\-]{16}|gh[pousr]_[A-Za-z0-9]{16}")
MAX_LEN = 200       # 单条最多多少字
MAX_PER_STEP = 3    # 工人一步最多写几条
MAX_ITEMS = 100     # 总条数上限，满了要先删再写
HEADER = ("# 共享记忆\n\n每次调用工人时，这个文件会原样拼进提示词。一行一条，"
          "用 `python hub.py memory` 查看编号，`python hub.py forget 编号` 删除。\n\n")
_lock = threading.Lock()


def extract(text: str) -> tuple[str, list[str]]:
    """把工人输出里的 `MEMORY: …` 行摘出来。返回 (去掉这些行的正文, 要记的内容)。"""
    keep, notes = [], []
    for line in text.splitlines():
        m = MARK.match(line)
        if m:
            notes.append(m.group(1))
        else:
            keep.append(line)
    return "\n".join(keep).rstrip() + ("\n" if text.endswith("\n") else ""), notes[:MAX_PER_STEP]


class Memory:
    def __init__(self, path: Path):
        self.path = Path(path)

    def items(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("- "):
                continue
            body = line[2:].strip()
            m = META.search(body)
            out.append({"id": hashlib.sha256(body.encode()).hexdigest()[:6], "line": line,
                        "text": META.sub("", body), "source": m.group(1) if m else "手写"})
        return out

    def add(self, text: str, source: str) -> tuple[dict | None, str]:
        """返回 (写入的条目, 没写入的原因)。重复、空、像密钥、已满都不写。"""
        text = re.sub(r"\s+", " ", text).strip().lstrip("-").strip()[:MAX_LEN]
        text = text.replace("〔", "(").replace("〕", ")")
        if not text:
            return None, "内容是空的"
        if SECRET.search(text):
            return None, "看起来像密钥，不记"
        with _lock:
            items = self.items()
            if any(i["text"] == text for i in items):
                return None, "已经记过了"
            if len(items) >= MAX_ITEMS:
                return None, f"记忆已满 {MAX_ITEMS} 条，先删掉一些"
            if not self.path.exists() or not self.path.read_text(encoding="utf-8").strip():
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(HEADER, encoding="utf-8")
            body = f"{text} 〔{source} · {time.strftime('%Y-%m-%d')}〕"
            with self.path.open("a", encoding="utf-8") as f:
                f.write(f"- {body}\n")
        return {"id": hashlib.sha256(body.encode()).hexdigest()[:6], "text": text, "source": source}, ""

    def forget(self, mid: str) -> dict | None:
        """按编号删一条，返回被删的条目；找不到返回 None。"""
        mid = mid.strip().strip("`").lower()
        with _lock:
            hit = next((i for i in self.items() if i["id"] == mid), None)
            if not hit:
                return None
            lines = self.path.read_text(encoding="utf-8").splitlines()
            lines.remove(hit["line"])
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        return hit

    def listing(self) -> str:
        items = self.items()
        if not items:
            return "共享记忆是空的"
        return "\n".join(f"`{i['id']}` {i['text']}（{i['source']}）" for i in items)
