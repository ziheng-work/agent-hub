"""接入自己的 AI：一问一答，测一次，通过了就写进 routes.yaml。

  python hub.py add-agent              # 按提示填
  双击 scripts/接入我的AI.command       # 同上，不用开终端

三条路，选一条：
  1 本机的 Ollama 模型      —— 自动列出已下载的模型，选一个
  2 有 API 的模型           —— 选服务商（或贴接口地址）、贴密钥、选模型
  3 其他命令行工具 / 自己的脚本 —— 写一句运行命令
"""
from __future__ import annotations

import getpass
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Callable

import yaml

from adapters.api import ApiAdapter, list_models
from adapters.base import AdapterError
from adapters.command import CommandAdapter

BILLING = {"1": "付费", "2": "免费额度·未付费", "3": "本地运行·不花钱"}
TEST_PROMPT = "用一句话介绍你自己"
# 兼容 OpenAI 接口的服务商：名字 → 接口地址。不在表里的选「其他」自己贴地址。
SERVICES = [
    ("DeepSeek", "https://api.deepseek.com"),
    ("通义千问（阿里云百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ("智谱 GLM", "https://open.bigmodel.cn/api/paas/v4"),
    ("本机的 LM Studio", "http://localhost:1234/v1"),
]

Ask = Callable[[str], str]
Out = Callable[[str], None]


def check_name(name: str, existing: list[str]) -> str:
    """返回出错原因；没问题返回空字符串。"""
    if not re.fullmatch(r"[a-z]+", name):
        return "名字只能用小写英文字母，比如 qwen、kimi、myagent"
    if name in existing:
        return f"已经有一个叫 {name} 的了，换个名字"
    return ""


def try_run(cmd: str, timeout: int = 120) -> str:
    """真跑一次命令，返回它的回答；失败抛 AdapterError。"""
    a = CommandAdapter()
    a.configure({"cmd": cmd})
    if not a.available():
        raise AdapterError(f"在这台电脑上找不到 {a.binary or '（空命令）'}，先确认它装好了")
    return a.run(TEST_PROMPT, timeout=timeout)["text"]


def try_api(root: Path, url: str, model: str, key_env: str, timeout: int = 120) -> str:
    """真问一次接口，返回它的回答；失败抛 AdapterError。"""
    a = ApiAdapter()
    a.model = model
    a.configure({"url": url, "key_env": key_env})
    return a.run(TEST_PROMPT, cwd=str(root), timeout=timeout)["text"]


def ollama_models() -> list[str]:
    """本机 Ollama 已下载的模型名；没装 Ollama 返回空列表。"""
    if not shutil.which("ollama"):
        return []
    try:
        p = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.split()[0] for line in p.stdout.splitlines()[1:] if line.split()]


def save_key(root: Path, name: str, value: str) -> None:
    """把密钥写进 .env（只留在本机，.gitignore 已经排除了它）；同名的旧值会被换掉。"""
    f = root / ".env"
    old = f.read_text(encoding="utf-8").splitlines() if f.is_file() else []
    keep = [line for line in old if line.strip().partition("=")[0].strip() != name]
    f.write_text("\n".join(keep + [f"{name}={value}"]) + "\n", encoding="utf-8")
    f.chmod(0o600)


def append_agent(routes: Path, name: str, fields: dict) -> None:
    """在 routes.yaml 的 agents 里加一段，保留原文件的注释和排版。"""
    text = routes.read_text(encoding="utf-8")
    q = lambda v: json.dumps(v, ensure_ascii=False)     # JSON 字符串也是合法的 YAML，不会被折行  # noqa: E731
    block = f"  {name}:\n" + "".join(f"    {k}: {q(v)}\n" for k, v in fields.items() if v)
    i = text.index("\nroutes:")
    routes.write_text(text[:i].rstrip("\n") + "\n" + block + text[i:], encoding="utf-8")
    yaml.safe_load(routes.read_text(encoding="utf-8"))   # 写坏了立刻报错


def pick(ask: Ask, out: Out, title: str, options: list[str], other: str = "") -> int:
    """列出编号让人选，返回下标；选了「其他」返回 len(options)。"""
    out(title)
    for i, o in enumerate(options, 1):
        out(f"     {i}  {o}")
    if other:
        out(f"     {len(options) + 1}  {other}")
    top = len(options) + (1 if other else 0)
    while True:
        a = ask(f"   输入编号（1-{top}）：").strip()
        if a.isdigit() and 1 <= int(a) <= top:
            return int(a) - 1
        out("   没看懂，输入前面的数字就行")


