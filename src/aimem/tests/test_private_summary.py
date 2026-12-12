import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from aimem import llm, scheduler
from aimem.config import Config
from aimem.db import connect

RAW = [
    "13800001234",
    "11010519491231002X",
    "a@x.cn",
    "4111111111111111",
    "01012345678",
    "EA1234567",
    "H01234567",
    "京A12345",
    "13900001111",
]
FACT = "我决定报价系统依赖汇率服务，金额为42元"
TEXT = (
    FACT
    + "，客户甲"
    + "，".join(RAW[:-1])
    + "，客户乙"
    + RAW[-1]
    + "，客户甲+86 138-0000-1234"
)


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, data))
        if self.server.fail:
            self.send_error(503)
            return
        quote = data["messages"][1]["content"]
        if "entities" in data["messages"][0]["content"]:
            answer = {
                "entities": [
                    {"name": n, "kind": "系统", "quote": quote}
                    for n in ["报价系统", "汇率服务"]
                ],
                "relations": [
                    {
                        "src": "报价系统",
                        "dst": "汇率服务",
                        "rel": "依赖",
                        "quote": quote,
                    }
                ],
            }
        else:
            answer = [
                {
                    "predicate": "决策",
                    "value": FACT,
                    "confidence": 0.95,
                    "quote": quote,
                },
                {
                    "predicate": "事实",
                    "value": "伪造",
                    "confidence": 0.95,
                    "quote": "原句中没有这句话",
                },
            ]
        content = json.dumps(answer, ensure_ascii=False)
        result = (
            {"ok": True, "content": content}
            if self.path == "/chat"
            else {"choices": [{"message": {"content": content}}]}
        )
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


class PrivateSummary(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sessions = home / "sessions"
        path = sessions / "demo" / "session-001" / "session.jsonl"
        path.parent.mkdir(parents=True)
        events = [
            {
                "type": "session",
                "version": 4,
                "id": "11111111-2222-3333-4444-555555555555",
                "createdAt": 1787824088892,
                "cwd": "demo",
            },
            {
                "type": "user/message",
                "seq": 7,
                "time": "1787824122606",
                "data": {
                    "content": [{"type": "text", "text": TEXT}],
                    "source": {"kind": "user", "rpcId": "abc"},
                    "role": "user",
                    "id": "u1",
                },
            },
        ]
        path.write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
            encoding="utf8",
        )
        self.cfg = Config(home=home)
        self.cfg.db_path = home / "memory.db"
        self.cfg.sources = {"dsh": str(sessions)}
        self.cfg.email["sync_enabled"] = False
        self.cfg.llm = {"enabled": True, "allowed_sources": ["dsh"]}
        self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Receiver))
        self.server.seen = []
        self.server.fail = False
        thread = threading.Thread(
            target=self.server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "AIMEM_LLM_BRIDGE_URL": self.url,
                    "AIMEM_LLM_BRIDGE_TOKEN": "fake",
                    "AIMEM_LLM_MODEL": "fixture",
                    "AIMEM_LLM_PROVIDER": "test",
                    "NO_PROXY": "127.0.0.1",
                },
            )
        )
        llm.clear_cache()
        self.addCleanup(llm.clear_cache)

    def check_summary(self, route):
        stats = scheduler.sync(self.cfg, full=True)["llm"]
        self.assertEqual([r for r, _ in self.server.seen[-2:]], [route, route])
        for value in RAW:
            self.assertNotIn(value, str(self.server.seen))
        bodies = [r["messages"][1]["content"] for _, r in self.server.seen[-2:]]
        self.assertEqual(bodies[0], bodies[1])
        refs = re.findall(r"\[phone_[a-f0-9]+\]", bodies[0])
        self.assertEqual(len(refs), 3)
        self.assertEqual(refs[0], refs[2])
        self.assertNotEqual(refs[0], refs[1])
        self.assertIn(FACT, bodies[0])
        self.assertEqual(
            (stats["drafts"], stats["kg_entities"], stats["kg_relations"]), (1, 2, 1)
        )
        conn = connect(self.cfg.db_path)
        self.addCleanup(conn.close)
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM memory WHERE source_type LIKE 'llm:%' AND value=?",
                (FACT,),
            ).fetchone()[0],
            1,
        )
        n = len(self.server.seen)
        scheduler.sync(self.cfg, full=True)
        self.assertEqual(len(self.server.seen), n)

    def test_follow(self):
        self.check_summary("/chat")
        self.assertNotIn("model", self.server.seen[0][1])

    def test_pin(self):
        self.cfg.llm.update(provider="custom", model="chosen")
        self.check_summary("/chat")
        self.assertEqual(
            self.server.seen[0][1]["model"], {"provider": "custom", "model": "chosen"}
        )

    def test_direct_retry(self):
        os.environ.update(
            AIMEM_LLM_BRIDGE_URL="",
            AIMEM_LLM_BASE_URL=self.url,
            AIMEM_LLM_API_KEY="fake",
        )
        self.server.fail = True
        self.assertEqual(scheduler.sync(self.cfg)["llm"]["errors"], 1)
        self.server.fail = False
        self.check_summary("/chat/completions")

    def test_block(self):
        with patch("aimem._privacy_rules.Scope.mask", side_effect=RuntimeError(RAW[0])):
            result = scheduler.sync(self.cfg)["llm"]
        self.assertEqual(result["errors"], 1)
        self.assertNotIn(RAW[0], str(result))
        self.assertFalse(self.server.seen)
        self.check_summary("/chat")
