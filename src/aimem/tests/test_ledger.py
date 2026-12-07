import os
import tempfile
import unittest

from aimem.db import connect, init_db
from aimem.ledger import MemoryStore


def fresh_store() -> MemoryStore:
    d = tempfile.mkdtemp()
    conn = connect(os.path.join(d, "t.db"))
    init_db(conn)
    return MemoryStore(conn)


class LedgerTest(unittest.TestCase):
    def test_add_and_search_cjk_two_char(self):
        s = fresh_store()
        eid = s.add_evidence(kind="session_message", source_type="claude_code",
                             source_id="s1", locator="3", speaker="user",
                             excerpt="以后都用 SQLite 存台账")
        mid, inserted, st = s.add_memory(
            predicate="偏好", value="以后都用 SQLite 存台账", scope="project_a",
            source_type="claude_code", evidence_id=eid, confidence=0.9)
        self.assertTrue(inserted)
        self.assertEqual(st, "candidate")
        self.assertTrue(s.promote(mid))
        # 幂等：同事实不同来源 -> 同 ID，不重复
        mid2, inserted2, _ = s.add_memory(
            predicate="偏好", value="以后都用 SQLite 存台账", scope="project_a",
            source_type="codex")
        self.assertEqual(mid2, mid)
        self.assertFalse(inserted2)
        # 两字中文查询可命中
        hits = s.search("台账", scope="project_a")
        self.assertTrue(any(h["memory_id"] == mid for h in hits))
        # scope 隔离：其他项目搜不到 project_a 专属事实，但 global 可见
        s.add_memory(predicate="事实", value="团队用飞书沟通", scope="global",
                     source_type="manual", status="active", confidence=0.9)
        hits_b = s.search("飞书", scope="project_b")
        self.assertTrue(any("飞书" in h["value"] for h in hits_b))
        hits_b2 = s.search("台账", scope="project_b")
        self.assertFalse(any(h["memory_id"] == mid for h in hits_b2))

    def test_no_resurrection_after_retract(self):
        s = fresh_store()
        mid, _, _ = s.add_memory(predicate="偏好", value="不要用 Tab 缩进",
                                 source_type="claude_code", status="active")
        self.assertTrue(s.retract(mid, reason="用户改主意"))
        _, inserted, st = s.add_memory(predicate="偏好", value="不要用 Tab 缩进",
                                       source_type="codex", confidence=0.99)
        self.assertFalse(inserted)
        self.assertEqual(st, "retracted")

    def test_promote_reject_pending(self):
        s = fresh_store()
        mid, _, _ = s.add_memory(predicate="决策", value="图谱从台账派生",
                                 source_type="claude_code")
        self.assertEqual(s.counts().get("candidate"), 1)
        self.assertTrue(s.promote(mid))
        self.assertEqual(s.counts().get("active"), 1)
        mid2, _, _ = s.add_memory(predicate="决策", value="邮件一律人工审",
                                  source_type="email_outlook")
        self.assertTrue(s.reject(mid2))
        self.assertEqual(s.search("人工审", status="active"), [])

    def test_as_of_history(self):
        s = fresh_store()
        mid, _, _ = s.add_memory(predicate="偏好", value="用 Vim 编辑",
                                 source_type="manual", status="active")
        s.conn.execute("UPDATE memory SET valid_from=? WHERE memory_id=?",
                       ("2018-01-01T00:00:00+00:00", mid))
        s.conn.execute("UPDATE memory SET valid_to=? WHERE memory_id=?",
                       ("2020-01-01T00:00:00+00:00", mid))
        s.conn.commit()
        self.assertEqual(s.search("Vim", status="active"), [])
        self.assertEqual(len(s.search("Vim", as_of="2019-06-01T00:00:00+00:00")), 1)
        self.assertEqual(s.search("Vim", as_of="2021-06-01T00:00:00+00:00"), [])

    def test_supersede_chain(self):
        s = fresh_store()
        old, _, _ = s.add_memory(predicate="偏好", value="编辑器用 VSCode",
                                 source_type="claude_code", status="active")
        new, _, _ = s.add_memory(predicate="偏好", value="编辑器用 Cursor",
                                 source_type="codex", status="active")
        self.assertTrue(s.supersede(old, new))
        got = s.get(old)
        self.assertEqual(got["status"], "superseded")
        self.assertEqual(got["superseded_by"], new)

    def test_journal_failure_fails_closed(self):
        from aimem.db import connect, init_db
        from aimem.ledger import MemoryStore

        conn = connect(":memory:")
        init_db(conn)

        def broken_journal(event_type, memory_id, note=None, **extra):
            raise OSError("disk full")

        s = MemoryStore(conn, journal=broken_journal)
        mid, _, _ = s.add_memory(predicate="偏好", value="中文回复",
                                 source_type="manual", status="active")
        with self.assertRaises(OSError):
            s.retract(mid, reason="undo")

    def test_chinese_multi_token_or_fallback(self):
        s = fresh_store()
        mid, _, _ = s.add_memory(predicate="偏好", value="先给结论再展开",
                                 source_type="dsh_chat", status="active")
        hits = s.search("回答顺序偏好")
        self.assertTrue(any(r["memory_id"] == mid for r in hits))


if __name__ == "__main__":
    unittest.main()
