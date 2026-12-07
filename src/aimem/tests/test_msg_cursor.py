import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from aimem import msg_cursor
from aimem.config import Config
from aimem.db import connect, init_db
from aimem.extract.base import Msg, Session
from aimem.scheduler import sync


def _session(texts, *, source="dsh", session_id="s1"):
    sess = Session(source=source, session_id=session_id, path="/x")
    for i, text in enumerate(texts):
        sess.add(Msg(role="user", text=text, is_human=True, locator="m%s" % i))
    return sess


class CursorPlanTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.conn = connect(tmp / "memory.db")
        init_db(self.conn)
        self.addCleanup(self.conn.close)

    def test_first_run_processes_everything(self):
        plan = msg_cursor.plan(self.conn, "f", [_session(["a", "b"])])
        self.assertTrue(plan["full"])
        self.assertEqual(plan["skip"], {})
        self.assertEqual(plan["total"], 2)

    def test_append_only_skips_known_prefix(self):
        msg_cursor.advance(self.conn, "f", [_session(["a", "b"])])
        plan = msg_cursor.plan(self.conn, "f", [_session(["a", "b", "c"])])
        self.assertFalse(plan["full"])
        self.assertEqual(plan["resume"], 2)
        self.assertEqual(plan["skip"], {0: 2})

    def test_rewritten_prefix_falls_back_to_full(self):
        msg_cursor.advance(self.conn, "f", [_session(["a", "b"])])
        plan = msg_cursor.plan(self.conn, "f", [_session(["a2", "b", "c"])])
        self.assertTrue(plan["full"])
        self.assertEqual(plan["skip"], {})

    def test_shorter_file_falls_back_to_full(self):
        msg_cursor.advance(self.conn, "f", [_session(["a", "b", "c"])])
        self.assertTrue(msg_cursor.plan(self.conn, "f", [_session(["a", "b"])])["full"])

    def test_skip_is_distributed_across_sessions(self):
        sessions = [_session(["a", "b"], session_id="s1"), _session(["c"], session_id="s2")]
        msg_cursor.advance(self.conn, "f", sessions)
        plan = msg_cursor.plan(self.conn, "f",
                               [_session(["a", "b"], session_id="s1"),
                                _session(["c", "z", "d"], session_id="s2")])
        self.assertEqual(plan["skip"], {0: 2, 1: 1})

    def test_clear_forces_full_reparse(self):
        msg_cursor.advance(self.conn, "f", [_session(["a"])])
        msg_cursor.clear(self.conn, "f")
        self.assertTrue(msg_cursor.plan(self.conn, "f", [_session(["a", "b"])])["full"])


class MessageCursorSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.root = home / "sessions"
        self.dir = self.root / "demo" / "session-s1"
        self.dir.mkdir(parents=True)
        self.file = self.dir / "session.jsonl"
        self.cfg = Config(home=home, sources={"dsh": str(self.root)},
                          backup={"daily": False})
        self.cfg.email = {"sync_enabled": False}
        self.write([
            "决定用 SQLite 存台账",
            "记住：周会改到周四上午",
        ])

    def write(self, texts):
        lines = [json.dumps({"type": "session", "id": "s1",
                             "cwd": str(Path(self.cfg.home) / "demo")})]
        for i, text in enumerate(texts):
            lines.append(json.dumps({"type": "user/message", "time": 1775005200000,
                                     "data": {"id": "m%s" % i,
                                              "source": {"kind": "user"},
                                              "content": text}},
                                    ensure_ascii=False))
        self.file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def append(self, index, text):
        evt = {"type": "user/message", "time": 1775005200000,
               "data": {"id": "m%s" % index, "source": {"kind": "user"},
                        "content": text}}
        with self.file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(evt, ensure_ascii=False) + "\n")

    def evidence(self):
        with closing(connect(self.cfg.db_path)) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM evidence WHERE source_type='dsh'").fetchone()[0]

    def cursor(self):
        with closing(connect(self.cfg.db_path)) as conn:
            return conn.execute(
                "SELECT msgs FROM msg_cursor WHERE path=?", (str(self.dir),)).fetchone()

    def test_append_processes_only_the_new_message(self):
        first = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(first["messages"], 2)
        self.assertEqual(self.evidence(), 2)
        self.assertEqual(self.cursor()["msgs"], 2)

        self.append(2, "我偏好先给结论")
        second = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(second["messages"], 1)
        self.assertEqual(self.evidence(), 3)
        self.assertEqual(self.cursor()["msgs"], 3)

        third = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(third["skipped"], 1)
        self.assertEqual(self.evidence(), 3)

    def test_rewrite_falls_back_to_full_reparse(self):
        sync(self.cfg)
        self.write(["决定改用 Postgres 存台账", "记住：周会改到周四上午", "我偏好先给结论"])
        stat = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(stat["messages"], 3)
        self.assertEqual(self.cursor()["msgs"], 3)

    def test_full_flag_replays_everything(self):
        sync(self.cfg)
        stat = sync(self.cfg, full=True)["sources"]["dsh"]
        self.assertEqual(stat["messages"], 2)
        self.assertEqual(self.cursor()["msgs"], 2)

    def test_failure_does_not_advance_the_cursor(self):
        sync(self.cfg)
        self.append(2, "我偏好先给结论")
        with patch("aimem.scheduler.extract_candidates",
                   side_effect=RuntimeError("boom")):
            failed = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(failed["errors"], 1)
        self.assertEqual(failed["status"], "ok")  # 源级状态不变；文件级标记 error
        self.assertIsNone(self.cursor())

        recovered = sync(self.cfg)["sources"]["dsh"]
        self.assertEqual(recovered["messages"], 3)  # 游标被清 -> 整份重来
        self.assertEqual(self.cursor()["msgs"], 3)
        self.assertEqual(self.evidence(), 3)


if __name__ == "__main__":
    unittest.main()
