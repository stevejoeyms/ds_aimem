import asyncio
import json
import os
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from test_plugin_runtime import plugin_runtime as runtime
from aimem import llm, scheduler
from aimem.config import Config
from aimem.email.backend import EmailFull
from aimem.email.onboarding import CATEGORIES, excluded, validate
from aimem.sync_lock import sync_lock


class Onboarding(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, AIMEM_HOME=str(home), DSH_HOME=str(home)))
        self.enterContext(patch.object(runtime, "writer_lock", lambda _: nullcontext()))
        self.enterContext(patch.object(runtime, "_has_unembedded_active", return_value=False))
        self.bridge = self.enterContext(patch.object(llm, "bridge_status", return_value={"available": True}))
        self.enterContext(patch.object(llm, "resolve", return_value={"model": "fixture"}))
        self.calls = []
        def receive(cfg, messages, **kwargs):
            self.calls.append(messages[-1]["content"])
            return '{"entities":[],"relations":[]}' if "entities" in messages[0]["content"] else '[]'
        self.enterContext(patch.object(llm, "chat", receive))
        self.path = home / "sessions/demo/session-test/session.jsonl"
        self.path.parent.mkdir(parents=True)
        self.append("HISTORY")
        self.cfg = Config()
        self.cfg.sources = {"dsh": str(home / "sessions")}
        self.cfg.llm.update(enabled=False, allowed_sources=["dsh"])
        self.cfg.save()

    def append(self, marker):
        with self.path.open("a") as out:
            out.write(json.dumps({"type": "user/message", "time": int(time.time()*1000),
                "data": {"source": "user", "content": marker + " 客户电话13800001234。" + "这是一段用于验证总结边界的测试文本。" * 5}}) + "\n")

    def setup_policy(self, history, future):
        runtime.sync_now()  # startup already indexed history
        self.cfg.llm["enabled"] = True
        self.cfg.save()
        result = runtime.setup_memory(["dsh"], history, future, "initial")
        self.assertIn("settings", result, result)
        self.assertEqual(result["outlook"]["status"], "disabled")
        self.assertEqual(Config.load().llm["summary_incremental"], future)
        self.assertEqual(len(self.calls), 2 if history else 0, result)
        self.assertTrue(all("HISTORY" in x and "13800001234" not in x for x in self.calls))
        self.calls.clear()
        self.append("NEW")
        result = runtime.sync_now()
        self.assertEqual(len(self.calls), 2 if future else 0, result)
        self.assertTrue(all("NEW" in x and "HISTORY" not in x and "13800001234" not in x for x in self.calls))
        self.calls.clear()
        self.assertEqual(runtime.setup_memory(["dsh"], True, True, "initial")["status"], "stale")
        self.path.write_text("\n" + self.path.read_text())
        runtime.sync_now()
        self.assertFalse(self.calls)

    def test_history_only(self):
        self.setup_policy(True, False)

    def test_future_only(self):
        self.setup_policy(False, True)

    def test_both(self):
        self.setup_policy(True, True)

    def test_neither(self):
        self.setup_policy(False, False)

    def test_revoked_and_down_never_backfill(self):
        self.cfg.llm["enabled"] = True
        self.cfg.save()
        self.bridge.return_value = {}
        result = runtime.setup_memory(["dsh"], True, True, "initial")
        self.assertEqual(result["llm"]["reason"], "bridge_unavailable")
        self.bridge.return_value = {"available": True}
        runtime.admin_set_llm({"enabled": True, "allowed_sources": []})
        self.append("REVOKED")
        runtime.sync_now()
        runtime.admin_set_llm({"enabled": True, "allowed_sources": ["dsh"]})
        self.append("AFTER")
        runtime.sync_now()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all("AFTER" in x and "HISTORY" not in x and "REVOKED" not in x for x in self.calls))

    def test_busy_cancel_and_mcp(self):
        before = (self.cfg.home / "config.json").read_bytes()
        self.assertNotIn("granted_folders", runtime.memory_options())
        with sync_lock(self.cfg.db_path):
            self.assertEqual(runtime.setup_memory(["dsh"], True, False, "initial")["status"], "busy")
        self.assertEqual((self.cfg.home / "config.json").read_bytes(), before)
        server, _ = runtime.create_server()
        tools = {t.name: t for t in asyncio.run(server.list_tools())}
        self.assertEqual(set(tools["setup_memory"].inputSchema["properties"]),
                         {"revision", "sources", "history_ai", "incremental_ai", "mail"})
        self.assertIn("memory_options", tools)

    def picker(self, **changes):
        mail = dict(pick_count=1, history={"mode": "recent_days", "days": 90},
                    exclude=list(CATEGORIES), senders=[], keywords=[])
        mail.update(changes)
        return runtime.setup_memory(["dsh"], False, False, "initial", mail)

    def test_picker_no_config_and_passive_skip(self):
        (self.cfg.home / "config.json").unlink()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com, \
             patch("ctypes.windll", create=True) as win, \
             patch.object(scheduler, "_sync_email_backfill", return_value={"status":"ok"}) as scan:
            win.user32.MessageBoxW.return_value = 6
            backend = com.return_value
            backend.pick_mail_folder.side_effect = [("A/B", ("s","b")), ("A/C", ("s","c"))]
            backend.folder_identity.side_effect = [("s","b"), ("s","c")]
            result = self.picker(pick_count=2)
            self.assertEqual(result["outlook"]["status"], "ok", result)
            self.assertEqual(scan.call_args.args[3], ("A/B", "A/C"))
            saved = Config.load().email
            self.assertEqual(saved["plugin_outlook_identities"], {"A/B":["s","b"], "A/C":["s","c"]})
            self.assertNotIn("pick_count", saved["memory_scope"])
            self.assertEqual(runtime.sync_now()["outlook"]["status"], "disabled")
            scan.assert_called_once()

    def test_picker_reject_cancel_unavailable_and_skip(self):
        config = self.cfg.home / "config.json"
        before = config.read_bytes()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com, \
             patch("ctypes.windll", create=True) as win:
            for args in (dict(folders=["A/B"]), dict(pick_count=True), dict(pick_count=21)):
                self.assertEqual(self.picker(**args)["status"], "invalid_arguments")
            com.assert_not_called()
            backend = com.return_value
            backend.pick_mail_folder.side_effect = [None, OSError("private"), ("A/B", ("s","x")), ("A/B", ("s","b"))]
            backend.folder_identity.return_value = ("s","b")
            win.user32.MessageBoxW.return_value = 7
            for expected in ("cancelled", "unavailable", "unavailable", "cancelled"):
                self.assertEqual(self.picker()["reason"], "outlook_picker_" + expected)
                self.assertEqual(config.read_bytes(), before)
            win.user32.MessageBoxW.assert_called_once()
            self.assertEqual(runtime.setup_memory(["dsh"], False, False, "initial")["outlook"]["status"], "disabled")

    def test_picker_concurrent_edit(self):
        def edit(count):
            self.cfg.email.update(plugin_outlook_enabled=False)
            self.cfg.save()
            return {"A/B":["s","b"]}
        with patch.object(runtime, "_pick_outlook", edit):
            self.assertEqual(self.picker()["status"], "stale")
        self.assertFalse(Config.load().email["plugin_outlook_enabled"])

    def test_mail_scope(self):
        scope = dict(folders=["Account/Inbox"], history={"mode": "recent_days", "days": 90},
                     exclude=list(CATEGORIES), senders=["bot@example.invalid"], keywords=["internal"])
        self.assertEqual(runtime.setup_memory([], False, False, "initial", scope)["status"], "not_started")
        with self.assertRaises(ValueError):
            validate(dict(scope, history={"mode":"interval","from":"bad","to":"bad"}), scope["folders"])
        validate(scope, scope["folders"])
        for subject in ["[Jira] status changed", "Confluence 订阅摘要", "验证码", "系统提醒",
                        "审批提醒", "自动周报", "限时优惠", "Internal meeting"]:
            self.assertTrue(excluded(EmailFull("x", subject), scope), subject)
        self.assertTrue(excluded(EmailFull("x", smtp_sender="BOT@example.invalid"), scope))
        for subject in ["回复：Jira 状态变更", "[Confluence] commented on updated page", "周报讨论"]:
            self.assertFalse(excluded(EmailFull("x", subject), scope), subject)
        self.cfg.email.update(plugin_outlook_enabled=True, plugin_outlook_folders=scope["folders"])
        self.cfg.save()
        with patch.object(scheduler, "_sync_email_backfill", return_value={"status":"ok"}) as scan:
            runtime.setup_memory([], False, False, "initial", scope)
            self.assertEqual(scan.call_args.args[3], tuple(scope["folders"]))
            self.assertEqual(runtime.memory_options(True)["mail"], scope)
            runtime.sync_now()
            scan.assert_called_once()

    def test_crash_after_confirmation_resumes_locally(self):
        self.cfg.llm["enabled"] = True
        self.cfg.save()
        with patch.object(runtime, "_sync_and_record", side_effect=RuntimeError):
            result = runtime.setup_memory(["dsh"], True, True, "initial")
            self.assertEqual(result["status"], "failed")
        runtime.sync_now()
        self.assertFalse(self.calls)
        self.append("RESUME")
        runtime.sync_now()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all("RESUME" in x and "HISTORY" not in x for x in self.calls))

    def test_other_source_is_local_until_granted(self):
        file = self.cfg.home / "kiro/work/session/messages.jsonl"
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({"payload":{"type":"user","content":"PRIVATE_KIRO"*12}}) + "\n")
        self.cfg.sources["kiro"] = str(self.cfg.home / "kiro")
        self.cfg.llm["enabled"] = True
        self.cfg.save()
        self.assertIn("kiro", runtime.memory_options()["detected"])
        result = runtime.setup_memory(["dsh","kiro"], True, True, "initial")
        self.assertEqual(result["settings"]["local_only_sources"], ["kiro"])
        runtime.admin_set_llm({"enabled":True,"allowed_sources":["dsh","kiro"]})
        with file.open("a") as out:
            out.write(json.dumps({"timestamp": int(time.time()*1000),
                                  "payload":{"type":"user","content":"NEW_KIRO"*15}}) + "\n")
        runtime.sync_now()
        self.assertTrue(any("NEW_KIRO" in x for x in self.calls))
        self.assertFalse(any("PRIVATE_KIRO" in x for x in self.calls))

    def test_mail_filter_precedes_index(self):
        from aimem.ledger import MemoryStore
        from aimem.db import connect, init_db
        from aimem.email.ingest import is_email_indexed
        from unittest.mock import Mock
        conn = connect(self.cfg.db_path)
        self.addCleanup(conn.close)
        init_db(conn)
        store = MemoryStore(conn)
        self.cfg.email["memory_scope"] = dict(exclude=["workflow"], keywords=[], senders=[])
        hits = [EmailFull("drop", "[Jira] status changed", body="DO_NOT_INDEX"),
                EmailFull("keep", "Re: [Jira] status changed", body="讨论结论")]
        backend = Mock()
        backend.read_in_folder.side_effect = hits
        counters = dict(new=0, seen=0, errors=0, decisions=scheduler._decision_counts())
        scheduler._ingest_mail_hits(self.cfg, store, backend, "Account/Inbox", hits, counters, scoped=True)
        self.assertEqual(counters["excluded"], 1)
        self.assertFalse(is_email_indexed(store, "drop"))
        self.assertTrue(is_email_indexed(store, "keep"))
        self.assertEqual(conn.execute("SELECT count(*) FROM evidence WHERE source_id='drop'").fetchone()[0], 0)

    def test_model_first_does_not_start_history_and_legacy_keeps_behavior(self):
        path = self.cfg.home / "config.json"
        path.unlink()
        runtime.admin_set_llm({"enabled": True, "allowed_sources": ["dsh"]})
        runtime.sync_now()
        self.assertFalse(self.calls)
        self.cfg.llm["enabled"] = True
        self.cfg.save()  # legacy configuration without the new choices
        self.append("LEGACY")
        runtime.sync_now()
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all("LEGACY" in x for x in self.calls))

    def test_no_silent_backfill_after_missing_config(self):
        result = runtime.setup_memory(["dsh"], True, True, "initial")
        self.assertEqual(result["settings"]["local_only_sources"], ["dsh"])
        runtime.admin_set_llm({"enabled": True, "allowed_sources": ["dsh"]})
        runtime.sync_now()
        self.assertFalse(self.calls)

    def test_long_history_batches_and_retries(self):
        self.cfg.llm.update(enabled=True, max_batch_chars=130)
        self.cfg.save()
        self.append("SECOND")
        runtime.setup_memory(["dsh"], True, False, "initial")
        self.assertEqual(len(self.calls), 4)
        self.assertTrue(any("SECOND" in x for x in self.calls))
        runtime.setup_memory(["dsh"], True, False, runtime.memory_options()["revision"])
        self.assertEqual(len(self.calls), 4)
