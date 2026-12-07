"""v1.1 新能力测试：递归采集、备份/恢复/重放、LLM 提取、实体归一、
矛盾挂起、批次撤回、图谱导出、检索融合、邮件增量。"""
import json
import tempfile
import unittest
from pathlib import Path

from aimem.config import Config
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore

FIX = Path(__file__).parent / "fixtures"


def make_cfg(tmp):
    cfg = Config(home=Path(tmp))
    cfg.db_path = Path(tmp) / "memory.db"
    cfg.auto_promote_threshold = 0.85
    cfg.email["sync_enabled"] = False
    cfg.backup["keep"] = 3
    cfg.sources = {"generic_md": str(FIX / "generic_md")}
    return cfg


class RecursiveMdTest(unittest.TestCase):
    def test_recursion_and_skip(self):
        from aimem.extract.registry import discover_files
        sub = FIX / "generic_md" / "notes" / "sub"
        sub.mkdir(parents=True, exist_ok=True)
        deep = sub / "deep.md"
        deep.write_text("我叫测试递归。", encoding="utf-8")
        noise = FIX / "generic_md" / "node_modules" / "x.md"
        noise.parent.mkdir(parents=True, exist_ok=True)
        noise.write_text("noise", encoding="utf-8")
        try:
            files = discover_files("generic_md", FIX / "generic_md")
            names = [str(f) for f in files]
            self.assertTrue(any("deep.md" in n for n in names))
            self.assertFalse(any("node_modules" in n for n in names))
        finally:
            deep.unlink(missing_ok=True)
            noise.unlink(missing_ok=True)
            try:
                noise.parent.rmdir()
            except OSError:
                pass


class BackupRestoreTest(unittest.TestCase):
    def _seed(self, cfg):
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        mid, _, _ = store.add_memory(
            predicate="身份", value="我是备份演练用户",
            source_type="claude_code", status="active", confidence=0.9)
        conn.close()
        return mid

    def _status(self, cfg, mid):
        conn = connect(cfg.db_path)
        st = conn.execute("SELECT status FROM memory WHERE memory_id=?",
                          (mid,)).fetchone()["status"]
        conn.close()
        return st

    def test_snapshot_retract_restore_replay(self):
        from aimem import backup
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        mid = self._seed(cfg)
        snap = backup.snapshot(cfg, "t0")
        self.assertTrue(Path(snap).exists())

        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn, journal=backup.journaler(cfg))
        self.assertTrue(store.retract(mid, note="不要这条"))
        conn.close()
        self.assertEqual(self._status(cfg, mid), "retracted")

        # 不重放恢复：撤回丢失，事实复活（这正是要暴露的反例）
        backup.restore(cfg, snap, replay=False)
        self.assertEqual(self._status(cfg, mid), "active")

        # 带重放恢复：撤回不复活
        out = backup.restore(cfg, snap, replay=True)
        self.assertGreaterEqual(out["events_replayed"], 1)
        self.assertEqual(self._status(cfg, mid), "retracted")


