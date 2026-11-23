import tempfile
import unittest
from pathlib import Path

from aimem.config import Config
from aimem.email.backend import EmailBackend, EmailFull, EmailHit
from aimem.mcp_server import Api
from aimem.scheduler import sync

FIX = Path(__file__).parent / "fixtures"


class FakeEmailBackend(EmailBackend):
    def __init__(self):
        self.full = {
            "EID_A": EmailFull(entry_id="EID_A", subject="预算邮件",
                               sender="cfo@corp.com", received="2026-11-20 08:00",
                               body="我们决定明年预算给记忆系统立项。"),
            "EID_B": EmailFull(entry_id="EID_B", subject="普通周报",
                               sender="pm@corp.com", received="2026-11-21 09:00",
                               body="一切正常。"),
        }
        self.hits = [EmailHit(entry_id="EID_A", subject="预算邮件",
                              sender="cfo@corp.com", received="2026-11-20 08:00",
                              excerpt="我们决定…", folder="Inbox")]

    def search(self, query, folder="Inbox", days=30, limit=10):
        q = (query or "").lower()
        return [h for h in self.hits
                if not q or q in h.subject.lower() or q in h.excerpt.lower()][:limit]

    def read(self, entry_id, max_chars=8000):
        return self.full[entry_id]


def make_cfg(tmp):
    cfg = Config(home=Path(tmp))
    cfg.db_path = Path(tmp) / "memory.db"
    cfg.auto_promote_threshold = 0.85
    cfg.email["sync_enabled"] = False   # 测试不碰真实 Outlook COM
    cfg.email_auto_promote = False
    cfg.sources = {
        "claude_code": str(FIX / "claude_code"),
        "codex": str(FIX / "codex" / "sessions"),
        "kiro": str(FIX / "kiro" / "sessions"),
        "qoder": str(FIX / "qoder" / "projects"),
    }
    return cfg


class McpApiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        sync(cfg)
        self.cfg = cfg
        self.api = Api(cfg, email_factory=lambda: FakeEmailBackend())

    def test_memory_search_readonly_and_untrusted(self):
        r = self.api.memory_search("台账")
        self.assertTrue(r["results"])
        for hit in r["results"]:
            self.assertEqual(hit["status"], "active")
            for ev in hit["evidence"]:
                self.assertTrue(ev["untrusted_source"])
        self.assertIn("数据", r["note"])

    def test_memory_get(self):
        rows = self.api.memory_search("台账")["results"]
        m = self.api.memory_get(rows[0]["memory_id"])
        self.assertEqual(m["memory_id"], rows[0]["memory_id"])
        self.assertTrue(m["evidence"])

    def test_memory_graph(self):
        g = self.api.memory_graph(rel="偏好")
        self.assertTrue(g["edges"])
        kinds = {n["kind"] for n in g["nodes"]}
        self.assertIn("preference", kinds)

    def test_email_search_and_ingest_candidate_only(self):
        r = self.api.email_search("预算")
        self.assertEqual(len(r["results"]), 1)
        self.assertTrue(r["results"][0]["untrusted_source"])
        ing = self.api.email_ingest(["EID_A"])
        self.assertEqual(len(ing["ingested"]), 1)
        added = ing["ingested"][0]["added"]
        self.assertTrue(added)
        self.assertTrue(all(a["status"] == "candidate" for a in added))
        # 邮件记忆默认搜不到（只搜 active）
        r2 = self.api.memory_search("预算")
        self.assertFalse(any(a["value"].find("立项") >= 0 for a in
                             [x for x in r2["results"]]))
        # 待审里能找到
        r3 = self.api.store.search("立项", status="candidate")
        self.assertTrue(r3)

    def test_status(self):
        st = self.api.status()
        self.assertIn("counts", st)
        self.assertIn("last_sync", st)
        self.assertEqual(st["pending_review"], st["counts"].get("candidate", 0))

    def test_build_server_smoke(self):
        try:
            from mcp.server.fastmcp import FastMCP
        except ImportError:
            self.skipTest("mcp sdk not installed")
        from aimem.mcp_server import build_server
        server = build_server(self.api)
        self.assertIsNotNone(server)


if __name__ == "__main__":
    unittest.main()
