"""通知测试：起一个本地 HTTP 服务假装飞书 / Slack，不访问外网。"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import notifiers  # noqa: E402
from hub import Hub  # noqa: E402

RECEIVED = []


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        RECEIVED.append((self.path, body))
        reply = b"ok" if self.path == "/slack" else b'{"code":0,"msg":"success"}'
        if self.path == "/bad":
            reply = b'{"code":19021,"msg":"sign match fail"}'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *a):
        pass


class NotifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        RECEIVED.clear()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for k in ("FEISHU_WEBHOOK", "FEISHU_SECRET", "SLACK_WEBHOOK", "AGENT_HUB_MOCK_REVIEW"):
            self.addCleanup(os.environ.pop, k, None)
            os.environ.pop(k, None)

    def hub(self):
        return Hub(root=ROOT, state=self.tmp, mock="always", out=lambda s: None)

    def test_no_env_no_channels(self):
        self.assertEqual(self.hub().channels, [])

    def test_waiting_human_goes_to_both(self):
        os.environ.update(FEISHU_WEBHOOK=self.base + "/feishu", FEISHU_SECRET="s3",
                          SLACK_WEBHOOK=self.base + "/slack", AGENT_HUB_MOCK_REVIEW="approve")
        h = self.hub()
        self.assertEqual(h.run("发布更新说明")["status"], "waiting_human")
        self.assertEqual(sorted(p for p, _ in RECEIVED), ["/feishu", "/slack"])
        feishu = dict(RECEIVED)["/feishu"]
        self.assertIn("sign", feishu)
        self.assertIn("hub.py approve", feishu["card"]["elements"][0]["content"])
        self.assertIn("等你确认", dict(RECEIVED)["/slack"]["text"])
        # 重跑状态没变，不重复通知
        h.run("发布更新说明")
        self.assertEqual(len(RECEIVED), 2)

    def test_failure_does_not_break_task(self):
        os.environ["FEISHU_WEBHOOK"] = self.base + "/bad"
        h = self.hub()
        self.assertEqual(h.run("你好")["status"], "completed")
        e = [x for x in h.ledger.entries() if x.get("step") == "_notify"][0]
        self.assertEqual((e["status"], e["channel"]), ("failed", "feishu"))

    def test_dotenv_does_not_override(self):
        f = self.tmp / ".env"
        f.write_text("SLACK_WEBHOOK=from-file\n# 注释\nFEISHU_WEBHOOK='quoted'\n", encoding="utf-8")
        os.environ["SLACK_WEBHOOK"] = "from-env"
        notifiers.load_dotenv(f)
        self.assertEqual(os.environ["SLACK_WEBHOOK"], "from-env")
        self.assertEqual(os.environ["FEISHU_WEBHOOK"], "quoted")


if __name__ == "__main__":
    unittest.main()
