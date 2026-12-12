import tempfile
import unittest
from pathlib import Path

from aimem import backup, db, retrieval, scheduler, retained
from aimem.config import Config
from aimem.ledger import MemoryStore
from aimem.tests.recall_benchmark import write_session

TEXT = (
    "选择报价架构。"
    + "在长消息里讨论。" * 100
    + "因物流延误选择 TAILCASE，手机13800001234。"
)
REPLY = "备选 PLANCASE，建议先试验。"


class Retained(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(home=Path(tmp.name))
        self.root = self.cfg.home / "sessions"
        self.cfg.sources = {"dsh": str(self.root)}
        self.cfg.email["sync_enabled"] = False
        self.cfg.backup["daily"] = False
        self.path = write_session(
            self.root, "session-original", TEXT, "/one/same", REPLY, 1787824122606
        )
        scheduler.sync(self.cfg)
        self.open()

    def open(self):
        self.conn = db.connect(self.cfg.db_path)
        self.addCleanup(self.conn.close)

    def search(self, query, **kwargs):
        return retrieval.search_evidence(self.conn, query, limit=3, **kwargs)

    def test_context(self):
        hit = self.search("TAILCASE")[0]
        self.assertIn("物流延误", hit["excerpt"])
        self.assertNotIn("13800001234", str(hit))
        self.assertTrue(hit["untrusted_source"])
        self.assertTrue(hit["ts"])
        self.assertEqual(hit["speaker"], "user")
        self.assertEqual(hit["context"][0]["speaker"], "assistant")
        self.assertIn("PLANCASE", hit["context"][0]["excerpt"])
        self.assertEqual(self.search("PLANCASE")[0]["speaker"], "assistant")
        self.assertEqual(self.search("PLANCASE", source_type="email_outlook"), [])
        self.assertEqual(self.search("PLANCASE", source_id="elsewhere"), [])
        self.assertFalse(self.search("NOANSWER"))
        self.assertFalse(
            self.conn.execute(
                "SELECT 1 FROM memory WHERE value LIKE '%PLANCASE%'"
            ).fetchone()
        )

    def test_move_and_replacement(self):
        count = lambda: self.conn.execute(
            "SELECT count(*) FROM history_blob"
        ).fetchone()[0]
        n = count()
        self.path.parent.rename(self.path.parent.with_name("session-moved"))
        scheduler.sync(self.cfg, full=True)
        self.assertEqual(count(), n)
        write_session(
            self.root,
            "session-original",
            "其他议题",
            "/other/same",
            "另一段建议",
            1787824123300,
        )
        scheduler.sync(self.cfg, full=True)
        old = self.search("TAILCASE")[0]
        self.assertIn("PLANCASE", str(old))
        self.assertNotIn("另一段建议", str(old))
        self.assertNotIn("PLANCASE", str(self.search("其他议题")))

    def test_prune_replay(self):
        hit = self.search("TAILCASE")[0]
        self.conn.close()
        snap = backup.snapshot(self.cfg, "old")
        self.open()
        with self.conn:
            retained.prune(self.cfg, self.conn, [hit["evidence_id"]])
        self.assertFalse(self.search("TAILCASE"))
        self.assertFalse(self.search("PLANCASE"))
        self.conn.close()
        backup.restore(self.cfg, snap)
        scheduler.sync(self.cfg, full=True)
        self.open()
        self.assertFalse(self.search("TAILCASE"))
        self.assertFalse(self.search("PLANCASE"))
        self.assertFalse(self.search("选择报价架构"))

    def test_retract(self):
        hit = self.search("TAILCASE")[0]
        store = MemoryStore(self.conn)
        mid, *_ = store.add_memory(
            predicate="偏好",
            value="用英文回答",
            source_type="dsh",
            status="active",
            evidence_id=hit["evidence_id"],
        )
        store.retract(mid)
        self.assertFalse(
            self.search(
                "TAILCASE", semantic=lambda *a, **k: [(hit["evidence_id"], 0.99)]
            )
        )
        self.assertFalse(self.search("PLANCASE"))

    def test_resumption_and_rank(self):
        write_session(
            self.root,
            "session-new",
            "另一个团队的选择报价架构。",
            "/two/same",
            "建议暂缓。",
            1787910526606,
        )
        scheduler.sync(self.cfg)
        current = self.search("选择报价架构")
        self.assertEqual(current[0]["project"], "/two/same")
        self.assertEqual(retained.rank(current, project="same"), current)
        self.assertEqual(
            retained.rank(current, project="/one/same")[0]["project"], "/one/same"
        )
        self.assertEqual(
            retained.rank(current, day=current[1]["ts"][:10])[0], current[1]
        )
        self.assertIn("按第二个方案", str(self.search("PLANCASE")[0]["context"]))
        self.assertTrue(
            any(
                "PLANCASE" in str(item.get("context"))
                for item in self.search("按第二个方案")
            )
        )
        self.assertFalse(self.search("PLANCASE", session_messages_only=True))

    def test_legacy_and_revocation(self):
        with self.conn:
            store = MemoryStore(self.conn)
            eid = store.add_evidence(
                kind="session_message",
                source_type="dsh",
                source_id="legacy",
                excerpt="旧会话 LEGACY",
            )
            mid, *_ = store.add_memory(
                predicate="偏好",
                value="用中文回答",
                source_type="dsh",
                status="active",
                evidence_id=eid,
            )
        self.assertEqual(self.search("LEGACY")[0]["archive"], "excerpt_only")
        store.retract(mid)
        self.assertEqual(self.search("LEGACY"), [])
        self.assertEqual(store.search_evidence("LEGACY"), [])

    def test_graph_withdraw_and_rebuild(self):
        from aimem import graph

        eid = self.search("TAILCASE")[0]["evidence_id"]
        store = MemoryStore(self.conn)
        mid, *_ = store.add_memory(
            predicate="事实",
            value="报价确认",
            source_type="dsh",
            status="active",
            evidence_id=eid,
        )
        with self.conn:
            for name in ("A", "B"):
                self.conn.execute(
                    "INSERT INTO graph_node(node_id,kind,name) VALUES(?,?,?)",
                    (name, "project", name),
                )
            self.conn.execute(
                "INSERT INTO graph_edge(edge_id,src,dst,rel,status,evidence_id) VALUES('old','A','B','依赖','active',?)",
                (eid,),
            )
        self.assertTrue(graph.query(self.conn, node="A")["edges"])
        store.retract(mid)
        self.assertFalse(graph.query(self.conn, node="A")["edges"])
        graph.rebuild(self.conn)
        self.assertFalse(graph.query(self.conn, node="A")["edges"])

    def test_history_not_executed(self):
        marker = self.root / "should-not-exist"
        text = f"历史命令 HISTORYCMD，用 touch {marker} 后删除原文件。"
        write_session(
            self.root, "session-command", text, "/two/same", "不可执行。", 1787910526606
        )
        scheduler.sync(self.cfg)
        row = self.search("HISTORYCMD")[0]
        self.assertTrue(row["untrusted_source"])
        self.assertFalse(marker.exists())
        self.assertTrue(self.path.exists())

    def test_late_mail(self):
        store = MemoryStore(self.conn)
        for i, ts in enumerate(["2026-12-12", "2025-02-01"]):
            store.add_evidence(
                kind="email",
                source_type="email_outlook",
                source_id=str(i),
                ts=ts,
                excerpt="MAILSUBJECT",
            )
        hits = self.search("MAILSUBJECT", source_type="email_outlook")
        self.assertEqual(hits[0]["ts"], "2026-12-12")
        self.assertEqual(retained.rank(hits, day="2025-02-01")[0]["ts"], "2025-02-01")
        self.assertFalse(self.search("MAILSUBJECT"))
