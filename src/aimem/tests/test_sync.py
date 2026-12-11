import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aimem import scheduler
from aimem.config import Config
from aimem.db import connect, init_db
from aimem.scheduler import sync
from aimem.ledger import MemoryStore

FIX = Path(__file__).parent / "fixtures"


def make_cfg(tmp):
    cfg = Config(home=Path(tmp))
    cfg.db_path = Path(tmp) / "memory.db"
    cfg.auto_promote_threshold = 0.85
    cfg.email["sync_enabled"] = False   # 测试不碰真实 Outlook COM   # 测试保留闸门语义
    cfg.email_auto_promote = False
    cfg.sources = {
        "claude_code": str(FIX / "claude_code"),
        "codex": str(FIX / "codex" / "sessions"),
        "kiro": str(FIX / "kiro" / "sessions"),
        "qoder": str(FIX / "qoder" / "projects"),
    }
    return cfg


class SyncTest(unittest.TestCase):
    def test_sync_promotes_confident_llm_candidates_only(self):
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        cfg.sources = {}
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="事实", value="高置信事实", status="candidate",
                         confidence=0.95, source_type="llm:test/model")
        store.add_memory(predicate="事实", value="边界事实", status="candidate",
                         confidence=0.9, source_type="llm:test/model")
        store.add_memory(predicate="事实", value="低置信事实", status="candidate",
                         confidence=0.89, source_type="llm:test/model")
        store.add_memory(predicate="事实", value="被驳回事实", status="rejected",
                         confidence=0.99, source_type="llm:test/model")
        store.add_memory(predicate="事实", value="被撤回事实", status="retracted",
                         confidence=0.99, source_type="llm:test/model")
        store.add_memory(predicate="决策", value="规则候选", status="candidate",
                         confidence=0.6, source_type="dsh")
        store.add_memory(predicate="事实", value="非模型高置信", status="candidate",
                         confidence=0.99, source_type="dsh")
        conn.commit()

        first = sync(cfg)
        self.assertEqual(first["promoted"], 2)
        rows = {r["value"]: dict(r) for r in conn.execute(
            "SELECT value, status, valid_from FROM memory")}
        self.assertEqual(rows["高置信事实"]["status"], "active")
        self.assertEqual(rows["边界事实"]["status"], "active")
        self.assertIsNotNone(rows["高置信事实"]["valid_from"])
        self.assertEqual(rows["低置信事实"]["status"], "candidate")
        self.assertEqual(rows["被驳回事实"]["status"], "rejected")
        self.assertEqual(rows["被撤回事实"]["status"], "retracted")
        self.assertEqual(rows["规则候选"]["status"], "candidate")
        # A non-LLM candidate above the boundary must not be touched by sync.
        self.assertEqual(rows["非模型高置信"]["status"], "candidate")
        self.assertEqual(first["counts"]["active"], 2)
        self.assertEqual(first["counts"]["candidate"], 3)
        second = sync(cfg)
        self.assertEqual(second["promoted"], 0)
        conn.close()

    def test_sync_promotes_facts_created_in_the_same_run(self):
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        cfg.llm = {"enabled": True, "allowed_sources": ["dsh"]}
        seen = {}

        def fake_pool(cfg_arg, tasks):
            seen["tasks"] = len(tasks)
            conn = connect(cfg_arg.db_path)
            try:
                MemoryStore(conn).add_memory(
                    predicate="事实", value="同轮抽出的事实", status="candidate",
                    confidence=0.95, source_type="llm:test/model")
            finally:
                conn.close()
            return {"status": "ok", "tasks": len(tasks), "drafts": 1}

        with mock.patch.object(scheduler, "_run_llm_pool", fake_pool), \
                mock.patch("aimem.llm.resolve", lambda *a, **k: {"bridge": True}):
            s = sync(cfg)
        self.assertGreater(seen.get("tasks", 0), 0, "fixture sessions must queue an LLM task")
        self.assertEqual(s["promoted"], 1)
        conn = connect(cfg.db_path)
        row = conn.execute("SELECT status FROM memory WHERE value='同轮抽出的事实'").fetchone()
        conn.close()
        self.assertEqual(row["status"], "active")

    def test_sync_idempotent(self):
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        s1 = sync(cfg)
        counts = s1["counts"]
        self.assertGreaterEqual(counts.get("active", 0), 3)   # 偏好0.85/身份0.9 自动生效
        self.assertGreaterEqual(counts.get("candidate", 0), 2)  # 决策0.8/事实0.75 待审
        conn = connect(cfg.db_path)
        store = MemoryStore(conn)
        # 中文检索可用
        self.assertTrue(store.search("台账"))
        ev = store.search_evidence("台账")
        self.assertTrue(ev)
        self.assertTrue(all(r["untrusted_source"] for r in ev))
        self.assertTrue(store.search("周会", status="candidate"))
        # 文件指纹表 + 工具统计
        files = conn.execute("SELECT COUNT(*) FROM files WHERE status='ok'").fetchone()[0]
        self.assertEqual(files, 4)
        tools = {r["tool"] for r in conn.execute("SELECT tool FROM tool_use_stat")}
        self.assertTrue({"Bash", "shell", "fsWrite"} <= tools)
        # 图谱已重建
        self.assertGreaterEqual(s1["graph"]["edges"], 3)
        conn.close()
        # 第二轮：全部跳过，无新增
        s2 = sync(cfg)
        total_parsed = sum(v.get("parsed", 0) for v in s2["sources"].values())
        total_skipped = sum(v.get("skipped", 0) for v in s2["sources"].values())
        self.assertEqual(total_parsed, 0)
        self.assertEqual(total_skipped, 4)
        self.assertEqual(s2["counts"], counts)


if __name__ == "__main__":
    unittest.main()


class DigestTest(unittest.TestCase):
    def test_digest_promotes_and_merges(self):
        from aimem.scheduler import digest
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        from aimem.db import connect, init_db
        from aimem.ledger import MemoryStore
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="决策", value="团队决定每周五做 demo 展示",
                         source_type="claude_code", status="candidate")
        store.add_memory(predicate="决策", value="团队决定每周五做 demo 展示。",
                         source_type="codex", status="candidate")
        store.add_memory(predicate="事实", value="记住：周会改到周四上午",
                         source_type="kiro", status="candidate")
        conn.commit()
        out = digest(cfg)
        self.assertEqual(out["promoted"], 3)
        self.assertGreaterEqual(out["merged_near_duplicates"], 1)
        counts = out["counts"]
        self.assertEqual(counts.get("candidate", 0), 0)
        self.assertGreaterEqual(counts.get("active", 0), 2)
        self.assertGreaterEqual(counts.get("superseded", 0), 1)
        supers = [dict(r) for r in conn.execute(
            "SELECT memory_id FROM memory WHERE status='superseded'")][0]
        store.add_memory(predicate="决策", value="团队决定每周五做 demo 展示.",
                         source_type="dsh", confidence=0.99)
        got = store.get(supers["memory_id"])
        self.assertEqual(got["status"], "superseded")
        conn.close()
