"""聊天桥测试：用假平台记录每条发出的消息，不连 Slack / 飞书。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chat.core import Bridge, Platform, parse_agents  # noqa: E402
from chat.feishu_bot import STATUS_CMD, card, clean_text, done_card, fix_inline_code, status_card  # noqa: E402
from chat.slack_bot import blocks, parse_mention, status_blocks, strip_buttons  # noqa: E402

NAMES = ["claude", "codex", "gemini"]
ME = "U_ME"
THREAD = {"channel": "C1", "ts": "1.0"}


class FakePlatform(Platform):
    name = "fake"
    allow_env = "FAKE_ALLOWED"

    def __init__(self):
        self.posts = []

    def post(self, agent, thread, title, text, buttons=None, forget=None, options=None):
        self.posts.append({"agent": agent, "title": title, "text": text, "buttons": buttons,
                           "forget": forget, "options": options})


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for k in ("AGENT_HUB_MOCK_REVIEW", "AGENT_HUB_MOCK_MEMORY", "FEISHU_WEBHOOK", "SLACK_WEBHOOK"):
            os.environ.pop(k, None)
            self.addCleanup(os.environ.pop, k, None)
        self.p = FakePlatform()
        self.b = Bridge(self.p, state=self.tmp, mock="always", allowed={ME}, sync=True,
                        out=lambda s: None, memory_path=self.tmp / "memory.md")
        self.n = 0

    def say(self, text, mentioned=(), user=ME):
        self.n += 1
        self.b.on_message(f"m{self.n}", user, text, list(mentioned), THREAD)

    def test_model_panel_and_switch(self):
        self.say("模型")
        post = self.p.posts[-1]
        self.assertEqual(post["title"], "🧩 当前模型")
        self.assertIn("**claude**：Fable 5.2", post["text"])
        claude_row = post["options"][0]
        self.assertEqual([b["primary"] for b in claude_row][:2], [True, False])
        # 点按钮切到 Opus：存进 state 下的 models.json，下一个 Hub 读得到
        reply = self.b.on_action(ME, "claude=claude-opus-5-5", "model")
        self.assertIn("Opus 5.5", reply)
        self.assertEqual(self.b.hub().cfg["agents"]["claude"]["model"], "claude-opus-5-5")
        self.assertTrue((self.tmp / "models.json").exists())
        # 文字口令，写一段名字就行
        self.say("模型 codex 5.6")
        self.assertEqual(self.p.posts[-1]["title"], "🧩 已切换")
        self.assertEqual(self.b.hub().cfg["agents"]["codex"]["model"], "gpt-5.6-luna")
        self.say("模型 codex sol")
        self.assertEqual(self.p.posts[-1]["title"], "没切换")
        self.assertEqual(self.b.on_action("U_STRANGER", "claude=claude-sonnet-5-5", "model"),
                         "你没有权限确认这个任务")
        self.assertEqual(self.b.hub().cfg["agents"]["claude"]["model"], "claude-opus-5-5")

    def test_model_buttons_render(self):
        rows = [[{"text": "claude · Opus", "act": "model", "value": "claude=claude-opus-5-5",
                  "primary": True}]]
        btn = card(None, "t", "x", None, options=rows)["elements"][1]["actions"][0]
        self.assertEqual(btn["value"], {"agenthub": "model", "tid": "claude=claude-opus-5-5"})
        self.assertEqual(btn["type"], "primary")
        el = blocks("t", "x", None, options=rows)[1]["elements"][0]
        self.assertEqual(el["action_id"].removeprefix("agenthub_").split("__")[0], "model")

    def test_parse_agents(self):
        self.assertEqual(parse_agents("Codex, claude：实现排序", NAMES), (["codex", "claude"], "实现排序"))
        self.assertEqual(parse_agents("实现 claude 排序", NAMES, ["gemini"]),
                         (["gemini"], "实现 claude 排序"))     # 只认开头的工人名
        self.assertEqual(parse_agents("claude 随便", NAMES, ["claude"]), (["claude"], "随便"))

    def test_unauthorized_user_gets_their_id(self):
        self.say("claude 你好", user="U_STRANGER")
        self.assertEqual(len(self.p.posts), 1)
        self.assertIn("U_STRANGER", self.p.posts[0]["text"])
        self.assertFalse((self.tmp / "ledger.jsonl").exists())     # 没有调用任何工人

    def test_duplicate_delivery_runs_once(self):
        self.b.on_message("same", ME, "你好", ["claude"], THREAD)
        self.b.on_message("same", ME, "你好", ["codex"], THREAD)   # 第二个机器人收到同一条
        self.assertEqual([p["agent"] for p in self.p.posts], [None, "claude", None])

    def test_single_agent(self):
        self.say("你好", ["gemini"])
        self.assertEqual([p["agent"] for p in self.p.posts], [None, "gemini", None])
        self.assertIn("完成", self.p.posts[-1]["title"])

    def test_write_review_posts_as_each_agent(self):
        self.say("实现排序", ["codex", "claude"])
        agents = [p["agent"] for p in self.p.posts]
        self.assertEqual(agents, [None, "codex", "claude", "codex", "claude", None])
        self.assertIn("写稿 第1轮", self.p.posts[1]["title"])
        self.assertIn("评审 第2轮", self.p.posts[4]["title"])

    def test_three_agents_each_answer(self):
        self.say("起来干活了", ["claude", "codex", "gemini"])
        answered = [p["agent"] for p in self.p.posts if p["agent"]]
        self.assertEqual(answered, ["claude", "codex", "gemini"])

    def test_gate_buttons_then_approve(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "approve"
        self.say("发布更新说明", ["claude", "gemini"])    # 命中 publish → 带确认关卡的链
        last = self.p.posts[-1]
        self.assertIn("等你确认", last["title"])
        tid = last["buttons"]
        self.assertTrue(tid)
        self.assertEqual(self.b.on_action("U_STRANGER", tid, "approve"), "你没有权限确认这个任务")
        self.assertEqual(self.b.on_action(ME, tid, "approve"), "已收到，处理中")
        self.assertIn("完成", self.p.posts[-1]["title"])
        self.assertNotIn("没有重新调用工人", self.p.posts[-1]["text"])
        # 写和审没有重跑
        self.assertEqual(sum(1 for p in self.p.posts if p["agent"]), 2)

    def test_gate_reject(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "approve"
        self.say("发布更新说明", ["claude", "gemini"])
        self.b.on_action(ME, self.p.posts[-1]["buttons"], "reject")
        self.assertIn("已否决", self.p.posts[-1]["title"])

    def test_free_tier_note_and_error_hint(self):
        self.say("你好", ["gemini"])
        self.assertIn("免费额度·未付费", self.p.posts[1]["title"])
        self.say("你好", ["codex"])
        self.assertNotIn("免费额度", self.p.posts[-2]["title"])
        from chat.core import explain_error
        self.assertIn("额度用完了", explain_error("gemini（免费额度·未付费）：You have exhausted your daily quota"))
        self.assertIn("没登录", explain_error("claude 退出码 1: Not logged in"))

    def test_empty_task_shows_usage(self):
        self.say("claude", [])
        self.assertEqual(self.p.posts[-1]["title"], "用法")

    def test_memory_commands(self):
        self.say("claude 记住：发布日是周五")
        post = self.p.posts[-1]
        self.assertEqual(post["title"], "🧠 已记住")
        mid = post["forget"]
        self.assertFalse((self.tmp / "ledger.jsonl").exists())     # 口令不调用工人
        self.say("记住：发布日是周五")
        self.assertEqual(self.p.posts[-1]["text"], "已经记过了")
        self.say("claude 记忆")
        self.assertIn(mid, self.p.posts[-1]["text"])
        self.say("记住这个函数然后实现排序", ["claude"])           # 没有冒号或空格：是普通任务
        self.assertTrue((self.tmp / "ledger.jsonl").exists())
        self.say(f"忘记 {mid}")
        self.assertEqual(self.p.posts[-1]["title"], "🗑️ 已删除记忆")
        self.say(f"忘记 {mid}")
        self.assertEqual(self.p.posts[-1]["title"], "没找到")
        self.assertEqual(self.b.hub().memory.items(), [])

    def test_worker_memory_shared_and_delete_button(self):
        os.environ["AGENT_HUB_MOCK_MEMORY"] = "用户喜欢简短的回答"
        self.say("你好", ["codex"])
        note = [p for p in self.p.posts if p["forget"]]
        self.assertEqual([(p["agent"], p["title"]) for p in note], [("codex", "🧠 已记住")])
        self.assertNotIn("MEMORY:", " ".join(p["text"] for p in self.p.posts))   # 正文里摘掉了
        os.environ.pop("AGENT_HUB_MOCK_MEMORY")
        # 另一个工人的提示词里能看到这条记忆
        prompt = self.b.hub()._prompt("agent", 1, "x", {}, "", "")
        self.assertIn("用户喜欢简短的回答", prompt)
        mid = note[0]["forget"]
        self.assertEqual(self.b.on_action("U_STRANGER", mid, "forget"), "你没有权限确认这个任务")
        self.assertIn("已删除记忆", self.b.on_action(ME, mid, "forget"))
        self.assertEqual(self.b.on_action(ME, mid, "forget"), "这条记忆已经不在了")
        self.assertNotIn("用户喜欢简短的回答", self.b.hub()._prompt("agent", 1, "x", {}, "", ""))


class PlatformParsingTest(unittest.TestCase):
    def test_slack_mention(self):
        ev = {"type": "app_mention", "user": ME, "channel": "C1", "ts": "2.0",
              "text": "<@UCODEX> <@UCLAUDE> 实现排序 <@USOMEONE>"}
        m = parse_mention(ev, {"UCLAUDE": "claude", "UCODEX": "codex"})
        self.assertEqual(m["mentioned"], ["codex", "claude"])
        self.assertEqual(m["thread"], {"channel": "C1", "ts": "2.0"})
        self.assertEqual(m["text"].split(), ["实现排序"])
        self.assertIsNone(parse_mention({**ev, "bot_id": "B1"}, {}))

    def test_slack_blocks_escape_and_buttons(self):
        b = blocks("t", "a<b>&", "tid1")
        self.assertIn("a&lt;b&gt;&amp;", b[0]["text"]["text"])
        self.assertEqual([e["action_id"] for e in b[1]["elements"]],
                         ["agenthub_approve", "agenthub_reject"])

    def test_slack_and_feishu_forget_button(self):
        b = blocks("t", "x", None, "abc123")
        self.assertEqual(b[-1]["elements"][0]["action_id"], "agenthub_forget")
        self.assertEqual(strip_buttons(b), b[:1])
        c = card(None, "t", "x", None, "abc123")
        self.assertEqual(c["elements"][-1]["actions"][0]["value"], {"agenthub": "forget", "tid": "abc123"})

    def test_slack_status_blocks(self):
        on = json.dumps(status_blocks(True, 1700000060, 1700000000), ensure_ascii=False)
        self.assertIn("主机在线", on)
        self.assertIn("<!date^1700000060^{ago}|", on)     # 「几分钟前」由 Slack 客户端算
        self.assertIn("超过 2 分钟", on)
        self.assertIn("主机离线", json.dumps(status_blocks(False, 1700000060, 1700000000), ensure_ascii=False))

    def test_slack_user_ref_and_strip_buttons(self):
        b = blocks("已通过", "由 <@U0ABC> 操作 <script>", "t1")
        self.assertIn("<@U0ABC>", b[0]["text"]["text"])
        self.assertIn("&lt;script&gt;", b[0]["text"]["text"])
        self.assertEqual([x["type"] for x in strip_buttons(b)], ["section"])

    def test_feishu_text_and_card(self):
        mentions = [SimpleNamespace(key="@_user_1")]
        self.assertEqual(clean_text(json.dumps({"text": "@_user_1 codex 实现"}), mentions).split(),
                         ["codex", "实现"])
        c = card("codex", "标题", "内容", "tid1")
        self.assertEqual(c["header"]["template"], "indigo")
        self.assertEqual(c["elements"][1]["actions"][0]["value"], {"agenthub": "approve", "tid": "tid1"})

    def test_feishu_inline_code_outside_fences_only(self):
        s = "任务 `abc` 完成\n```python\nx = `y`\n```\n再看 `z`"
        self.assertEqual(fix_inline_code(s), "任务 **abc** 完成\n```python\nx = `y`\n```\n再看 **z**")

    def test_feishu_status_card(self):
        on, off = status_card(True, 1_800_000_000, 1_799_990_000), status_card(False, 1_800_000_000, 1_799_990_000)
        self.assertTrue(on["config"]["update_multi"])
        self.assertEqual((on["header"]["template"], off["header"]["template"]), ("green", "red"))
        self.assertIn("主机在线", on["header"]["title"]["content"])
        self.assertIn("serve feishu", off["elements"][0]["content"])
        self.assertTrue(STATUS_CMD.match(" 在线状态 ") and STATUS_CMD.match("状态"))
        self.assertFalse(STATUS_CMD.match("看看状态怎么样"))

    def test_feishu_done_card_has_no_buttons(self):
        d = done_card("reject", "已收到，处理中", "ou_x")
        self.assertEqual([e["tag"] for e in d["elements"]], ["markdown"])
        self.assertIn("「否决」", d["elements"][0]["content"])
        self.assertIn("<at id=ou_x></at>", d["elements"][0]["content"])


if __name__ == "__main__":
    unittest.main()
