"""聊天桥：把 Slack / 飞书里的消息变成 hub 任务，把每一步产出回到讨论串里。

和平台无关。平台适配只需实现 Platform 的 post()，并在收到消息、按钮点击时
调用 Bridge.on_message() / Bridge.on_action()。

派活规则（@ 的顺序就是分工顺序）：
  @一个工人          → 它单独回答
  @两个工人          → 前一个写、后一个审（任务命中带确认关卡的路由时，审完还要人点按钮）
  @三个及以上        → 每个工人各自回答一遍
  没 @ 工人          → 按 routes.yaml 的关键词路由
在飞书里只有一个机器人，工人名写在任务开头即可，例如「codex claude 实现排序」。

共享记忆（三个工人共用一份）：
  记住：一句话       → 直接写入
  记忆               → 列出全部记忆和编号
  忘记 编号          → 删除一条
工人在回答里自己写入的记忆会单独发一条消息，带「删除」按钮。

切换模型：
  模型               → 列出每个工人当前用的模型，点按钮切换
  模型 claude opus   → 直接切换（写模型 ID、按钮文字或其中一段都行）
"""
from __future__ import annotations

import queue
import re
import threading
import traceback
from pathlib import Path
from typing import Callable

from hub import ROOT, Hub, task_id
from ledger import Ledger

ROLE = {"writer": "写稿", "reviewer": "评审", "agent": "回答"}
STATUS = {
    "completed": "✅ 完成",
    "waiting_human": "⏸️ 等你确认",
    "needs_human": "⚠️ 2 轮评审未通过，交给你决定",
    "hop_limit": "🛑 达到跳数上限",
    "error": "❌ 出错",
    "rejected": "🚫 已否决",
}
MAX_TEXT = 3500     # 单条消息里最多放多少字，完整内容在 runs/ 里
REMEMBER = re.compile(r"^(?:记住|remember)(?:\s*[:：]\s*|\s+)(.+)$", re.I | re.S)
FORGET = re.compile(r"^(?:忘记|删除记忆|forget)\s*[:：]?\s*`?([0-9a-f]{6})`?$", re.I)
LIST = re.compile(r"^(?:记忆|记忆列表|memory)$", re.I)
CONNECT = re.compile(r"^(?:接入|接入我的\s*AI|接入\s*agent|添加工人|add[\s-]?agent)$", re.I)
CONNECT_HELP = (
    "不只 claude、codex、gemini，别的 AI 也能接进来。在运行机器人的那台电脑上做：\n"
    "1. 打开 agent-hub 文件夹 → scripts，双击 **接入我的AI.command**\n"
    "2. 起个名字，再选它是哪一种：\n"
    "　· 本机的 Ollama 模型：从列表里选一个\n"
    "　· 有 API 的模型（DeepSeek、通义千问、智谱……）：贴密钥，从列表里选模型\n"
    "　· 其他命令行工具或自己的脚本：写一句运行命令\n"
    "3. 回到这里，用名字叫它就行，比如「qwen 帮我总结一下」\n\n"
    "它会先帮你测一次，通了才保存。不用重启机器人；密钥只存在那台电脑上。")
MODEL = re.compile(r"^(?:模型|切换模型|换模型|models?)(?:\s*[:：]?\s*([A-Za-z]+)[\s:：=]+(.+?))?\s*$", re.I)


def explain_error(note: str) -> str:
    """把常见的出错原因换成人话，原文附在后面。"""
    low = note.lower()
    if "quota" in low or "429" in low or "rate limit" in low:
        hint = "额度用完了。用的是免费额度（未付费）的话，一般第二天恢复；也可以先 @ 别的工人。"
    elif "not logged in" in low or "auth" in low or "login" in low:
        hint = "这个工人的 CLI 没登录，要在主机上重新登录。"
    elif "not supported when using codex with a chatgpt account" in low:
        hint = "这个模型用 ChatGPT 账号登录的 Codex 跑不了，发「模型」换回 Luna，或在主机上改用 API key 登录 Codex。"
    elif "超时" in note:
        hint = "工人太久没回，可能卡住或在排队重试。"
    else:
        hint = "出错了。"
    return f"{hint}\n原因：{note[:400]}"


