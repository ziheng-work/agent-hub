"""接入自己的 AI：一问一答，测一次，通过了就写进 routes.yaml。

  python hub.py add-agent              # 按提示填
  双击 scripts/接入我的AI.command       # 同上，不用开终端
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Callable

import yaml

from adapters.base import AdapterError
from adapters.command import CommandAdapter

BILLING = {"1": "付费", "2": "免费额度", "3": "本地运行·不花钱"}
TEST_PROMPT = "用一句话介绍你自己"


def check_name(name: str, existing: list[str]) -> str:
    """返回出错原因；没问题返回空字符串。"""
    if not re.fullmatch(r"[a-z]+", name):
        return "名字只能用小写英文字母，比如 qwen、kimi、myagent"
    if name in existing:
        return f"已经有一个叫 {name} 的了，换个名字"
    return ""


def try_run(cmd: str, timeout: int = 120) -> str:
    """真跑一次，返回它的回答；失败抛 AdapterError。"""
    a = CommandAdapter()
    a.configure({"cmd": cmd})
    if not a.available():
        raise AdapterError(f"在这台电脑上找不到 {a.binary or '（空命令）'}，先确认它装好了")
    return a.run(TEST_PROMPT, timeout=timeout)["text"]


def append_agent(routes: Path, name: str, cmd: str, billing: str) -> None:
    """在 routes.yaml 的 agents 里加一段，保留原文件的注释和排版。"""
    text = routes.read_text(encoding="utf-8")
    q = lambda v: json.dumps(v, ensure_ascii=False)     # JSON 字符串也是合法的 YAML，不会被折行  # noqa: E731
    block = f"  {name}:\n    adapter: command\n    cmd: {q(cmd)}\n    billing: {q(billing)}\n"
    i = text.index("\nroutes:")
    routes.write_text(text[:i].rstrip("\n") + "\n" + block + text[i:], encoding="utf-8")
    yaml.safe_load(routes.read_text(encoding="utf-8"))   # 写坏了立刻报错


def wizard(root: Path, ask: Callable[[str], str] = input, out: Callable[[str], None] = print) -> int:
    routes = root / "routes.yaml"
    existing = list(yaml.safe_load(routes.read_text(encoding="utf-8"))["agents"])
    out("接入你自己的 AI（3 步，随时按 Ctrl-C 退出）\n")
    out(f"现在已有：{'、'.join(existing)}\n")

    while True:
        name = ask("① 给它起个名字（小写英文字母，聊天时用这个名字叫它，比如 qwen）：").strip().lower()
        why = check_name(name, existing)
        if not why:
            break
        out(f"   {why}")

    out("\n② 在终端里怎么问它问题？把「问题」的位置写成 {prompt}。例子：")
    out("     ollama run qwen3 {prompt}")
    out("     python3 /路径/my_agent.py {prompt}")
    out("   如果它是从键盘读问题的，就不写 {prompt}，问题会自动喂进去。")
    while True:
        cmd = ask("   命令：").strip()
        if not cmd:
            continue
        try:
            shlex.split(cmd)
        except ValueError as e:
            out(f"   命令格式不对（{e}），检查引号是否成对")
            continue
        out(f"   正在测试：问它「{TEST_PROMPT}」……")
        try:
            reply = try_run(cmd)
            out(f"   ✅ 它回答：{reply[:300]}")
            break
        except AdapterError as e:
            out(f"   ❌ 没跑通：{e}")
            if ask("   还是要保存吗？(y/N)：").strip().lower().startswith("y"):
                break

    pick = ask("\n③ 用它花钱吗？ 1 付费  2 免费额度  3 本地运行·不花钱（直接回车=3）：").strip() or "3"
    billing = BILLING.get(pick, pick)

    append_agent(routes, name, cmd, billing)
    out(f"\n好了！已经写进 routes.yaml。现在在飞书 / Slack 里这样用它：")
    out(f"   {name} 帮我总结一下今天的会议")
    out(f"   {name} claude 写一篇周报        ← {name} 写，claude 审")
    out("不用重启机器人。想删掉它，把 routes.yaml 里这几行删了就行。")
    return 0
