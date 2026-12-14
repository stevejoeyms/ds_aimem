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
            result = self.picker(pick_count=2, background=False)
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
        def edit(count, *, background):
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

class MailInitialization(unittest.TestCase):
    def setUp(self):
        import threading
        self.stop = threading.Event()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, AIMEM_HOME=str(self.home), DSH_HOME=str(self.home)))
        self.enterContext(patch.object(runtime, "writer_lock", lambda _: nullcontext()))
        self.enterContext(patch.object(runtime, "_has_unembedded_active", return_value=False))
        cfg = Config()
        cfg.email.update(budget={"max_windows_per_folder": 1})
        cfg.save()
        self.scope = dict(pick_count=2, background=True, history={"mode":"recent_days","days":90},
                          exclude=["workflow"], senders=[], keywords=[])
        self.selected = {"Account/Inbox":["store","inbox"], "Account/Inbox/项目":["store","project"]}

    def start(self):
        with patch.object(runtime, "_pick_outlook", return_value=self.selected) as picker:
            self.scope["pick_count"] = len(self.selected)
            result = runtime.setup_memory([], False, False, "initial", self.scope)
        picker.assert_called_once_with(len(self.selected), background=True)
        self.assertEqual(result.get("outcome"), "initialization_queued", result)
        self.assertEqual(result["outlook"]["status"], "disabled")
        self.job = result["initialization"]
        self.assertNotIn("Account", json.dumps(self.job))

    def step(self, sync=None):
        cfg, _ = runtime.load_local()
        with sync_lock(cfg.db_path):
            runtime.mail_job.run_locked(cfg, sync or runtime._sync_and_record, self.stop)
        return runtime.mail_job.status(self.home)

    def control(self, command):
        return runtime.mail_job.control(self.home, dict(command=command, id=self.job["id"]))

    def test_real_windows_resume_and_finish(self):
        from aimem.email.backend import RecentEmailScan
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com:
            backend = com.return_value
            backend.folder_identity.side_effect = lambda f: tuple(self.selected[f])
            backend.scan_window.return_value = RecentEmailScan([])
            self.start()
            com.assert_not_called()
            self.assertEqual(self.step()["state"], "queued")
            self.assertEqual(self.control("pause")["state"], "paused")
            self.step()
            self.assertEqual(backend.scan_window.call_count, 2)
            self.control("resume")
            self.step()
            job = self.step()
            self.assertEqual(job["state"], "completed", job)
            self.assertEqual(job["rounds"], 3)
            self.step()
            runtime.sync_now(trigger="idle")
            self.assertEqual(backend.scan_window.call_count, 6)
            for folder in self.selected:
                windows = [c.args[1] for c in backend.scan_window.call_args_list if c.args[0] == folder]
                self.assertEqual(windows[-1].end.isoformat(), self.job["cutoff"])
                self.assertEqual((windows[-1].end-windows[0].start).days, 90)
                self.assertEqual(windows[0].end, windows[1].start)
            panel = runtime.admin_status()
            self.assertEqual(panel["trigger"], "idle")
            self.assertEqual(panel["outlook"]["last_run"]["status"], "ok")

    def test_cancel_during_window(self):
        from aimem.email.backend import RecentEmailScan
        def cancel(*args, **kwargs):
            self.control("cancel")
            return RecentEmailScan([])
        self.start()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com:
            backend = com.return_value
            backend.folder_identity.side_effect = lambda f: tuple(self.selected[f])
            backend.scan_window.side_effect = cancel
            self.assertEqual(self.step()["state"], "cancelled")
            self.step()
            self.assertEqual(backend.scan_window.call_count, 1)

    def test_stalls_stop_and_change_revokes(self):
        self.start()
        def stall(cfg, **kwargs):
            return {"outlook":{"status":"partial","windows_done":0,"folders_pending":2}}
        for _ in range(3):
            job = self.step(stall)
        self.assertEqual(job["state"], "blocked")
        self.control("resume")
        cfg = Config.load()
        cfg.email["memory_scope"]["keywords"].append("private")
        cfg.save()
        self.assertEqual(self.step(self.fail)["state"], "invalidated")
        with self.assertRaises(ValueError):
            self.control("resume")

    def test_identity_change_stops_every_folder(self):
        self.start()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com:
            com.return_value.folder_identity.side_effect = [("store","inbox"),("store","other")]
            self.assertEqual(self.step()["state"], "invalidated")
            com.return_value.scan_window.assert_not_called()

    def test_picker_and_schema(self):
        server, api = runtime.create_server()
        self.addCleanup(api.conn.close)
        tools = {t.name:t for t in asyncio.run(server.list_tools())}
        schema = tools["setup_memory"].inputSchema["properties"]["mail"]
        self.assertIn("senders", json.dumps(schema))
        self.assertIn("pick_count", json.dumps(schema))
        self.assertNotIn('"pick"', json.dumps(schema))
        with patch.object(runtime, "_pick_outlook") as picker:
            for value in [True, 0, 21, 1.5, "3", None]:
                bad = dict(self.scope, pick_count=value)
                result = runtime.setup_memory([],False,False,"initial",bad)
                self.assertEqual(result["field"], "mail.pick_count")
            old = dict(self.scope, pick=True)
            del old["pick_count"]
            self.assertEqual(runtime.setup_memory([],False,False,"initial",old)["status"], "invalid_arguments")
            bad = dict(self.scope)
            del bad["senders"]
            self.assertIn("senders", runtime.setup_memory([],False,False,"initial",bad)["hint"])
            picker.assert_not_called()

    def test_native_counts_and_atomic_abort(self):
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com, patch("ctypes.windll", create=True) as win:
            backend = com.return_value
            backend.folder_identity.side_effect = lambda path: ("store", path)
            win.user32.MessageBoxW.return_value = 6
            for count in (1, 3, 5, 8, 20):
                with self.subTest(count=count):
                    backend.reset_mock()
                    win.reset_mock()
                    paths = [f"账户/目录{i}" for i in range(count)]
                    backend.pick_mail_folder.side_effect = [(p, ("store", p)) for p in paths]
                    self.assertEqual(list(runtime._pick_outlook(count, background=True)), paths)
                    self.assertEqual(backend.pick_mail_folder.call_count, count)
                    win.user32.MessageBoxW.assert_called_once()
                    self.assertIn("自动分批", win.user32.MessageBoxW.call_args.args[1])
            win.reset_mock()
            first = ("A/B", ("store", "A/B"))
            before = (self.home/"config.json").read_bytes()
            for second in (None, first, ("A/C", first[1])):
                backend.pick_mail_folder.side_effect = [first, second]
                result = runtime.setup_memory([], False, False, "initial", self.scope)
                self.assertEqual(result["status"], "not_started")
                self.assertEqual((self.home/"config.json").read_bytes(), before)
                self.assertIsNone(runtime.mail_job.status(self.home))
            win.user32.MessageBoxW.assert_not_called()

    def test_worker_drains_without_followup_after_restart(self):
        from aimem.email.backend import RecentEmailScan
        from unittest.mock import Mock
        stop = Mock()
        stop.is_set.return_value = False
        stop.wait.side_effect = [False, True]
        self.start()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com:
            backend = com.return_value
            backend.folder_identity.side_effect = lambda f: tuple(self.selected[f])
            backend.scan_window.return_value = RecentEmailScan([])
            runtime._mail_loop(stop)
            self.assertEqual(runtime.mail_job.status(self.home)["rounds"], 1)
            stop.wait.side_effect = [False, False, False, True]
            runtime._mail_loop(stop)
            self.assertEqual(runtime.mail_job.status(self.home)["state"], "completed")
            self.assertEqual(backend.scan_window.call_count, 6)

    def test_replacement_rejects_stale_control(self):
        self.start()
        cfg, _ = runtime.load_local()
        next_job = runtime.mail_job.enqueue(cfg)
        with self.assertRaises(ValueError):
            self.control("cancel")
        self.assertEqual(runtime.mail_job.status(self.home), next_job)

    def test_five_folder_all_history_across_default_window_limit(self):
        from datetime import datetime, timedelta, timezone
        from aimem.email.backend import RecentEmailScan
        self.selected = {f"Account/项目{i}":["store",str(i)] for i in range(5)}
        cfg = Config.load()
        cfg.email.pop("budget")
        cfg.save()
        floor = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(days=8505)
        self.scope["history"] = {"mode":"all","from":floor.isoformat()}
        self.start()
        with patch("aimem.email.outlook_com.OutlookCOMBackend") as com:
            backend = com.return_value
            backend.folder_identity.side_effect = lambda f: tuple(self.selected[f])
            backend.scan_window.return_value = RecentEmailScan([])
            for _ in range(7):
                final = self.step()
            self.assertEqual(final["state"], "completed", final)
            for folder in self.selected:
                spans = [c.args[1] for c in backend.scan_window.call_args_list if c.args[0] == folder]
                self.assertEqual(spans[0].start, floor)
                self.assertEqual(spans[-1].end.isoformat(), final["cutoff"])
                self.assertTrue(all(a.end == b.start for a,b in zip(spans, spans[1:])))