class Platform:
    """平台适配的接口。agent=None 表示用总控自己的身份发。"""
    name = "base"
    allow_env = ""      # 白名单环境变量名

    def post(self, agent: str | None, thread: dict, title: str, text: str,
             buttons: str | None = None, forget: str | None = None,
             options: list | None = None) -> None:
        """buttons=任务号 时带「通过 / 否决」按钮；forget=记忆编号 时带「删除这条记忆」按钮；
        options 是若干行按钮，每个按钮 {"text", "act", "value", "primary"}（模型切换用）。"""
        raise NotImplementedError

    def user_ref(self, user: str) -> str:
        """在消息里怎么称呼一个用户；平台支持 @ 时覆盖。"""
        return user


def parse_agents(text: str, names: list[str], mentioned: list[str] = ()) -> tuple[list[str], str]:
    """返回 (按顺序去重的工人列表, 去掉工人名后的任务)。
    mentioned 是平台 @ 解析出来的工人；文本开头连续写的工人名也算。"""
    agents = []
    for a in mentioned:
        if a not in agents:
            agents.append(a)
    rest = text.strip()
    lower = {n.lower(): n for n in names}
    while True:
        m = re.match(r"([A-Za-z]+)[\s,，:：、]*", rest)
        if not m or m.group(1).lower() not in lower:
            break
        a = lower[m.group(1).lower()]
        if a not in agents:
            agents.append(a)
        rest = rest[m.end():]
    return agents, rest.strip()


def model_panel(hub: Hub) -> tuple[str, str, list]:
    """「模型」卡片：每个工人一行文字 + 一行按钮，当前用的那个按钮高亮。"""
    lines, rows = [], []
    for a, conf in hub.cfg["agents"].items():
        tag = f" · {conf['billing']}" if conf.get("billing") else ""
        lines.append(f"**{a}**：{hub.model_label(a)}{tag}")
        opts = conf.get("models") or {}
        if opts:
            rows.append([{"text": f"{a} · {k}", "act": "model", "value": f"{a}={v}",
                          "primary": v == conf.get("model")} for k, v in opts.items()])
    text = "\n".join(lines) + "\n\n点按钮切换，下一条消息起生效；也可以直接发「模型 claude opus」。"
    return "🧩 当前模型", text, rows


def plan(hub: Hub, task: str, agents: list[str]) -> list[dict]:
    """把 @ 了谁变成一个或多个路由字典。"""
    if not agents:
        return [hub.route(task)]
    if len(agents) == 2:
        writer, reviewer = agents
        chain = "write_review"
        base = hub.route(task)["chain"]       # 命中「发布」这类带确认关卡的链就沿用它
        roles = {s.get("role") for s in hub.cfg["chains"][base]["steps"]}
        if {"writer", "reviewer"} <= roles:
            chain = base
        return [{"name": f"chat-{chain}-{writer}-{reviewer}", "chain": chain,
                 "writer": writer, "reviewer": reviewer}]
    return [{"name": f"chat-{a}", "chain": "single", "agent": a} for a in agents]


