"""Disk-backed scheduler replay with fake Outlook; no real host or mailbox."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from aimem import decisions, scheduler
from aimem.config import Config
from aimem.db import connect
from aimem.email.backend import EmailFull, EmailHit


class DecisionSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.root = home / "sessions"
        self.cwd = str(home / "demo-project")
        self.cfg = Config(home=home, sources={"dsh": str(self.root)}, backup={"daily": False},
                          email={"sync_folder": "Pilot"}, decisions={"projects": {
                              "DEMO": {"dsh_cwd": [self.cwd], "outlook_folders": ["Pilot"],
                                       "exchange_senders": ["owner@example.invalid"]},
                          }})
        self.mail = {}
        self.reads = []
        self.closed = 0
        test = self

        class FakeOutlook:
            def recent(self, *, folder, days, limit):
                return [EmailHit(entry_id=m.entry_id, folder=folder)
                        for m in test.mail.values() if m.folder == folder][:limit]

            def read(self, entry_id, *, max_chars):
                test.reads.append(entry_id)
                msg = test.mail[entry_id]
                test.assertLessEqual(len(msg.body), max_chars)
                return msg

            def close(self):
                test.closed += 1

        backend_patch = patch("aimem.email.outlook_com.OutlookCOMBackend", FakeOutlook)
        backend_patch.start()
        self.addCleanup(backend_patch.stop)

    def message(self, name, text, *, kind="user", cwd=None, session="primary"):
        path = self.root / "synthetic" / f"session-{session}" / "session.jsonl"
        if not path.exists():
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"type": "session", "cwd": cwd or self.cwd}) + "\n",
                            encoding="utf-8")
        evt = {"type": "user/message", "time": 1775005200000,
               "data": {"id": name, "source": {"kind": kind}, "content": text}}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(evt) + "\n")

    def email(self, name, body, *, day=2, directory="owner@example.invalid", truncated=False,
              folder="Pilot", subject="Synthetic decision"):
        self.mail[name] = EmailFull(entry_id=name, body=body, subject=subject, folder=folder,
                                    sender="owner@example.invalid", directory_sender=directory,
                                    body_truncated=truncated, received=f"2026-04-{day:02}T09:00:00Z")

    def get(self, issue="UAT", project="DEMO"):
        # Every call opens a new SQLite connection, as a fresh process would.
        with closing(connect(self.cfg.db_path)) as conn:
            return decisions.get_issue(conn, project, issue)

    def test_incremental_replay_and_tombstone_survive_reopen(self):
        self.message("p1", "Decision [DEMO/UAT] propose: build-1")
        self.message("p2", "Decision [DEMO/SIT] report: build-1")
        first = scheduler.sync(self.cfg)
        self.assertEqual(first["sources"]["dsh"]["decisions"]["affected_issues"], 2)
        self.assertEqual(self.get()["status"], "proposed")
        other = self.get("SIT")
        self.email("confirm", "Decision [DEMO/UAT] confirm: build-1")
        second = scheduler.sync(self.cfg)
        self.assertEqual(second["sources"]["dsh"]["skipped"], 1)
        self.assertEqual(second["email"]["decisions"]["affected_issues"], 1)
        self.assertEqual(self.get()["current_value"], "build-1")
        self.email("replace", "Decision [DEMO/UAT] replace: build-1 -> build-2", day=3)
        third = scheduler.sync(self.cfg)
        self.assertEqual(third["email"]["decisions"]["affected_issues"], 1)
        changed = self.get()
        self.assertEqual(changed["current_value"], "build-2")
        self.assertEqual(self.get("SIT"), other)
        self.message("append", "Decision [DEMO/UAT] report: build-3")
        appended = scheduler.sync(self.cfg)
        # 消息级游标：追加一行只处理这一行，旧消息不再重复过决策管线。
        self.assertEqual(appended["sources"]["dsh"]["messages"], 1)
        self.assertEqual(appended["sources"]["dsh"]["decisions"],
                         {"inserted": 1, "blocked": 0, "unchanged": 0, "affected_issues": 1})
        changed = self.get()
        self.assertEqual(changed["current_value"], "build-2")
        self.assertEqual(self.get("SIT"), other)
        replay = scheduler.sync(self.cfg, full=True)
        self.assertEqual(replay["sources"]["dsh"]["decisions"]["unchanged"], 3)
        self.assertEqual(replay["sources"]["dsh"]["decisions"]["affected_issues"], 0)
        self.assertEqual(replay["email"]["decisions"]["affected_issues"], 0)
        self.assertEqual(self.get(), changed)

        replaced_eid = changed["events"][-1]["evidence_id"]
        with closing(connect(self.cfg.db_path)) as conn, conn:
            self.assertEqual(decisions.retract_evidence(conn, replaced_eid)["affected_issues"], 1)
            # Simulate a missing index marker: same full mail is fetched again, not just skipped.
            conn.execute("DELETE FROM evidence WHERE kind='email_index' AND source_id='replace'")
        retry = scheduler.sync(self.cfg)
        self.assertEqual(retry["email"]["decisions"],
                         {"inserted": 0, "blocked": 1, "unchanged": 0, "affected_issues": 0})
        self.assertEqual(self.reads, ["confirm", "replace", "replace"])
        row = self.get()
        self.assertEqual(row["status"], "unresolved")
        self.assertIsNone(row["current_value"])
        self.assertNotIn(replaced_eid, [e["evidence_id"] for e in row["events"]])
        self.assertEqual(self.get("SIT"), other)
        self.assertEqual(self.closed, 6)

    def test_source_gates_fail_closed(self):
        self.message("p", "Decision [DEMO/UAT] propose: build-1")
        self.message("human-confirm", "Decision [DEMO/UAT] confirm: untrusted-chat")
        self.message("injected", "Decision [DEMO/INJECTED] propose: bad", kind="splice")
        self.message("unknown", "Decision [DEMO/UNKNOWN] propose: bad",
                     cwd=self.cwd + "-other", session="wrong-cwd")
        self.email("forged", "Decision [DEMO/UAT] confirm: display-only", directory="")
        self.email("unlisted", "Decision [DEMO/UAT] confirm: unlisted",
                   directory="other@example.invalid")
        self.email("truncated", "Decision [DEMO/UAT] confirm: partial", truncated=True)
        self.email("quoted", "Forwarded note:\n> Decision [DEMO/UAT] confirm: quote")
        self.email("subject", "Nothing to decide", subject="Decision [DEMO/UAT] confirm: subject")
        self.email("wrong-project", "Decision [DEMO2/UAT] confirm: different-project")
        result = scheduler.sync(self.cfg)
        self.assertEqual(result["email"]["status"], "ok")
        self.assertEqual(result["email"]["new"], 6)
        self.assertEqual(result["email"]["decisions"]["affected_issues"], 0)
        self.assertEqual(result["sources"]["dsh"]["decisions"]["affected_issues"], 1)
        self.assertEqual(self.get()["status"], "proposed")
        self.assertIsNone(self.get("INJECTED"))
        self.assertIsNone(self.get("UNKNOWN"))
        self.assertIsNone(self.get(project="DEMO2"))
        self.cfg.email["sync_folder"] = "Unapproved"
        self.email("folder", "Decision [DEMO/UAT] confirm: folder", folder="Unapproved")
        folder_run = scheduler.sync(self.cfg)
        self.assertEqual(folder_run["email"]["new"], 1)
        self.assertEqual(folder_run["email"]["decisions"]["affected_issues"], 0)
        self.assertEqual(self.get()["status"], "proposed")

    def test_default_projects_empty(self):
        self.cfg.decisions = Config(home=self.cfg.home).decisions
        self.message("p", "Decision [DEMO/UAT] propose: build-1")
        self.email("confirm", "Decision [DEMO/UAT] confirm: build-1")
        result = scheduler.sync(self.cfg)
        self.assertEqual(result["sources"]["dsh"]["decisions"]["affected_issues"], 0)
        self.assertEqual(result["email"]["decisions"]["affected_issues"], 0)
        self.assertIsNone(self.get())


if __name__ == "__main__":
    unittest.main()
