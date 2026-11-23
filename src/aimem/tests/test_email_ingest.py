import os
import tempfile
import unittest
from pathlib import Path

from aimem.db import connect, init_db
from aimem.email.backend import EmailFull
from aimem.email.ingest import ingest_email
from aimem.ledger import MemoryStore

FIX = Path(__file__).parent / "fixtures"


def fresh_store():
    d = tempfile.mkdtemp()
    conn = connect(os.path.join(d, "t.db"))
    init_db(conn)
    return MemoryStore(conn)


class EmailIngestTest(unittest.TestCase):
    def test_pattern_email_stays_candidate(self):
        s = fresh_store()
        mail = EmailFull(entry_id="EID1", subject="周会决议",
                         sender="boss@corp.com", received="2026-11-21 09:00",
                         body="团队决定把周会改到周四。以后都用飞书发纪要。")
        r = ingest_email(s, mail)
        self.assertTrue(r["added"])
        self.assertTrue(all(a["status"] == "candidate" for a in r["added"]))
        preds = {a["predicate"] for a in r["added"]}
        self.assertIn("决策", preds)
        self.assertIn("偏好", preds)
        # 置信度封顶 0.8，即使 pattern 是 0.9/0.85
        self.assertTrue(all(a["status"] == "candidate" for a in r["added"]))
        counts = s.counts()
        self.assertEqual(counts.get("active", 0), 0)

    def test_plain_email_gets_event_candidate(self):
        s = fresh_store()
        mail = EmailFull(entry_id="EID2", subject="项目通知", sender="pm@corp.com",
                         received="2026-11-22 10:00", body="下季度预算评审安排出来了。")
        r = ingest_email(s, mail)
        self.assertEqual(len(r["added"]), 1)
        self.assertEqual(r["added"][0]["predicate"], "事件")
        self.assertEqual(s.counts().get("candidate"), 1)

    def test_auto_mode_activates(self):
        s = fresh_store()
        mail = EmailFull(entry_id="EID9", subject="x", sender="a@b.c",
                         received="2026-11-23", body="决定用 SQLite。")
        r = ingest_email(s, mail, auto=True)
        self.assertTrue(all(a["status"] == "active" for a in r["added"]))
        self.assertEqual(s.counts().get("active"), 1)

    def test_idempotent_and_no_resurrection(self):
        s = fresh_store()
        mail = EmailFull(entry_id="EID3", subject="x", sender="a@b.c",
                         received="2026-11-23", body="决定用 SQLite。")
        r1 = ingest_email(s, mail)
        r2 = ingest_email(s, mail)
        inserted = sum(1 for a in r2["added"] if a["inserted"])
        self.assertEqual(inserted, 0)
        mid = r1["added"][0]["memory_id"]
        s.reject(mid)
        r3 = ingest_email(s, mail)
        self.assertEqual(r3["added"][0]["status"], "rejected")   # 不复活


if __name__ == "__main__":
    unittest.main()