class Bridge:
    def __init__(self, platform: Platform, root: Path = ROOT, state: Path | None = None,
                 mock: str | None = None, allowed: set[str] | None = None,
                 sync: bool = False, out: Callable[[str], None] = print,
                 memory_path: Path | None = None):
        self.p, self.root, self.state, self.mock = platform, root, state, mock
        self.memory_path = memory_path
        self.allowed = set(allowed or ())
        self.out = out
        self.threads = Ledger(Path(state or root) / "chat_threads.jsonl")   # task_id → 讨论串
        self.seen: set[str] = set()
        self.sync = sync      # 测试用：不起后台线程，直接执行
        self.q: queue.Queue = queue.Queue()
        if not sync:
            threading.Thread(target=self._loop, daemon=True).start()

    def hub(self) -> Hub:
        # 聊天里没有终端可问：ask=None，HUMAN_GATE 一律停下等按钮
        return Hub(root=self.root, state=self.state, mock=self.mock, ask=None,
                   out=lambda s: self.out(f"[{self.p.name}] {s}"), memory_path=self.memory_path)

    # ---------- 平台回调 ----------
    def on_message(self, msg_id: str, user: str, text: str, mentioned: list[str],
                   thread: dict) -> None:
        if msg_id in self.seen:     # 同一条消息 @ 了多个机器人会收到多次
            return
        self.seen.add(msg_id)
        if user not in self.allowed:
            self.p.post(None, thread, "未授权",
                        f"你的用户 ID 是 `{user}`。把它加到 `.env` 的 `{self.p.allow_env}` 里，"
                        "然后重启 `python hub.py serve`。")
            return
        hub = self.hub()
        if self._model_cmd(hub, text.strip(), thread):
            return
        if CONNECT.match(text.strip()):
            self.p.post(None, thread, "🔌 接入你自己的 AI", CONNECT_HELP)
            return
        agents, task = parse_agents(text, list(hub.cfg["agents"]), mentioned)
        if not task:
            self.p.post(None, thread, "用法",
                        "@ 一个工人：它单独回答\n@ 两个工人：前一个写、后一个审\n"
                        "@ 三个工人：各自回答\n后面直接写任务内容。\n"
                        "共享记忆：`记住：一句话`、`记忆`、`忘记 编号`。\n"
                        "切换模型：发 `模型`，点按钮。\n"
                        "接入自己的 AI：发 `接入`。")
            return
        if self._memory_cmd(hub, task, thread):
            return
        who = "、".join(agents) if agents else "按关键词路由"
        self.p.post(None, thread, "收到", f"{who}：{task[:200]}")
        self._submit(("run", thread, task, agents))

    def on_action(self, user: str, tid: str, act: str) -> str:
        """按钮点击。返回给点按钮的人看的提示。"""
        if user not in self.allowed:
            return "你没有权限确认这个任务"
        if act == "forget":     # 这里的 tid 是记忆编号；删除很快，直接做
            hit = self.hub().memory.forget(tid)
            return f"已删除记忆：{hit['text']}" if hit else "这条记忆已经不在了"
        if act == "model":      # tid 是「工人=模型 ID」
            agent, _, model = tid.partition("=")
            try:
                m = self.hub().set_model(agent, model)
            except ValueError as e:
                return str(e)
            return f"{agent} 已切换到 {self.hub().model_label(agent)}（{m}）"
        if act not in ("approve", "reject"):
            return "未知操作"
        self._submit(("decide", tid, act, user))
        return "已收到，处理中"

    def _model_cmd(self, hub: Hub, text: str, thread: dict) -> bool:
        """「模型」口令。处理了返回 True。"""
        m = MODEL.match(text)
        if not m:
            return False
        if m.group(1):
            try:
                mid = hub.set_model(m.group(1).lower(), m.group(2))
                self.p.post(None, thread, "🧩 已切换",
                            f"{m.group(1).lower()} → {hub.model_label(m.group(1).lower())}（`{mid}`），下一条消息起生效。")
            except ValueError as e:
                self.p.post(None, thread, "没切换", str(e))
            return True
        title, body, rows = model_panel(hub)
        self.p.post(None, thread, title, body, options=rows)
        return True

    def _memory_cmd(self, hub: Hub, task: str, thread: dict) -> bool:
        """「记住 / 记忆 / 忘记」三个口令。处理了返回 True。"""
        m = REMEMBER.match(task)
        if m:
            item, why = hub.memory.add(m.group(1), f"人 · {self.p.name}")
            if item:
                self.p.post(None, thread, "🧠 已记住", f"`{item['id']}` {item['text']}",
                            forget=item["id"])
            else:
                self.p.post(None, thread, "没记", why)
            return True
        if LIST.match(task):
            self.p.post(None, thread, "🧠 共享记忆",
                        hub.memory.listing() + "\n\n删除：`忘记 编号`")
            return True
        m = FORGET.match(task)
        if m:
            hit = hub.memory.forget(m.group(1))
            self.p.post(None, thread, "🗑️ 已删除记忆" if hit else "没找到",
                        hit["text"] if hit else f"没有编号为 `{m.group(1)}` 的记忆，发「记忆」看编号。")
            return True
        return False

    # ---------- 后台执行 ----------
    def _submit(self, job: tuple) -> None:
        if self.sync:
            self._do(job)
        else:
            self.q.put(job)

    def _loop(self) -> None:
        while True:
            self._do(self.q.get())

    def _do(self, job: tuple) -> None:
        try:
            if job[0] == "run":
                _, thread, task, agents = job
                for route in plan(self.hub(), task, agents):
                    self._run(thread, task, route)
            else:
                self._decide(*job[1:])
        except Exception as e:  # 不让一个任务的异常弄死整个服务
            self.out(traceback.format_exc())
            thread = job[1] if job[0] == "run" else self._thread_of(job[1])
            if thread:
                self.p.post(None, thread, "出错", f"{type(e).__name__}: {e}")

    def _thread_of(self, tid: str) -> dict | None:
        rec = self.threads.last(tid, "_thread")
        return rec["thread"] if rec else None

    def _run(self, thread: dict, task: str, route: dict, resumed: bool = False) -> None:
        tid = task_id(route["name"], task)
        self.threads.append(task_id=tid, step="_thread", platform=self.p.name,
                            thread=thread, task=task, route=route)
        posted = []
        hub = self.hub()

        def on_step(ev: dict) -> None:
            mock = " · mock" if ev["mock"] else ""
            note = f" · {ev['note']}" if ev.get("note") else ""
            model = "" if ev["mock"] else f" ({hub.model_label(ev['agent'])})"
            title = f"{ev['agent']}{model} · {ROLE.get(ev['role'], ev['role'])} 第{ev['round']}轮{mock}{note}"
            text = ev["text"] if len(ev["text"]) <= MAX_TEXT else \
                ev["text"][:MAX_TEXT] + f"\n…（已截断，完整内容在 runs/{tid}/）"
            self.p.post(ev["agent"], thread, title, text)
            for item in ev.get("memories", []):     # 工人自己写入的记忆：告诉人，并给删除入口
                self.p.post(ev["agent"], thread, "🧠 已记住", f"`{item['id']}` {item['text']}",
                            forget=item["id"])
            posted.append(ev)

        res = hub.run(task, route=route, on_step=on_step)
        status = res["status"]
        lines = [f"任务 `{tid}` · 路由 `{route['name']}`"]
        if not posted and not resumed:     # 点完「通过」后接着跑，不需要这句
            lines.append("账本里已有这些步骤的结果，没有重新调用工人。")
        if status == "completed":
            lines.append(f"最终稿在 `runs/{tid}/final.md`")
        if status == "error":
            lines.append(explain_error(res.get("note", "")))
        if status == "waiting_human":
            lines.append("看过上面的稿件后，点下面的按钮。")
        self.p.post(None, thread, STATUS.get(status, status), "\n".join(lines),
                    buttons=tid if status == "waiting_human" else None)

    def _decide(self, tid: str, act: str, user: str) -> None:
        rec = self.threads.last(tid, "_thread")
        if not rec:
            self.out(f"找不到任务 {tid} 的讨论串")
            return
        hub = self.hub()
        rc = hub.approve(tid) if act == "approve" else hub.reject(tid)
        if rc != 0:
            self.p.post(None, rec["thread"], "已处理过", f"任务 `{tid}` 当前没有在等确认。")
            return
        verb = "通过" if act == "approve" else "否决"
        self.p.post(None, rec["thread"], f"已{verb}", f"由 {self.p.user_ref(user)} 操作，" + ("继续执行。" if act == "approve" else "任务终止。"))
        self._run(rec["thread"], rec["task"], rec["route"], resumed=True)