class LLMExtractTest(unittest.TestCase):
    def test_extract_anchor_and_dedup(self):
        from aimem import llm, llm_extract
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        cfg.llm["enabled"] = True
        cfg.llm["allowed_sources"] = ["claude_code"]
        cfg.llm["provider"] = "test-prov"
        text = ("我在凤凰项目组负责记忆系统，我喜欢用 SQLite 存数据。"
                "平时主要写 Python，偶尔用 PowerShell。团队约定每周五同步进度。")
        good = json.dumps([
            {"predicate": "身份", "value": "用户在凤凰项目组负责记忆系统",
             "confidence": 0.9, "quote": "我在凤凰项目组负责记忆系统"},
            {"predicate": "偏好", "value": "幻觉条目",
             "confidence": 0.9, "quote": "这句话不在原文里"},
            {"predicate": "无效谓词", "value": "谓词不合法",
             "confidence": 0.9, "quote": "我在凤凰项目组负责记忆系统"},
        ], ensure_ascii=False)
        calls = {"n": 0}

        def fake_chat(llm_cfg, messages, **kw):
            calls["n"] += 1
            return "前言 " + good + " 后缀"

        orig_chat, orig_resolve = llm.chat, llm.resolve
        llm.chat = fake_chat
        llm.resolve = lambda c: {"base_url": "http://x", "api_key": "k",
                                 "model": "fake-model"}
        try:
            conn = connect(cfg.db_path)
            init_db(conn)
            store = MemoryStore(conn)
            n = llm_extract.run_for_text(
                cfg, store, text=text, source="claude_code", key="sess-x",
                project="demo", scope="demo", batch_id="b1")
            self.assertEqual(n, 1)   # 幻觉引句、非法谓词都被拒
            row = conn.execute(
                "SELECT * FROM memory WHERE source_type LIKE 'llm:%'").fetchone()
            self.assertEqual(row["status"], "candidate")  # 模型自评分不授予资格
            self.assertEqual(row["batch_id"], "b1")
            self.assertEqual(row["extractor_version"], "fake-model")
            # content_hash 防重：第二次不再调用
            n2 = llm_extract.run_for_text(
                cfg, store, text=text, source="claude_code", key="sess-x",
                project="demo", scope="demo", batch_id="b1")
            self.assertEqual(n2, 0)
            self.assertEqual(calls["n"], 1)
            conn.close()
        finally:
            llm.chat, llm.resolve = orig_chat, orig_resolve


class LLMPoolTest(unittest.TestCase):
    def test_sync_llm_pool_concurrent(self):
        from aimem import llm
        from aimem.scheduler import sync
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        cfg.llm["enabled"] = True
        cfg.llm["allowed_sources"] = ["claude_code"]
        cfg.llm["provider"] = "test-prov"
        cfg.sources = {"claude_code": str(FIX / "claude_code")}
        calls = {"n": 0}

        def fake_chat(llm_cfg, messages, **kw):
            calls["n"] += 1
            return "[]"

        orig_chat, orig_resolve = llm.chat, llm.resolve
        llm.chat = fake_chat
        llm.resolve = lambda c: {"base_url": "http://x", "api_key": "k",
                                 "model": "fake-model"}
        try:
            s = sync(cfg)
            self.assertEqual(s["llm"]["status"], "ok")
            self.assertGreaterEqual(calls["n"], 1)
            self.assertEqual(s["llm"]["drafts"], 0)
            # 幂等：再跑一遍不重复调用
            calls["n"] = 0
            s2 = sync(cfg)
            self.assertEqual(calls["n"], 0)
        finally:
            llm.chat, llm.resolve = orig_chat, orig_resolve


class EntityTest(unittest.TestCase):
    def test_norm_merge(self):
        from aimem import entity
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="事实", value="项目 demo-proj 上线",
                         source_type="claude_code", status="active")
        store.add_memory(predicate="事实", value="项目 DemoProj 上线",
                         source_type="codex", status="active")
        entity.rebuild_aliases(conn)
        amap = entity.canonical_map(conn)
        c1 = amap.get("项目 demo-proj 上线", "项目 demo-proj 上线")
        c2 = amap.get("项目 DemoProj 上线", "项目 DemoProj 上线")
        self.assertEqual(c1, c2)

    def test_high_degree_guard(self):
        from aimem import entity
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        variants = ["Alpha-Beta", "alpha_beta", "ALPHA BETA", "alpha.beta",
                    "Alpha.Beta", "ALPHA-BETA", "alpha beta", "ALPHA_BETA",
                    "Alpha Beta", "alpha  BETA"]
        for i, v in enumerate(variants):
            store.add_memory(predicate="事实", value="项目 " + v + " 期" + "待",
                             source_type="claude_code", status="active",
                             confidence=0.5 + i * 0.01)
        entity.rebuild_aliases(conn)
        n = conn.execute(
            "SELECT COUNT(*) FROM entity_alias WHERE rule='norm'").fetchone()[0]
        self.assertLessEqual(n, entity.AUTO_MERGE_LIMIT)   # 超限自动撤销


