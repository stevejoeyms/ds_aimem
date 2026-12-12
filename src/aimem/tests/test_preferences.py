import json
import tempfile
import unittest
from pathlib import Path

from aimem import preferences
from aimem.config import Config
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore


class PreferenceSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config(home=self.tmp)
        self.conn = connect(self.cfg.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.store = MemoryStore(self.conn)

    def add(self, value, predicate="偏好", recorded_at=None):
        mid, _inserted, _status = self.store.add_memory(
            predicate=predicate, value=value, status="active",
            confidence=0.9, source_type="dsh", source_id="synthetic")
        if recorded_at:
            self.conn.execute("UPDATE memory SET recorded_at=? WHERE memory_id=?",
                              (recorded_at, mid))
            self.conn.commit()
        return mid

    def test_builds_three_typed_fields(self):
        self.add("我偏好中文回答")
        self.add("回答保持简洁，别太长")
        self.add("先给结论再展开")
        fields = preferences.build(self.conn)
        self.assertEqual(fields["language"]["directive"], "用中文回答")
        self.assertEqual(fields["verbosity"]["directive"], "回答保持简洁")
        self.assertEqual(fields["answer_order"]["directive"], "先给结论再展开")
        text = preferences.render(fields)
        self.assertIn("语言：用中文回答", text)
        self.assertIn("详略：回答保持简洁", text)
        self.assertIn("顺序：先给结论再展开", text)

    def test_newest_preference_wins_per_field(self):
        self.add("我偏好中文回答", recorded_at="2026-01-01T00:00:00+00:00")
        self.add("以后用英文回答", recorded_at="2026-02-01T00:00:00+00:00")
        self.assertEqual(preferences.build(self.conn)["language"]["directive"],
                         "用英文回答")

    def test_only_preference_facts_are_used(self):
        self.add("我是中文文档负责人", predicate="身份")
        self.add("决定以后都写中文文档", predicate="决策")
        self.assertEqual(preferences.build(self.conn), {})
        self.assertEqual(preferences.render(preferences.build(self.conn)), "")

    def test_legacy_active_model_preference_does_not_inject(self):
        self.store.add_memory(predicate="偏好", value="以后用英文回答", status="active",
                              confidence=0.99, source_type="llm:old", source_id="fixture")
        self.assertEqual(preferences.build(self.conn), {})

    def test_write_and_load_roundtrip(self):
        self.add("我偏好中文回答")
        out = preferences.write(self.cfg, self.conn)
        self.assertTrue(out["injected"])
        self.assertEqual(out["fields"], ["language"])
        data = json.loads(preferences.snapshot_path(self.cfg).read_text(encoding="utf-8"))
        self.assertIs(data["enabled"], True)
        self.assertIn("用中文回答", data["text"])
        # 正文之外只留字段，不留原始事实值
        self.assertNotIn("我偏好中文回答", data["text"])
        self.assertEqual(preferences.load(self.cfg)["text"], data["text"])

    def test_disabled_writes_empty_and_never_injects(self):
        self.add("我偏好中文回答")
        self.cfg.preferences = {"enabled": False}
        out = preferences.write(self.cfg, self.conn)
        self.assertFalse(out["injected"])
        data = preferences.load(self.cfg)
        self.assertFalse(data["enabled"])
        self.assertEqual(data["text"], "")

    def test_empty_ledger_is_not_injected(self):
        out = preferences.write(self.cfg, self.conn)
        self.assertFalse(out["injected"])
        self.assertEqual(preferences.load(self.cfg)["text"], "")

    def test_missing_or_broken_snapshot_is_not_injected(self):
        self.assertFalse(preferences.load(self.cfg)["enabled"])
        preferences.snapshot_path(self.cfg).write_text("{not json", encoding="utf-8")
        self.assertEqual(preferences.load(self.cfg)["text"], "")




class PreferenceBoundaryTest(unittest.TestCase):
    def test_scope_and_ambiguous(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        conn = connect(Config(home=Path(home)).db_path)
        self.addCleanup(conn.close)
        init_db(conn)
        store = MemoryStore(conn)
        for i, text in enumerate(["这个项目我偏好英文回答", "这次请用英文", "我不喜欢英文回答",
                                  "客户说我偏好英文", "我喜欢英文电影", "我偏好英文回答"]):
            store.add_memory(predicate="偏好", value=text, scope="global" if i < 5 else "A",
                             status="active", source_type="dsh", source_id="synthetic")
        self.assertEqual(preferences.build(conn), {})
        store.add_memory(predicate="偏好", value="所有项目都用中文回答，先给结论",
                         scope="A", project="/demo/A", status="active", source_type="dsh")
        self.assertEqual(set(preferences.build(conn)), {"language", "answer_order"})
        self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM memory").fetchone()[0], 7)


if __name__ == "__main__":
    unittest.main()
