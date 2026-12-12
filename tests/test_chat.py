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
from chat.feishu_bot import card, clean_text  # noqa: E402
from chat.slack_bot import blocks, parse_mention, strip_buttons  # noqa: E402

NAMES = ["claude", "codex", "gemini"]
ME = "U_ME"
THREAD = {"channel": "C1", "ts": "1.0"}


class FakePlatform(Platform):
    name = "fake"
    allow_env = "FAKE_ALLOWED"

    def __init__(self):
        self.posts = []

    def post(self, agent, thread, title, text, buttons=None):
        self.posts.append({"agent": agent, "title": title, "text": text, "buttons": buttons})


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for k in ("AGENT_HUB_MOCK_REVIEW", "FEISHU_WEBHOOK", "SLACK_WEBHOOK"):
            os.environ.pop(k, None)
            self.addCleanup(os.environ.pop, k, None)
        self.p = FakePlatform()
        self.b = Bridge(self.p, state=self.tmp, mock="always", allowed={ME}, sync=True,
                        out=lambda s: None)
        self.n = 0

    def say(self, text, mentioned=(), user=ME):
        self.n += 1
        self.b.on_message(f"m{self.n}", user, text, list(mentioned), THREAD)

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
        # 写和审没有重跑
        self.assertEqual(sum(1 for p in self.p.posts if p["agent"]), 2)

    def test_gate_reject(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "approve"
        self.say("发布更新说明", ["claude", "gemini"])
        self.b.on_action(ME, self.p.posts[-1]["buttons"], "reject")
        self.assertIn("已否决", self.p.posts[-1]["title"])

    def test_empty_task_shows_usage(self):
        self.say("claude", [])
        self.assertEqual(self.p.posts[-1]["title"], "用法")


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


if __name__ == "__main__":
    unittest.main()