class ConflictAndBatchTest(unittest.TestCase):
    def test_digest_flags_single_value_conflict(self):
        from aimem.scheduler import digest
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="身份", value="我叫张三",
                         source_type="claude_code", status="candidate")
        store.add_memory(predicate="身份", value="我叫李四",
                         source_type="codex", status="candidate")
        store.add_memory(predicate="偏好", value="喜欢摄影",
                         source_type="kiro", status="candidate")
        store.add_memory(predicate="偏好", value="喜欢徒步",
                         source_type="kiro", status="candidate")
        out = digest(cfg)
        self.assertGreaterEqual(out["conflicts_new"], 1)
        n = conn.execute(
            "SELECT COUNT(*) FROM conflict WHERE resolved=0").fetchone()[0]
        self.assertGreaterEqual(n, 1)
        # 偏好可共存，不算矛盾：conflict 表里只有身份对
        preds = {r[0] for r in conn.execute("SELECT predicate FROM conflict")}
        self.assertEqual(preds, {"身份"})

    def test_digest_promotes_high_confidence_llm_candidates(self):
        from aimem.scheduler import digest
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        hi_id, _, _ = store.add_memory(
            predicate="偏好", value="使用 pytest", source_type="llm:test",
            status="candidate", confidence=0.90)
        lo_id, _, _ = store.add_memory(
            predicate="偏好", value="使用 unittest", source_type="llm:test",
            status="candidate", confidence=0.89)
        digest(cfg)
        self.assertEqual(store.get(hi_id)["status"], "active")
        self.assertEqual(store.get(lo_id)["status"], "candidate")

    def test_batch_id_and_retract(self):
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        for v in ("甲", "乙"):
            store.add_memory(predicate="事实", value="批次" + v,
                             source_type="llm:m", status="active",
                             batch_id="b1", extractor_version="m")
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM memory WHERE batch_id='b1'").fetchone()[0], 2)
        for r in conn.execute(
                "SELECT memory_id FROM memory WHERE batch_id='b1'").fetchall():
            store.retract(r["memory_id"], note="batch-retract")
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM memory WHERE batch_id='b1'"
            " AND status='active'").fetchone()[0], 0)