def _keep_anyway(ask: Ask) -> bool:
    return ask("   还是要保存吗？(y/N)：").strip().lower().startswith("y")


def _via_ollama(ask: Ask, out: Out) -> dict | None:
    models = ollama_models()
    if not models:
        out("   这台电脑上没找到 Ollama，或者还没下载任何模型。")
        out("   先装 Ollama 并下载一个模型（比如在终端运行 ollama pull qwen3），再回来选这一项。")
        return None
    model = models[pick(ask, out, "   已下载的模型，选一个：", models)]
    cmd = f"ollama run {model} {{prompt}}"
    out(f"   正在测试：问它「{TEST_PROMPT}」……（第一次加载模型会慢一点）")
    try:
        out(f"   ✅ 它回答：{try_run(cmd, timeout=300)[:300]}")
    except AdapterError as e:
        out(f"   ❌ 没跑通：{e}")
        if not _keep_anyway(ask):
            return None
    return {"adapter": "command", "cmd": cmd, "billing": "本地运行·不花钱"}


def _via_api(root: Path, name: str, ask: Ask, out: Out, ask_secret: Ask) -> dict | None:
    i = pick(ask, out, "   是哪一家？", [s[0] for s in SERVICES], "其他（我有接口地址）")
    if i < len(SERVICES):
        url = SERVICES[i][1]
    else:
        out("   把接口地址贴进来。一般在服务商的「API 文档」里，叫 base URL，长得像 https://xxx/v1")
        url = ask("   接口地址：").strip().rstrip("/")
        url = re.sub(r"/chat/completions$", "", url)
    key_env = ""
    key = ask_secret("   把 API 密钥贴进来（输入时不显示；本机模型没有密钥就直接回车）：").strip()
    if key:
        key_env = f"AGENTHUB_KEY_{name.upper()}"
        save_key(root, key_env, key)
        out(f"   密钥已存进本机的 .env（变量名 {key_env}），不会进 routes.yaml，也不会上传。")
    found = list_models(url, key)
    if found:
        model = found[pick(ask, out, "   它有这些模型，选一个：", found[:30])]
    else:
        out("   没能自动列出模型。模型名在服务商的文档里，比如 deepseek-chat。")
        model = ask("   模型名：").strip()
    out(f"   正在测试：问它「{TEST_PROMPT}」……")
    try:
        out(f"   ✅ 它回答：{try_api(root, url, model, key_env)[:300]}")
    except AdapterError as e:
        out(f"   ❌ 没跑通：{e}")
        if not _keep_anyway(ask):
            return None
    return {"adapter": "api", "url": url, "model": model, "key_env": key_env}


def _via_command(ask: Ask, out: Out) -> dict | None:
    out("   在终端里怎么问它问题？把「问题」的位置写成 {prompt}。例子：")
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
            out(f"   ✅ 它回答：{try_run(cmd)[:300]}")
            return {"adapter": "command", "cmd": cmd}
        except AdapterError as e:
            out(f"   ❌ 没跑通：{e}")
            if _keep_anyway(ask):
                return {"adapter": "command", "cmd": cmd}


def wizard(root: Path, ask: Ask = input, out: Out = print, ask_secret: Ask = getpass.getpass) -> int:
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

    fields = None
    while fields is None:
        kind = pick(ask, out, "\n② 它是哪一种？", [
            "装在这台电脑上的 Ollama 模型（自动列出来让你选）",
            "有 API 的模型：DeepSeek、通义千问、智谱、LM Studio……（贴密钥、选模型）",
            "其他命令行工具，或你自己写的脚本（写一句运行命令）",
        ])
        if kind == 0:
            fields = _via_ollama(ask, out)
        elif kind == 1:
            fields = _via_api(root, name, ask, out, ask_secret)
        else:
            fields = _via_command(ask, out)

    if "billing" not in fields:
        opts = list(BILLING.values())
        fields["billing"] = opts[pick(ask, out, "\n③ 用它花钱吗？（会标在它每条回答的标题上）", opts)]

    append_agent(routes, name, fields)
    out("\n好了！已经写进 routes.yaml。现在在飞书 / Slack 里这样用它：")
    out(f"   {name} 帮我总结一下今天的会议")
    out(f"   {name} claude 写一篇周报        ← {name} 写，claude 审")
    out("不用重启机器人。想删掉它，把 routes.yaml 里这几行删了就行。")
    return 0
