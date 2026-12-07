import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "dsh-plugin"))

from aimem.config import Config
from aimem.db import connect, init_db
from aimem.email.backend import EmailFull
from aimem.email.ingest import ingest_email
from aimem.retrieval import dedupe_rows_by_source

_ORIG_PLATFORM = sys.platform
_ORIG_VERSION_INFO = sys.version_info
_STUB_MSVCRT = "msvcrt" not in sys.modules
if _STUB_MSVCRT:
    sys.modules["msvcrt"] = types.SimpleNamespace()
sys.platform = "win32"
sys.version_info = (3, 12, 0, "final", 0)
try:
    import plugin_runtime
finally:
    sys.platform = _ORIG_PLATFORM
    sys.version_info = _ORIG_VERSION_INFO
    if _STUB_MSVCRT:
        sys.modules.pop("msvcrt", None)


def _make_cfg(tmp_dir: str) -> Config:
    root = Path(tmp_dir)
    cfg = Config(home=root)
    cfg.db_path = root / "aimem.db"
    cfg.sources = {}
    cfg.embedding = {"enabled": False}
    cfg.preferences = {"enabled": True}
    return cfg


class PluginRuntimeVNextTest(unittest.TestCase):
    def test_remember_instant_preference_and_tombstone(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            api = plugin_runtime.LocalApi(cfg)
            try:
                # Should not call local_embedding during remember
                orig_embed = plugin_runtime.local_embedding
                plugin_runtime.local_embedding = lambda *_a, **_kw: (_ for _ in ()).throw(
                    AssertionError("local_embedding must not be called in remember"))
                try:
                    res = api.remember(
                        "以后请用中文回答，保持简洁",
                        kind="preference",
                        key="language",
                        value="用中文回答，保持简洁",
                    )
                finally:
                    plugin_runtime.local_embedding = orig_embed

                self.assertEqual(res["status"], "remembered")
                self.assertTrue(res["preference_snapshot_updated"])
                self.assertEqual(res["embedded"], "disabled")

                snap_path = cfg.home / "prompt-preferences.json"
                self.assertTrue(snap_path.is_file())
                snap = json.loads(snap_path.read_text(encoding="utf-8"))
                self.assertIn("中文", snap.get("text", ""))

                # Tombstone protection: retracting prevents remember from resurrecting
                api.store.retract(res["memory_id"], reason="user_undo")
                res2 = api.remember(
                    "以后请用中文回答，保持简洁",
                    kind="preference",
                    key="language",
                    value="用中文回答，保持简洁",
                )
                self.assertEqual(res2["status"], "retracted")
                self.assertEqual(api.store.get(res["memory_id"])["status"], "retracted")
            finally:
                api.conn.close()

    def test_dedupe_rows_by_source_top_k(self):
        rows = [
            {"evidence_id": "e1", "source_id": "thread-A", "excerpt": "one"},
            {"evidence_id": "e2", "source_id": "thread-A", "excerpt": "two"},
            {"evidence_id": "e3", "source_id": "thread-A", "excerpt": "three"},
            {"evidence_id": "e4", "source_id": "thread-B", "excerpt": "four"},
            {"evidence_id": "e5", "source_id": "thread-C", "excerpt": "five"},
        ]
        out = dedupe_rows_by_source(rows, limit=3, max_per_source=1)
        self.assertEqual([r["source_id"] for r in out], ["thread-A", "thread-B", "thread-C"])

    def test_recall_includes_digested_outlook_kg_and_degrades_bge(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            api = plugin_runtime.LocalApi(cfg)
            try:
                # Ingest an Outlook email directly into local SQLite
                with api.conn:
                    ingest_email(
                        api.store,
                        EmailFull("entry-1", "Project Orion Release", body="Orion launch is Friday.", sender="alice@example.com"),
                        auto=True,
                    )
                    # Add a KG node/edge linked to memory/evidence
                    api.conn.execute(
                        "INSERT OR IGNORE INTO graph_node(node_id, kind, name)"
                        " VALUES('n1', 'project', 'Orion')"
                    )
                    api.conn.execute(
                        "INSERT OR IGNORE INTO graph_node(node_id, kind, name)"
                        " VALUES('n2', 'person', 'Alice')"
                    )
                    ev = api.conn.execute("SELECT evidence_id FROM evidence LIMIT 1").fetchone()[0]
                    api.conn.execute(
                        "INSERT OR IGNORE INTO graph_edge(edge_id, src, dst, rel, status, evidence_id)"
                        " VALUES('edge-1', 'n1', 'n2', 'owned_by', 'active', ?)",
                        (ev,),
                    )

                # Simulate BGE enabled but failing at runtime -> must degrade cleanly
                api._can_embed = lambda: True
                api._semantic_evidence = lambda *_a, **_kw: (_ for _ in ()).throw(ConnectionError("bge down"))

                res = api.recall("Orion", limit=3)
                self.assertFalse(res["abstained"])
                self.assertTrue(any("Orion" in (r.get("excerpt") or "") for r in res["evidence"]))
                self.assertTrue(any(e.get("rel") == "owned_by" for e in res.get("graph_edges", [])))
            finally:
                api.conn.close()

    def test_semantic_evidence_joins_memory_evidence_and_hydrates_kg_neighbor(self):
        import aimem.embed as embed_mod
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"enabled": True, "base_url": "http://127.0.0.1:1/v1"}
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            api = plugin_runtime.LocalApi(cfg)
            try:
                with api.conn:
                    ev1 = api.store.add_evidence(
                        kind="session_message", source_type="dsh", source_id="sess-1",
                        excerpt="Phoenix migration note")
                    mid, _, _ = api.store.add_memory(
                        predicate="事实", value="Phoenix migration note",
                        source_type="dsh", source_id="sess-1", status="active")
                    api.store.link_evidence(mid, ev1)

                    # Separate KG neighbor evidence that does NOT contain query literal "Orion"
                    ev_kg = api.store.add_evidence(
                        kind="session_message", source_type="dsh", source_id="sess-2",
                        excerpt="Dependency ledger details for release checklist")
                    api.conn.execute("INSERT INTO graph_node(node_id, kind, name) VALUES('n1', 'project', 'Orion')")
                    api.conn.execute("INSERT INTO graph_node(node_id, kind, name) VALUES('n2', 'doc', 'Checklist')")
                    api.conn.execute(
                        "INSERT INTO graph_edge(edge_id, src, dst, rel, status, evidence_id)"
                        " VALUES('e-kg', 'n1', 'n2', 'references', 'active', ?)", (ev_kg,))

                orig_vs = embed_mod.vector_search
                embed_mod.vector_search = lambda *_a, **_kw: [(mid, 0.95)]
                try:
                    sem_hits = api._semantic_evidence("unrelated query")
                    self.assertEqual(sem_hits, [(ev1, 0.95)])
                    res = api.recall("Orion", limit=3)
                    eids = {r["evidence_id"] for r in res["evidence"]}
                    self.assertIn(ev_kg, eids)
                finally:
                    embed_mod.vector_search = orig_vs
            finally:
                api.conn.close()

    def test_passive_sync_cooldown_and_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            calls = []
            started = threading.Event()
            release = threading.Event()

            def fake_runner():
                calls.append(1)
                started.set()
                release.wait(timeout=2)

            # First trigger runs
            ok1 = plugin_runtime.maybe_start_passive_sync(cfg, interval_hours=24, delay_s=0, runner=fake_runner)
            self.assertTrue(ok1)
            self.assertTrue(started.wait(timeout=2))

            # Concurrent trigger while first is running is skipped
            ok2 = plugin_runtime.maybe_start_passive_sync(cfg, interval_hours=24, delay_s=0, runner=fake_runner)
            self.assertFalse(ok2)
            release.set()
            time.sleep(0.05)
            self.assertEqual(len(calls), 1)

            # Disabled when interval_hours <= 0
            ok3 = plugin_runtime.maybe_start_passive_sync(cfg, interval_hours=0, delay_s=0, runner=fake_runner)
            self.assertFalse(ok3)

    def test_passive_sync_failure_backoff_and_busy_retry_after(self):
        from datetime import datetime, timezone
        from sync_receipt import record
        from aimem.sync_lock import sync_lock
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            # Failed/partial receipt sets last_attempt_at -> backoff blocks immediate retry
            record(cfg, {"status": "partial", "finished_at": datetime.now(timezone.utc).isoformat()})
            ran = []
            ok = plugin_runtime.maybe_start_passive_sync(
                cfg, interval_hours=24, retry_hours=1.0, delay_s=0, runner=lambda: ran.append(1))
            self.assertFalse(ok)
            self.assertEqual(ran, [])

            # sync_now returns retry_after_ms when lock is held
            orig_load = plugin_runtime.load_local
            plugin_runtime.load_local = lambda: (cfg, True)
            try:
                with sync_lock(cfg.db_path):
                    busy = plugin_runtime.sync_now()
                self.assertEqual(busy["status"], "busy")
                self.assertIn("retry_after_ms", busy)
            finally:
                plugin_runtime.load_local = orig_load

    def test_outlook_safe_received_utc_strips_bogus_tz(self):
        from datetime import datetime, timezone
        from aimem.email.outlook_com import _safe_received_utc

        class FakeProp:
            def GetProperty(self, _prop):
                raise RuntimeError("no mapi")

        local_now = datetime(2026, 12, 7, 14, 41, 47)
        expected_utc = local_now.astimezone().astimezone(timezone.utc)

        # Case 1: naive local datetime
        item1 = types.SimpleNamespace(PropertyAccessor=FakeProp(), ReceivedTime=local_now)
        self.assertEqual(_safe_received_utc(item1), expected_utc)

        # Case 2: pywin32 bogus UTC tzinfo on local wall-clock
        item2 = types.SimpleNamespace(PropertyAccessor=FakeProp(), ReceivedTime=local_now.replace(tzinfo=timezone.utc))
        self.assertEqual(_safe_received_utc(item2), expected_utc)


if __name__ == "__main__":
    unittest.main()