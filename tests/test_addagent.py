"""接入自己的 AI：通用命令适配器、写 routes.yaml、接入后能直接派活。"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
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
        answers = iter(["Claude", "qwen", "3", ECHO_ARG, "3"])   # 名字重了→换名字→第 3 种→命令→不花钱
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

    def test_wizard_ollama_lists_models_to_pick(self):
        old = addagent.ollama_models, addagent.try_run
        addagent.ollama_models = lambda: ["qwen3:8b", "llama4"]
        addagent.try_run = lambda cmd, timeout=120: "我是本地模型"
        self.addCleanup(lambda: setattr(addagent, "ollama_models", old[0]) or setattr(addagent, "try_run", old[1]))
        answers = iter(["local", "1", "2"])                      # 名字→Ollama→第 2 个模型
        lines = []
        self.assertEqual(addagent.wizard(self.tmp, ask=lambda q: next(answers), out=lines.append), 0)
        conf = Hub(root=self.tmp, mock="never", out=lambda s: None,
                   memory_path=self.tmp / "m.md").cfg["agents"]["local"]
        self.assertEqual(conf["cmd"], "ollama run llama4 {prompt}")
        self.assertEqual(conf["billing"], "本地运行·不花钱")

    def test_wizard_api_saves_key_to_env_and_agent_works(self):
        seen = {}

        class Fake(BaseHTTPRequestHandler):
            def _send(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._send({"data": [{"id": "big-model"}, {"id": "small-model"}]})

            def do_POST(self):
                seen["auth"] = self.headers.get("Authorization")
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self._send({"choices": [{"message": {"content": "我是假模型"}}],
                            "usage": {"prompt_tokens": 3, "completion_tokens": 5}})

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}/v1"
        # 名字→第 2 种（API）→其他地址→贴地址→选第 2 个模型→付费
        answers = iter(["kimi", "2", str(len(addagent.SERVICES) + 1), url + "/chat/completions", "2", "1"])
        lines = []
        self.assertEqual(addagent.wizard(self.tmp, ask=lambda q: next(answers), out=lines.append,
                                         ask_secret=lambda q: "test-key-123"), 0)
        self.assertTrue(any("✅ 它回答：我是假模型" in x for x in lines))
        self.assertFalse(any("test-key-123" in x for x in lines))            # 密钥不回显
        routes = (self.tmp / "routes.yaml").read_text(encoding="utf-8")
        self.assertNotIn("test-key-123", routes)                              # 密钥不进 routes.yaml
        self.assertIn("AGENTHUB_KEY_KIMI=test-key-123", (self.tmp / ".env").read_text(encoding="utf-8"))
        hub = Hub(root=self.tmp, mock="never", out=lambda s: None, memory_path=self.tmp / "m.md")
        conf = hub.cfg["agents"]["kimi"]
        self.assertEqual((conf["adapter"], conf["url"], conf["model"]), ("api", url, "small-model"))
        res = hub.run("你好", route={"name": "chat-kimi", "chain": "single", "agent": "kimi"})
        self.assertEqual(res["status"], "completed")
        self.assertEqual(seen["auth"], "Bearer test-key-123")
        self.assertEqual(seen["body"]["model"], "small-model")

    def test_api_errors_are_explained(self):
        from adapters.api import ApiAdapter
        a = ApiAdapter()
        a.model = "m"
        a.configure({"url": "http://127.0.0.1:9", "key_env": ""})
        with self.assertRaises(AdapterError) as cm:
            a.run("hi", timeout=3)
        self.assertIn("连不上", str(cm.exception))
        a.configure({"url": "http://127.0.0.1:9", "key_env": "AGENTHUB_KEY_NOPE_XYZ"})
        with self.assertRaises(AdapterError) as cm:
            a.run("hi", cwd=str(self.tmp), timeout=3)
        self.assertIn(".env 里没有", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
