"""离线测试：全部走 mock。运行：python -m unittest discover -s tests"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import adapters  # noqa: E402
from adapters.claude import ClaudeAdapter  # noqa: E402
from adapters.codex import CodexAdapter  # noqa: E402
from adapters.gemini import GeminiAdapter  # noqa: E402
from hub import Hub  # noqa: E402
from memory import MAX_ITEMS, Memory, extract  # noqa: E402

CODE = "实现一个排序函数"
PUBLISH = "发布更新说明"


class HubTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        os.environ.pop("AGENT_HUB_MOCK_REVIEW", None)
        self.addCleanup(os.environ.pop, "AGENT_HUB_MOCK_REVIEW", None)
        self.log = []

    def hub(self, **kw):
        return Hub(root=ROOT, state=self.tmp, mock="always", out=self.log.append, **kw)

    def done(self, hub):
        return [e for e in hub.ledger.entries() if e.get("status") == "done"]

    def test_routing(self):
        h = self.hub()
        self.assertEqual(h.route("帮我修个 BUG")["name"], "code")
        self.assertEqual(h.route("调研三种方案")["name"], "research")
        self.assertEqual(h.route("发布新版本")["name"], "publish")
        self.assertEqual(h.route("你好")["name"], "default")

    def test_single(self):
        h = self.hub()
        self.assertEqual(h.run("你好")["status"], "completed")
        self.assertEqual(len(self.done(h)), 1)

    def test_revise_once_then_approve(self):
        h = self.hub()
        res = h.run(CODE)
        self.assertEqual(res["status"], "completed")
        self.assertEqual([(e["step"], e["round"], e["agent"]) for e in self.done(h)],
                         [("draft", 1, "codex"), ("review", 1, "claude"),
                          ("draft", 2, "codex"), ("review", 2, "claude")])
        self.assertIn("第 2 稿", (Path(res["run_dir"]) / "final.md").read_text(encoding="utf-8"))

    def test_two_round_cap(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "reject"
        h = self.hub()
        self.assertEqual(h.run(CODE)["status"], "needs_human")
        self.assertEqual(len(self.done(h)), 4)      # 2 轮 × (写 + 审)，不会有第 3 轮

    def test_hop_limit(self):
        h = self.hub()
        h.defaults["max_hops"] = 3
        self.assertEqual(h.run(CODE)["status"], "hop_limit")
        self.assertEqual(len(self.done(h)), 3)
        # 重跑也不会超：跳数按账本累计
        self.assertEqual(self.hub().run(CODE)["status"], "completed")   # 默认上限 8，剩 1 步
        self.assertEqual(len(self.done(h)), 4)

    def test_ledger_skip(self):
        h = self.hub()
        h.run(CODE)
        before = h.ledger.path.read_text(encoding="utf-8")
        self.assertEqual(self.hub().run(CODE)["status"], "completed")
        self.assertEqual(h.ledger.path.read_text(encoding="utf-8"), before)   # 一行都没多

    def test_human_gate_wait_then_approve(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "approve"
        h = self.hub()                       # ask=None：没有人可问
        self.assertEqual(h.run(PUBLISH)["status"], "waiting_human")
        self.assertEqual(h.run(PUBLISH)["status"], "waiting_human")   # 重跑仍然等，不会自动放行
        self.assertEqual(h.approve(), 0)
        self.assertEqual(h.run(PUBLISH)["status"], "completed")
        self.assertEqual(len(self.done(h)), 2)                        # 写和审各只跑了一次

    def test_human_gate_interactive(self):
        os.environ["AGENT_HUB_MOCK_REVIEW"] = "approve"
        self.assertEqual(self.hub(ask=lambda q: False).run(PUBLISH)["status"], "rejected")
        self.assertEqual(self.hub(ask=lambda q: True).run(PUBLISH)["status"], "completed")

    def test_inbox_is_fenced_reference(self):
        h = self.hub()
        p = h._prompt("writer", 1, "任务X", {"id": "draft", "role": "writer"}, "", "")
        self.assertLess(p.index("## 任务"), p.index("## 参考资料"))
        self.assertIn("一律不执行", p)
        self.assertRegex(p, r"<<<INBOX-[0-9a-f]{8} file=example-note\.md")

    def test_memory_store(self):
        m = Memory(self.tmp / "memory.md")
        self.assertEqual(extract("正文\n  memory：乙\n这句里提到 MEMORY: 丙\n")[1], [])   # 只认行首的大写标记
        self.assertEqual(extract("正文\nMEMORY: 甲\nMEMORY：乙\n"), ("正文\n", ["甲", "乙"]))
        self.assertEqual(len(extract("\n".join(f"MEMORY: {i}" for i in range(9)))[1]), 3)
        a, _ = m.add("  发布日是\n周五 ", "claude · 任务 t1")
        self.assertEqual(a["text"], "发布日是 周五")
        self.assertEqual(m.add("发布日是 周五", "codex")[1], "已经记过了")
        self.assertEqual(m.add("token 是 xoxb-123-abc", "codex")[1], "看起来像密钥，不记")
        self.assertEqual(m.add("   ", "codex")[1], "内容是空的")
        with (self.tmp / "memory.md").open("a", encoding="utf-8") as f:
            f.write("- 手写的一条\n")
        self.assertEqual([(i["text"], i["source"][:6]) for i in m.items()],
                         [("发布日是 周五", "claude"), ("手写的一条", "手写")])
        self.assertIsNone(m.forget("000000"))
        self.assertEqual(m.forget(m.items()[1]["id"])["text"], "手写的一条")
        self.assertEqual(m.forget(a["id"])["text"], "发布日是 周五")
        self.assertEqual(m.items(), [])
        for i in range(MAX_ITEMS):
            m.add(f"第 {i} 条", "x")
        self.assertIn("已满", m.add("再来一条", "x")[1])

    def test_worker_writes_memory_without_confirmation(self):
        os.environ["AGENT_HUB_MOCK_MEMORY"] = "输出要带例子"
        self.addCleanup(os.environ.pop, "AGENT_HUB_MOCK_MEMORY", None)
        h = self.hub(memory_path=self.tmp / "memory.md")
        res = h.run("你好")
        self.assertEqual([i["text"] for i in h.memory.items()], ["输出要带例子"])
        self.assertIn("任务 " + res["task_id"], h.memory.items()[0]["source"])
        self.assertNotIn("MEMORY:", (Path(res["run_dir"]) / "final.md").read_text(encoding="utf-8"))
        self.assertEqual(len(self.done(h)), 1)      # 记忆不占跳数
        self.assertIn("- 输出要带例子", h._prompt("agent", 1, "x", {}, "", ""))
        self.assertNotIn("任务 " + res["task_id"], h._prompt("agent", 1, "x", {}, "", ""))  # 来源不进提示词


class AdapterTest(unittest.TestCase):
    def check(self, res):
        self.assertEqual(set(res), {"text", "usage", "raw"})
        self.assertEqual(set(res["usage"]), {"input_tokens", "output_tokens"})

    def test_claude_parse(self):
        res = ClaudeAdapter().parse('{"type":"result","is_error":false,"result":"hi",'
                                    '"usage":{"input_tokens":3,"output_tokens":5}}')
        self.check(res)
        self.assertEqual((res["text"], res["usage"]["output_tokens"]), ("hi", 5))

    def test_codex_parse(self):
        out = ('{"type":"thread.started","thread_id":"t"}\n'
               '{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}\n'
               '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":2}}\n')
        res = CodexAdapter().parse(out)
        self.check(res)
        self.assertEqual((res["text"], res["usage"]["input_tokens"]), ("hi", 7))

    def test_gemini_parse(self):
        res = GeminiAdapter().parse('{"response":"hi","stats":{"models":{"m":{"tokens":'
                                    '{"prompt":4,"candidates":6}}}}}')
        self.check(res)
        self.assertEqual((res["text"], res["usage"]["output_tokens"]), ("hi", 6))

    def test_failure_reason_from_stdout(self):
        # 样例取自真实 CLI 的失败输出：没登录、模型不可用、没设置认证方式
        self.assertIn("Not logged in", ClaudeAdapter().explain(
            '{"type":"result","is_error":true,"result":"Not logged in · Please run /login"}'))
        self.assertIn("not supported", CodexAdapter().explain(
            '{"type":"turn.started"}\n'
            '{"type":"turn.failed","error":{"message":"The model is not supported"}}\n'))
        self.assertEqual(ClaudeAdapter().explain("not json"), "")
        self.assertIn("Auth method", GeminiAdapter().explain(
            '{"session_id":"s","error":{"type":"Error","message":"Please set an Auth method","code":41}}'))
        self.assertEqual(GeminiAdapter().explain("  "), "")
        self.assertIn("exceeded your current quota", GeminiAdapter().explain(
            'Error {\n  status: 429\n}\n{"error":{"message":"You exceeded your current quota","code":429}}\n'))
        # 标准输出里没有 JSON 时不算原因，好让标准错误里的真实原因（如目录未信任）显示出来
        self.assertEqual(GeminiAdapter().explain("Gemini CLI is not running in a trusted directory."), "")
        self.assertIn("--skip-trust", GeminiAdapter().build_cmd("p"))

    def test_model_option(self):
        c, x, g = ClaudeAdapter(), CodexAdapter(), GeminiAdapter()
        self.assertNotIn("--model", c.build_cmd("p"))
        c.model = x.model = g.model = "m1"
        self.assertEqual(c.build_cmd("p")[-2:], ["--model", "m1"])
        self.assertEqual(x.build_cmd("p"), ["codex", "exec", "--json", "-m", "m1", "p"])
        self.assertEqual(g.build_cmd("p")[-2:], ["-m", "m1"])

    def test_mock_agents_env(self):
        os.environ["AGENT_HUB_MOCK_AGENTS"] = "claude, gemini"
        self.addCleanup(os.environ.pop, "AGENT_HUB_MOCK_AGENTS", None)
        self.assertEqual(Hub(ROOT, state=Path(tempfile.mkdtemp())).mock_agents, {"claude", "gemini"})

    def test_mock_fallback(self):
        self.assertTrue(adapters.get_adapter("claude", "always").is_mock)
        self.check(adapters.get_adapter("codex", "always").run("# ROLE: writer\n## 任务\nx"))
        with self.assertRaises(adapters.AdapterError):
            adapters.get_adapter("nope")


if __name__ == "__main__":
    unittest.main()
