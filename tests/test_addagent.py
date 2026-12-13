"""接入自己的 AI：通用命令适配器、写 routes.yaml、接入后能直接派活。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import addagent  # noqa: E402
from adapters import get_adapter  # noqa: E402
from adapters.base import AdapterError  # noqa: E402
from hub import Hub  # noqa: E402

PY = sys.executable
ECHO_ARG = f'{PY} -c "import sys; print(\'答：\' + sys.argv[1])" {{prompt}}'
ECHO_STDIN = f'{PY} -c "import sys; print(\'读到：\' + sys.stdin.read()[-9:])"'


class AddAgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        shutil.copy(ROOT / "routes.yaml", self.tmp / "routes.yaml")

    def test_command_adapter_prompt_as_arg_and_stdin(self):
        a = get_adapter("command", "never", None, {"cmd": ECHO_ARG})
        self.assertEqual(a.run("你好")["text"], "答：你好")
        b = get_adapter("command", "never", None, {"cmd": ECHO_STDIN})
        self.assertIn("读到：", b.run("用一句话介绍你自己")["text"])

    def test_missing_binary_is_explained(self):
        with self.assertRaises(AdapterError) as cm:
            addagent.try_run("no-such-agent-xyz {prompt}")
        self.assertIn("找不到", str(cm.exception))

    def test_name_rules(self):
        self.assertEqual(addagent.check_name("qwen", ["claude"]), "")
        self.assertIn("小写英文", addagent.check_name("qwen3", []))
        self.assertIn("已经有", addagent.check_name("claude", ["claude"]))

    def test_wizard_writes_routes_and_agent_works(self):
        answers = iter(["Claude", "qwen", ECHO_ARG, "3"])
        lines = []
        self.assertEqual(addagent.wizard(self.tmp, ask=lambda q: next(answers), out=lines.append), 0)
        self.assertTrue(any("✅" in x for x in lines))
        text = (self.tmp / "routes.yaml").read_text(encoding="utf-8")
        self.assertIn("# 按顺序匹配", text)        # 原来的注释还在
        hub = Hub(root=self.tmp, mock="never", out=lambda s: None, memory_path=self.tmp / "m.md")
        self.assertEqual(hub.cfg["agents"]["qwen"]["billing"], "本地运行·不花钱")
        res = hub.run("你好", route={"name": "chat-qwen", "chain": "single", "agent": "qwen"})
        self.assertEqual(res["status"], "completed")
        self.assertIn("本地运行·不花钱", hub.tags("qwen"))


if __name__ == "__main__":
    unittest.main()