class ConflictTriageTest(unittest.TestCase):
    def test_triage_coexist_vs_contradict(self):
        """LLM 初筛：不同维度共存对自动解决；同维度真矛盾保留；事实永不被撤回。"""
        from aimem import scheduler, llm
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="身份", value="名叫维立",
                         source_type="x", status="active", scope="s")
        store.add_memory(predicate="身份", value="在德勤工作",
                         source_type="x", status="active", scope="s")
        store.add_memory(predicate="身份", value="名叫Joey",
                         source_type="x", status="active", scope="s")
        ids = [r["memory_id"] for r in
               conn.execute("SELECT memory_id FROM memory ORDER BY memory_id")]
        pairs = [tuple(sorted([ids[0], ids[1]])), tuple(sorted([ids[0], ids[2]]))]
        for a, b in pairs:
            conn.execute(
                "INSERT INTO conflict(memory_id_a, memory_id_b, predicate, scope,"
                " detected_at) VALUES(?,?,?,?,?)",
                (a, b, "身份", "s", "2026-01-01T00:00:00+00:00"))
        conn.commit()
        calls = {"n": 0}

        def fake_chat(llm_cfg, messages, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return ('{"same_dimension": false, "dimension_a": "姓名",'
                        ' "dimension_b": "雇主", "verdict": "coexist"}')
            return ('{"same_dimension": true, "dimension_a": "姓名",'
                    ' "dimension_b": "姓名", "verdict": "contradict"}')

        orig = llm.chat
        llm.chat = fake_chat
        try:
            out = scheduler.triage_conflicts(cfg, conn)
        finally:
            llm.chat = orig
        self.assertEqual(out["auto_resolved"], 1)
        self.assertEqual(len(out["kept_pending"]), 1)
        self.assertEqual(out["kept_pending"][0]["verdict"], "contradict")
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM conflict WHERE resolved=0").fetchone()[0], 1)
        # LLM 无裁决权：任何事实都不被撤回/改写
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM memory WHERE status='active'").fetchone()[0], 3)


class GraphExportTest(unittest.TestCase):
    def test_export_gv_and_drawio(self):
        from aimem import graph
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="偏好", value="喜欢深色主题",
                         source_type="claude_code", status="active")
        store.add_memory(predicate="事实", value="负责记忆系统",
                         source_type="codex", status="active", scope="proj-x")
        store.add_memory(predicate="决策", value='他说"用SQLite"且a<b',
                         source_type="llm:glm-5.3-flash", status="active",
                         extractor_version="glm-5.3-flash")
        graph.rebuild(conn)
        gv = graph.export(conn, str(Path(tmp) / "g.gv"), fmt="gv")
        self.assertIn("digraph", Path(gv).read_text(encoding="utf-8"))
        dx = graph.export(conn, str(Path(tmp) / "g.drawio"), fmt="drawio")
        text = Path(dx).read_text(encoding="utf-8")
        self.assertIn("mxfile", text)
        self.assertIn("喜欢深色主题", text)
        self.assertIn("proj-x", text)
        # 引号/尖括号必须转义成合法 XML（回归：曾因 value 含 " 解析失败）
        import xml.etree.ElementTree as ET
        root = ET.fromstring(text)
        vals = [c.get("value", "") for c in root.iter("mxCell")]
        self.assertTrue(any("用SQLite" in v for v in vals))
        # LLM 来源节点带橙色粗边标记，分带标题存在
        self.assertTrue(any("strokeColor=#e65100" in (c.get("style") or "")
                            for c in root.iter("mxCell")))
        self.assertTrue(any(v.startswith("偏好（") for v in vals))


class EmbedFuseTest(unittest.TestCase):
    def test_rrf(self):
        from aimem import embed
        a = [("m1", 1.0), ("m2", 0.9)]
        b = [("m2", 0.8), ("m3", 0.7)]
        fused = embed.rrf_fuse(a, b)
        ids = [x[0] for x in fused]
        self.assertEqual(set(ids), {"m1", "m2", "m3"})
        self.assertEqual(ids[0], "m2")   # 两路都命中 -> 融合第一

    def test_fused_search_degrades_to_fts(self):
        from aimem import embed
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)
        store.add_memory(predicate="偏好", value="喜欢自行车通勤",
                         source_type="claude_code", status="active")
        rows = embed.fused_search(cfg, store, "自行车")
        self.assertTrue(rows)


class EmailSyncTest(unittest.TestCase):
    def test_incremental_idempotent(self):
        from aimem.scheduler import _sync_email
        from aimem.email.backend import EmailBackend, EmailFull, EmailHit
        tmp = tempfile.mkdtemp()
        cfg = make_cfg(tmp)
        cfg.email["sync_enabled"] = True
        conn = connect(cfg.db_path)
        init_db(conn)
        store = MemoryStore(conn)

        class FB(EmailBackend):
            def recent(self, folder="Inbox", days=3, limit=50):
                return [EmailHit(entry_id="E1", subject="周报", received="r")]

            def read(self, entry_id, max_chars=8000):
                return EmailFull(entry_id=entry_id, subject="周报",
                                 body="一切正常。", sender="a@b.c",
                                 received="2026-11-22")

            def close(self):
                pass

        out = _sync_email(cfg, store, backend_factory=FB)
        self.assertEqual(out["new"], 1)
        out2 = _sync_email(cfg, store, backend_factory=FB)
        self.assertEqual(out2["new"], 0)


if __name__ == "__main__":
    unittest.main()
