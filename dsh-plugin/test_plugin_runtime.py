import json
import os
import sys
import tempfile
import threading
import time
import types
import pydantic  # Load native types before emulating the Windows runtime.
import unittest
from pathlib import Path
from unittest import mock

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

    def test_idle_sync_dual_signal_dsh_zstd_and_preschema_db(self):
        import zstandard as zstd
        from aimem.extract.registry import file_fingerprint
        from sync_receipt import record

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            dsh_root = Path(tmp) / "dsh_sessions"
            sess_dir = dsh_root / "proj" / "session-1"
            sess_dir.mkdir(parents=True)
            zst_path = sess_dir / "session.v4.jsonl.zstd"
            zst_path.write_bytes(zstd.ZstdCompressor().compress(b'{"type":"session","cwd":"/tmp/proj"}\n'))
            cfg.sources = {"dsh": str(dsh_root)}

            # Missing memory.db must not create it
            self.assertFalse(plugin_runtime._has_unembedded_active(cfg))
            self.assertFalse(cfg.db_path.exists())

            # Receipt-only pre-schema DB must not crash
            record(cfg, {"status": "ok", "finished_at": "2099-01-01T00:00:00Z"})
            self.assertTrue(cfg.db_path.exists())
            dirty, max_mtime = plugin_runtime._check_idle_dirty(cfg)
            self.assertTrue(dirty)
            self.assertGreater(max_mtime, 0.0)

            # Initialize full schema; recent last_success_at within 24h must NOT block idle sync
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            calls = []
            mon = plugin_runtime.IdleSyncMonitor(
                cfg_loader=lambda: cfg, idle_seconds=60.0, cooldown_minutes=30.0,
                runner=lambda: calls.append(1),
            )
            now_m = time.monotonic() + 120.0
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=now_m - 120.0):
                # Active file mtime suppresses idle sync
                self.assertFalse(mon.step(now_wall=max_mtime + 10.0, now_mono=now_m))
                # Quiet file mtime + quiet MCP fires once
                self.assertTrue(mon.step(now_wall=max_mtime + 120.0, now_mono=now_m))
                self.assertEqual(len(calls), 1)
                # Idle cooldown blocks immediate re-fire
                self.assertFalse(mon.step(now_wall=max_mtime + 121.0, now_mono=now_m + 1.0))

            # Active MCP activity suppresses idle sync even when file is quiet
            mon2 = plugin_runtime.IdleSyncMonitor(
                cfg_loader=lambda: cfg, idle_seconds=60.0, cooldown_minutes=30.0,
                runner=lambda: calls.append(2),
            )
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=now_m - 10.0):
                self.assertFalse(mon2.step(now_wall=max_mtime + 120.0, now_mono=now_m))
            self.assertEqual(len(calls), 1)

            # Clean files table entry matching fingerprint clears dirty flag
            key, size, mtime = file_fingerprint("dsh", sess_dir)
            conn = connect(cfg.db_path)
            with conn:
                conn.execute(
                    "INSERT INTO files(path, source, size, mtime, status) VALUES(?,?,?,?,?)",
                    (key, "dsh", size, mtime, "ok"),
                )
            conn.close()
            dirty_after, _ = plugin_runtime._check_idle_dirty(cfg)
            self.assertFalse(dirty_after)

    def test_idle_sync_disable_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            with mock.patch.dict(os.environ, {"AIMEM_IDLE_SYNC_SECONDS": "0"}):
                mon = plugin_runtime.IdleSyncMonitor(cfg_loader=lambda: cfg)
                self.assertFalse(mon.start())
                self.assertFalse(mon.step())
            with mock.patch.dict(os.environ, {"AIMEM_IDLE_SYNC_SECONDS": "60", "AIMEM_IDLE_SYNC_COOLDOWN_MINUTES": "0"}):
                mon2 = plugin_runtime.IdleSyncMonitor(cfg_loader=lambda: cfg)
                self.assertFalse(mon2.start())
                self.assertFalse(mon2.step())

    def test_sync_and_record_embedding_guards(self):
        from aimem.embed import LOCAL_BGE_DIM, LOCAL_BGE_MODEL, LOCAL_BGE_SPACE

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            conn = connect(cfg.db_path)
            init_db(conn)
            conn.close()

            with mock.patch("aimem.scheduler.sync", return_value={"sources": {}, "email": {"status": "disabled"}, "dreaming": {"status": "ok"}, "counts": {}, "graph": {}}), \
                 mock.patch.object(plugin_runtime, "local_embedding") as mock_le:
                # (a) 0 active rows -> skips local_embedding, vector_index_ready=True
                r0 = plugin_runtime._sync_and_record(cfg)
                self.assertTrue(r0["vector_index_ready"])
                self.assertEqual(r0["embedding"]["status"], "ok")
                mock_le.assert_not_called()

                # (b) cached under LOCAL_BGE_SPACE + model -> skips local_embedding
                conn = connect(cfg.db_path)
                with conn:
                    conn.execute(
                        "INSERT INTO memory(memory_id, subject, predicate, value, status, source_type, recorded_at)"
                        " VALUES('m1', 'user', '事实', 'v1', 'active', 'dsh_chat', '2026-01-01T00:00:00Z')"
                    )
                    conn.execute(
                        "INSERT INTO memory_embedding(memory_id, model, dim, vec) VALUES(?,?,?,?)",
                        ("m1", LOCAL_BGE_SPACE + LOCAL_BGE_MODEL, LOCAL_BGE_DIM, b"\x00" * (4 * LOCAL_BGE_DIM)),
                    )
                conn.close()
                r1 = plugin_runtime._sync_and_record(cfg)
                self.assertTrue(r1["vector_index_ready"])
                mock_le.assert_not_called()

                # (c) truncated blob -> _has_unembedded_active=True -> invokes local_embedding
                conn = connect(cfg.db_path)
                with conn:
                    conn.execute("UPDATE memory_embedding SET vec = ? WHERE memory_id = 'm1'", (b"\x00\x01",))
                conn.close()
                with mock.patch("aimem.scheduler.refresh_local_index", return_value={"status": "ok", "count": 1, "dim": LOCAL_BGE_DIM, "new": 1}):
                    r2 = plugin_runtime._sync_and_record(cfg)
                    self.assertTrue(r2["vector_index_ready"])
                    mock_le.assert_called_once()

                # (d) embedding.enabled=False -> skips local_embedding, vector_index_ready=False
                mock_le.reset_mock()
                cfg.embedding = {"provider": "local-bge", "enabled": False}
                r3 = plugin_runtime._sync_and_record(cfg)
                self.assertFalse(r3["vector_index_ready"])
                self.assertEqual(r3["embedding"]["status"], "disabled")
                mock_le.assert_not_called()

    def test_idle_sync_clean_shutdown_and_passive_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            api = plugin_runtime.LocalApi(cfg)
            try:
                api.remember("记住要跑完整测试", kind="fact", scope="proj")
            finally:
                api.conn.close()

            started = threading.Event()
            release = threading.Event()
            calls = []

            def blocking_runner():
                calls.append(1)
                started.set()
                release.wait(timeout=3.0)

            mon = plugin_runtime.IdleSyncMonitor(
                cfg_loader=lambda: cfg, idle_seconds=0.01, cooldown_minutes=30.0,
                poll_seconds=0.02, runner=blocking_runner,
            )
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=0.0):
                self.assertTrue(mon.start())
                self.assertTrue(started.wait(timeout=2.0))
                release.set()
                mon.stop(timeout=2.0)
            self.assertEqual(len(calls), 1)
            self.assertFalse(mon._thread.is_alive())

            # Test passive sync join helper
            started2 = threading.Event()
            release2 = threading.Event()
            ok = plugin_runtime.maybe_start_passive_sync(
                cfg, interval_hours=24,
                runner=lambda: (started2.set(), release2.wait(timeout=2.0)),
            )
            self.assertTrue(ok)
            self.assertTrue(started2.wait(timeout=2.0))
            release2.set()
            plugin_runtime.join_passive_sync(timeout=2.0)

    def test_create_server_guidance_and_preference_isolation(self):
        class _FakeFastMCP:
            def __init__(self, _name, instructions=""):
                self.instructions = instructions
                self.tools = {}

            def tool(self, name=None, **_kwargs):
                def _dec(fn):
                    self.tools[name or fn.__name__] = fn
                    return fn
                return _dec

        fake_fastmcp = types.ModuleType("mcp.server.fastmcp")
        fake_fastmcp.FastMCP = _FakeFastMCP
        fake_server_mod = types.ModuleType("mcp.server")
        fake_mcp_mod = types.ModuleType("mcp")
        with mock.patch.dict(sys.modules, {
            "mcp": fake_mcp_mod,
            "mcp.server": fake_server_mod,
            "mcp.server.fastmcp": fake_fastmcp,
        }), tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            api = plugin_runtime.LocalApi(cfg)
            try:
                server, _ = plugin_runtime.create_server(api)
                self.assertIn("@aimem", server.instructions)
                self.assertIn("@aimem", server.tools["recall"].__doc__)
                self.assertIn("scope", server.tools["remember"].__doc__)
                import inspect
                params = inspect.signature(server.tools["configure_llm"]).parameters
                self.assertEqual(list(params), ["enabled", "allowed_sources", "model"])
                self.assertNotIn("auto_promote_threshold", params)

                api.remember("项目使用 PostgreSQL", kind="decision", scope="orion")
                self.assertFalse((cfg.home / "prompt-preferences.json").exists())
            finally:
                api.conn.close()

    def test_idle_sync_remember_dirty_error_cooldown_and_live_cfg(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg1 = _make_cfg(tmp)
            cfg1.embedding = {"provider": "local-bge", "enabled": True}
            api = plugin_runtime.LocalApi(cfg1)
            try:
                api.remember("remembered fact without sources", kind="fact", scope="proj")
            finally:
                api.conn.close()

            seen_cfgs = []

            def failing_runner():
                seen_cfgs.append(current_cfg.sources)
                raise RuntimeError("boom")

            current_cfg = cfg1
            mon = plugin_runtime.IdleSyncMonitor(
                cfg_loader=lambda: current_cfg, idle_seconds=60.0, cooldown_minutes=30.0,
                runner=failing_runner,
            )
            now_m = time.monotonic() + 120.0
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=now_m - 120.0):
                # Fires on remember-only dirty row even though runner fails
                self.assertFalse(mon.step(now_wall=time.time(), now_mono=now_m))
                self.assertEqual(len(seen_cfgs), 1)
                # Cooldown prevents immediate retry after failure
                self.assertFalse(mon.step(now_wall=time.time(), now_mono=now_m + 5.0))
                self.assertEqual(len(seen_cfgs), 1)

            # Live cfg reload picks up new source
            cfg2 = _make_cfg(tmp)
            cfg2.embedding = {"provider": "local-bge", "enabled": True}
            dsh2 = Path(tmp) / "live_dsh"
            dsh2.mkdir()
            cfg2.sources = {"dsh": str(dsh2)}
            current_cfg = cfg2
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=now_m - 120.0):
                self.assertFalse(mon.step(now_wall=time.time(), now_mono=now_m + 3600.0))
            self.assertEqual(seen_cfgs[-1], {"dsh": str(dsh2)})

    def test_idle_sync_probe_error_does_not_kill_monitor(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            api = plugin_runtime.LocalApi(cfg)
            try:
                api.remember("remembered fact for probe recovery", kind="fact", scope="proj")
            finally:
                api.conn.close()

            attempts = {"n": 0}
            done = threading.Event()

            def flaky_loader():
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise OSError("transient lock")
                return cfg

            mon = plugin_runtime.IdleSyncMonitor(
                cfg_loader=flaky_loader, idle_seconds=0.01, cooldown_minutes=30.0,
                poll_seconds=0.02, runner=lambda: done.set(),
            )
            with mock.patch.object(plugin_runtime, "_get_last_mcp_activity", return_value=0.0):
                self.assertTrue(mon.start())
                self.assertTrue(done.wait(timeout=2.0))
                mon.stop(timeout=2.0)
            self.assertGreaterEqual(attempts["n"], 2)

    def test_terminate_active_children_reaps_running_child(self):
        import embedding_runtime

        events = []

        class _FakeChild:
            def __init__(self):
                self.alive = True

            def poll(self):
                return None if self.alive else 0

            def terminate(self):
                events.append("terminate")
                self.alive = False

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                return 0

        fake = _FakeChild()
        with embedding_runtime._CHILDREN_LOCK:
            embedding_runtime._ACTIVE_CHILDREN.add(fake)
        try:
            count = embedding_runtime.terminate_active_children(timeout=2.0)
            self.assertEqual(count, 1)
            self.assertEqual(events[0], "terminate")
            self.assertEqual(events[1], ("wait", 2.0))

            # Once shutting down, local_embedding must refuse to spawn new children
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "embed" / "bin").mkdir(parents=True)
                (root / "embed" / "bge-small-zh-v1.5-q8_0.gguf").write_bytes(b"g")
                (root / "embed" / "bin" / "llama-server.exe").write_bytes(b"e")
                cfg = _make_cfg(tmp)
                cfg.embedding = {"provider": "local-bge", "enabled": True}
                with mock.patch.object(embedding_runtime.subprocess, "Popen") as mock_popen:
                    with embedding_runtime.local_embedding(root, cfg):
                        pass
                    mock_popen.assert_not_called()
        finally:
            with embedding_runtime._CHILDREN_LOCK:
                embedding_runtime._ACTIVE_CHILDREN.discard(fake)
                embedding_runtime._SHUTTING_DOWN = False

    def test_wrong_model_space_triggers_embedding_and_activity_tracking(self):
        from aimem.embed import LOCAL_BGE_DIM

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            conn = connect(cfg.db_path)
            init_db(conn)
            with conn:
                conn.execute(
                    "INSERT INTO memory(memory_id, subject, predicate, value, status, source_type, recorded_at)"
                    " VALUES('m-space', 'user', '事实', 'v1', 'active', 'dsh_chat', '2026-01-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO memory_embedding(memory_id, model, dim, vec) VALUES(?,?,?,?)",
                    ("m-space", "wrong-space:other-model", LOCAL_BGE_DIM, b"\x00" * (4 * LOCAL_BGE_DIM)),
                )
            conn.close()
            self.assertTrue(plugin_runtime._has_unembedded_active(cfg))

            api = plugin_runtime.LocalApi(cfg)
            try:
                before = plugin_runtime._get_last_mcp_activity()
                time.sleep(0.01)
                with mock.patch.object(plugin_runtime, "load_local", return_value=(cfg, True)):
                    api.status()
                after_status = plugin_runtime._get_last_mcp_activity()
                self.assertGreater(after_status, before)
                time.sleep(0.01)
                api.memory_graph(node="nonexistent", evidence_only=True)
                self.assertGreater(plugin_runtime._get_last_mcp_activity(), after_status)
            finally:
                api.conn.close()

    def test_main_shutdown_sequence_cleans_up_monitor_passive_and_children(self):
        import embedding_runtime

        events = []

        class _FakeServer:
            def run(self):
                events.append("server.run")
                raise RuntimeError("eof")

        class _FakeMonitor:
            def start(self):
                events.append("monitor.start")
                return True

            def stop(self, timeout=10.0):
                events.append(("monitor.stop", timeout))

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = _make_cfg(tmp.name)
        conn = connect(cfg.db_path)
        self.addCleanup(conn.close)
        init_db(conn)
        fake_api = types.SimpleNamespace(cfg=cfg, conn=conn)
        with mock.patch.object(plugin_runtime, "_ensure_utf8"), \
             mock.patch.object(plugin_runtime, "create_server", return_value=(_FakeServer(), fake_api)), \
             mock.patch.object(plugin_runtime, "maybe_start_passive_sync", side_effect=lambda *_a, **_kw: events.append("passive.start") or True), \
             mock.patch.object(plugin_runtime, "IdleSyncMonitor", return_value=_FakeMonitor()), \
             mock.patch.object(plugin_runtime, "join_passive_sync", side_effect=lambda timeout=10.0: events.append(("passive.join", timeout))), \
             mock.patch.object(embedding_runtime, "terminate_active_children", side_effect=lambda timeout=5.0: events.append(("children.terminate", timeout)) or 0):
            with self.assertRaises(RuntimeError):
                plugin_runtime.main()

        self.assertEqual(
            events,
            [
                "passive.start",
                "monitor.start",
                "server.run",
                ("monitor.stop", 10.0),
                ("passive.join", 10.0),
                ("children.terminate", 5.0),
            ],
        )

    def test_remember_pending_includes_retry_after_ms(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            api = plugin_runtime.LocalApi(cfg)
            try:
                with mock.patch.object(api, "_can_embed", return_value=True), \
                     mock.patch.object(threading.Thread, "start"):
                    res = api.remember("Project Nova uses DuckDB", kind="decision", scope="nova")
                self.assertEqual(res["embedded"], "pending")
                self.assertEqual(res["retry_after_ms"], 2000)

                with mock.patch.object(api, "_can_embed", return_value=False):
                    res_off = api.remember("No embed", kind="fact", scope="nova")
                self.assertEqual(res_off["embedded"], "disabled")
                self.assertNotIn("retry_after_ms", res_off)
            finally:
                api.conn.close()

    def test_recall_serializes_lock_and_catches_up_dsh_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            api = plugin_runtime.LocalApi(cfg)
            try:
                with mock.patch.object(api, "_can_embed", return_value=False):
                    r1 = api.remember("Orion uses PostgreSQL", kind="decision", scope="orion")
                    mid = r1["memory_id"]

                # Also insert a non-dsh_chat memory that should NOT be caught up by recall
                with api.conn:
                    api.conn.execute(
                        "INSERT INTO memory(memory_id, subject, predicate, value, status, source_type, recorded_at)"
                        " VALUES('m-file-skip', 'user', '事实', 'file fact', 'active', 'dsh_session', '2026-01-01T00:00:00Z')"
                    )

                # Case 1: lock busy -> recall degrades cleanly without spawning local_embedding
                busy_lock = threading.Lock()
                busy_lock.acquire()
                orig_acquire = plugin_runtime._acquire_embed_lock
                try:
                    with mock.patch.object(plugin_runtime, "_get_embed_lock", return_value=busy_lock), \
                         mock.patch.object(plugin_runtime, "_acquire_embed_lock", side_effect=lambda timeout=15.0: orig_acquire(timeout=0.02)), \
                         mock.patch.object(api, "_can_embed", return_value=True), \
                         mock.patch.object(plugin_runtime, "local_embedding") as mock_le:
                        out_busy = api.recall("Orion PostgreSQL", scope="orion")
                    mock_le.assert_not_called()
                    self.assertTrue(out_busy["memory"])
                finally:
                    busy_lock.release()

                # Case 2: lock free -> recall catches up only dsh_chat active row before searching
                embedded_ids = []
                from contextlib import contextmanager

                @contextmanager
                def _fake_local_embed(c):
                    c.embedding["base_url"] = "http://127.0.0.1:1/v1"
                    try:
                        yield
                    finally:
                        c.embedding.pop("base_url", None)

                with mock.patch.object(api, "_can_embed", return_value=True), \
                     mock.patch.object(plugin_runtime, "local_embedding", side_effect=_fake_local_embed), \
                     mock.patch("aimem.embed.embed_memory", side_effect=lambda _c, _conn, m, _t: embedded_ids.append(m) or True), \
                     mock.patch("aimem.embed.vector_search", return_value=[]):
                    api.recall("Orion PostgreSQL", scope="orion")
                self.assertEqual(embedded_ids, [mid])
            finally:
                api.conn.close()

    def test_sync_and_record_holds_embed_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            cfg.embedding = {"provider": "local-bge", "enabled": True}
            from contextlib import contextmanager
            held_during_embed = []
            lock = plugin_runtime._get_embed_lock()

            @contextmanager
            def _fake_le(_cfg):
                held_during_embed.append(lock.locked())
                yield

            import aimem.scheduler
            import sync_receipt

            with mock.patch.object(aimem.scheduler, "sync", return_value={"sources": {}, "email": {"status": "disabled"}, "dreaming": {"status": "ok"}, "counts": {}, "graph": {}}), \
                 mock.patch.object(plugin_runtime, "_has_unembedded_active", return_value=True), \
                 mock.patch.object(plugin_runtime, "local_embedding", side_effect=_fake_le), \
                 mock.patch.object(aimem.scheduler, "refresh_local_index", return_value={"status": "ok", "count": 1, "new": 1, "dim": 512}), \
                 mock.patch.object(sync_receipt, "record"):
                rep = plugin_runtime._sync_and_record(cfg)
            self.assertEqual(held_during_embed, [True])
            self.assertEqual(rep["status"], "ok")

    def test_assign_child_to_job_and_failure_fallback(self):
        import embedding_runtime

        class _FakeK32:
            def __init__(self, set_ok=1, assign_ok=1):
                self.set_ok = set_ok
                self.assign_ok = assign_ok
                self.calls = []

            def CreateJobObjectW(self, sec, name):
                self.calls.append("CreateJobObjectW")
                return 1234

            def SetInformationJobObject(self, job, cls, info, size):
                self.calls.append(("SetInformationJobObject", job, cls, size))
                return self.set_ok

            def AssignProcessToJobObject(self, job, proc):
                self.calls.append(("AssignProcessToJobObject", job, proc))
                return self.assign_ok

            def CloseHandle(self, h):
                self.calls.append(("CloseHandle", h))
                return 1

        child = types.SimpleNamespace(_handle=9999)
        prev_job = embedding_runtime._JOB_HANDLE
        try:
            embedding_runtime._JOB_HANDLE = None
            k32_fail = _FakeK32(set_ok=0)
            with mock.patch.object(embedding_runtime, "_is_windows", return_value=True), \
                 mock.patch.object(embedding_runtime, "_get_kernel32", return_value=k32_fail):
                self.assertFalse(embedding_runtime._assign_child_to_job(child))
            self.assertIn(("CloseHandle", 1234), k32_fail.calls)
            self.assertIsNone(embedding_runtime._JOB_HANDLE)

            k32_ok = _FakeK32(set_ok=1, assign_ok=1)
            with mock.patch.object(embedding_runtime, "_is_windows", return_value=True), \
                 mock.patch.object(embedding_runtime, "_get_kernel32", return_value=k32_ok):
                self.assertTrue(embedding_runtime._assign_child_to_job(child))
            self.assertEqual(embedding_runtime._JOB_HANDLE, 1234)
            self.assertIn(("AssignProcessToJobObject", 1234, 9999), k32_ok.calls)
        finally:
            embedding_runtime._JOB_HANDLE = prev_job


class AdminConfigTest(unittest.TestCase):
    def test_status_missing_db_is_read_only(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}):
                status = plugin_runtime.admin_status()
            self.assertTrue(status["ok"])
            self.assertFalse(status["db"])
            self.assertEqual(status["active"], 0)
            self.assertFalse((Path(tmp) / "memory.db").exists())
            self.assertIsNone(status["outlook"]["selected_folders"])
            self.assertIsNone(status["llm"]["summary_since"])

    def test_status_reports_selected_folders_and_summary_since(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({
                "llm": {"enabled": True, "summary_since": "2026-12-13T10:00:00+00:00", "summary_incremental": False},
                "email": {
                    "outlook_access": True,
                    "plugin_outlook_folders": ["user@example.com/Inbox", "user@example.com/Sent", "user@example.com/Archive"],
                    "memory_scope": {"folders": ["user@example.com/Inbox"], "history": {"mode": "recent_days", "days": 90}},
                },
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}):
                status = plugin_runtime.admin_status()
            self.assertEqual(status["outlook"]["folders"], 3)
            self.assertEqual(status["outlook"]["selected_folders"], 1)
            self.assertEqual(status["llm"]["summary_since"], "2026-12-13T10:00:00+00:00")
            self.assertFalse(status["llm"]["incremental_ai"])

    def test_set_llm_validates_and_persists_only_preferences(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            env = {"AIMEM_HOME": tmp, "DSH_HOME": tmp}
            with mock.patch.dict(os.environ, env), mock.patch.object(
                    plugin_runtime, "writer_lock", lambda home: nullcontext()):
                cases = [
                    ({"enabled": True, "allowed_sources": ["email"]}, "unsupported_source"),
                    ({"enabled": True, "threshold": 1.5}, "invalid_request"),
                    ({"enabled": True, "threshold": 0.7}, "invalid_request"),
                    ({"enabled": "yes"}, "invalid_request"),
                    ({"enabled": True, "provider": "deepseek-account"}, "invalid_request"),
                    ({"enabled": True, "model": "deepseek-flash"}, "invalid_request"),
                    ({"enabled": True, "model": {"provider": "", "model": "deepseek-flash"}}, "invalid_request"),
                    ({"enabled": True, "model": {"provider": "deepseek-account"}}, "invalid_request"),
                    ({"enabled": True, "model": {"provider": "a b", "model": "deepseek-flash"}}, "invalid_request"),
                    ({"enabled": True, "base_url": "https://example.test/v1"}, "invalid_request"),
                    ({"enabled": True, "api_key": "sk-test-secret"}, "invalid_request"),
                ]
                for payload, error in cases:
                    self.assertEqual(plugin_runtime.admin_set_llm(payload)["error"], error)
                reply = plugin_runtime.admin_set_llm({"enabled": True, "threshold": 0.7})
                self.assertEqual(reply["fields"], ["threshold"])
                self.assertFalse((Path(tmp) / "config.json").exists())

                saved = plugin_runtime.admin_set_llm({
                    "enabled": True, "allowed_sources": ["dsh"],
                })
                self.assertTrue(saved["ok"])
                self.assertEqual(sorted(saved["llm"]),
                                 ["allowed_sources", "bridge", "default", "enabled", "incremental_ai", "model", "summary_since"])
                self.assertEqual(saved["llm"]["model"]["source"], "dsh")
                cfg = Config.load()
                self.assertEqual(cfg.llm["allowed_sources"], ["dsh"])
                self.assertEqual(cfg.auto_promote_threshold, 0.0)
                self.assertNotIn("provider", cfg.llm)
                self.assertNotIn("api_key", cfg.llm)
                raw = json.loads((Path(tmp) / "config.json").read_text(encoding="utf-8"))
                self.assertEqual(set(raw), {"llm"})
                self.assertEqual(set(raw["llm"]), {"enabled", "allowed_sources", "summary_incremental"})
                self.assertNotIn("sources", raw)
                local, prepared = plugin_runtime.load_local()
                self.assertFalse(prepared)
                self.assertEqual(sorted(local.sources), ["dsh"])
                status = plugin_runtime.admin_status()
                self.assertNotIn("providers", status)
                self.assertFalse(status["llm"]["bridge"]["available"])
                self.assertNotIn("sk-test-secret", json.dumps(status, ensure_ascii=False))

    def test_set_llm_never_touches_promotion_threshold(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            home.joinpath("config.json").write_text(json.dumps({
                "llm": {"enabled": False, "allowed_sources": []},
                "auto_promote_threshold": 0.7,
            }), encoding="utf-8")
            env = {"AIMEM_HOME": tmp, "DSH_HOME": tmp}
            with mock.patch.dict(os.environ, env), mock.patch.object(
                    plugin_runtime, "writer_lock", lambda home: nullcontext()):
                saved = plugin_runtime.admin_set_llm({"enabled": True, "allowed_sources": ["dsh"]})
            self.assertTrue(saved["ok"])
            self.assertNotIn("threshold", saved["llm"])
            raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["auto_promote_threshold"], 0.7)
            self.assertEqual(raw["llm"]["allowed_sources"], ["dsh"])

    def test_set_llm_clears_endpoints_but_keeps_a_route_pin(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            home.joinpath("config.json").write_text(json.dumps({
                "llm": {
                    "enabled": True, "provider": "openrouter", "model": "deepseek/deepseek-chat",
                    "base_url": "https://openrouter.ai/api/v1", "api_key": "sk-old",
                    "allowed_sources": ["dsh"], "extract_kg": {"enabled": True, "provider": "x", "model": "y"},
                },
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}), \
                    mock.patch.object(plugin_runtime, "writer_lock", lambda path: nullcontext()):
                saved = plugin_runtime.admin_set_llm({"enabled": False})
            self.assertTrue(saved["ok"])
            self.assertEqual(saved["llm"]["model"]["source"], "configured")
            raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(set(raw["llm"]),
                             {"enabled", "allowed_sources", "extract_kg", "provider", "model"})
            self.assertEqual(raw["llm"]["extract_kg"], {"enabled": True})
            self.assertNotIn("base_url", raw["llm"])
            self.assertNotIn("api_key", raw["llm"])
            self.assertFalse(raw["llm"]["enabled"])
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}), \
                    mock.patch.object(plugin_runtime, "writer_lock", lambda path: nullcontext()):
                cleared = plugin_runtime.admin_set_llm({"enabled": False, "model": None})
            self.assertEqual(cleared["llm"]["model"]["source"], "dsh")
            raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
            self.assertNotIn("provider", raw["llm"])
            self.assertNotIn("model", raw["llm"])

    def test_set_llm_pins_a_catalog_route(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}), \
                    mock.patch.object(plugin_runtime, "writer_lock", lambda path: nullcontext()):
                saved = plugin_runtime.admin_set_llm({
                    "enabled": True,
                    "model": {"provider": " deepseek-account ", "model": " deepseek-flash "},
                })
                status = plugin_runtime.admin_status()
            self.assertTrue(saved["ok"])
            self.assertEqual(saved["llm"]["model"], {
                "provider": "deepseek-account", "model": "deepseek-flash",
                "label": "deepseek-account / deepseek-flash", "source": "configured",
            })
            self.assertEqual(status["llm"]["model"]["source"], "configured")
            raw = json.loads((Path(tmp) / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["llm"]["provider"], "deepseek-account")
            self.assertEqual(raw["llm"]["model"], "deepseek-flash")

    def test_set_llm_drops_a_malformed_stored_pin(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            home.joinpath("config.json").write_text(json.dumps({
                "llm": {"enabled": True, "provider": "bad provider", "model": "bad model"},
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}), \
                    mock.patch.object(plugin_runtime, "writer_lock", lambda path: nullcontext()):
                before = plugin_runtime.admin_status()
                saved = plugin_runtime.admin_set_llm({"enabled": True})
            self.assertEqual(before["llm"]["model"]["source"], "dsh")
            self.assertEqual(saved["llm"]["model"]["source"], "dsh")
            raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
            self.assertNotIn("provider", raw["llm"])
            self.assertNotIn("model", raw["llm"])

    def test_status_does_not_write_receipt(self):
        from aimem.db import connect, init_db

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"AIMEM_HOME": tmp, "DSH_HOME": tmp}):
                cfg = Config.load()
                conn = connect(cfg.db_path)
                init_db(conn)
                conn.execute(
                    "INSERT INTO memory(memory_id, predicate, value, status, source_type, recorded_at)"
                    " VALUES('m1','p','v','active','dsh','2026-01-01')")
                conn.commit()
                conn.close()
                before = cfg.db_path.stat().st_mtime_ns
                first = plugin_runtime.admin_status()
                second = plugin_runtime.admin_status()
                after = cfg.db_path.stat().st_mtime_ns
            self.assertEqual(first["active"], 1)
            self.assertEqual(second["active"], 1)
            self.assertEqual(before, after)
            self.assertFalse((Path(tmp) / "dsh-plugin.lock").exists())


class LlmBridgeTest(unittest.TestCase):
    """The runtime never owns a model route: it posts to the host bridge instead."""

    ENV = {
        "AIMEM_LLM_BRIDGE_URL": "http://127.0.0.1:8123",
        "AIMEM_LLM_BRIDGE_TOKEN": "t" * 64,
        "AIMEM_LLM_PROVIDER": "deepseek-account",
        "AIMEM_LLM_MODEL": "deepseek-flash",
    }

    def setUp(self):
        from aimem import llm
        self.llm = llm
        llm.clear_cache()

    def tearDown(self):
        self.llm.clear_cache()

    def test_bridge_requires_loopback_and_a_token(self):
        llm = self.llm
        self.assertEqual(llm._bridge({}), {})
        self.assertEqual(llm._bridge({"AIMEM_LLM_BRIDGE_URL": "http://10.0.0.5:8123",
                                      "AIMEM_LLM_BRIDGE_TOKEN": "t"}), {})
        self.assertEqual(llm._bridge({"AIMEM_LLM_BRIDGE_URL": "http://127.0.0.1:8123"}), {})
        self.assertEqual(llm._bridge({"AIMEM_LLM_BRIDGE_TOKEN": "t"}), {})
        got = llm._bridge(dict(self.ENV, AIMEM_LLM_BRIDGE_URL="http://127.0.0.1:8123/"))
        self.assertEqual(got["url"], "http://127.0.0.1:8123")
        self.assertEqual(got["model"], "deepseek-flash")

    def test_resolve_prefers_the_bridge_over_any_config(self):
        with mock.patch.dict(os.environ, self.ENV):
            ep = self.llm.resolve({"provider": "openrouter", "base_url": "https://example.test/v1",
                                   "api_key": "sk-config"})
            tag = self.llm.model_tag({})
        self.assertTrue(ep["bridge"])
        self.assertEqual(ep["base_url"], "http://127.0.0.1:8123")
        self.assertEqual(ep["api_key"], self.ENV["AIMEM_LLM_BRIDGE_TOKEN"])
        self.assertEqual(ep["model"], "deepseek-flash")
        self.assertEqual(tag, "deepseek-account/deepseek-flash")

    def test_chat_posts_to_the_bridge_and_keeps_the_actual_model(self):
        seen = {}

        class _Resp:
            def __init__(self, payload):
                self.data = json.dumps(payload).encode("utf-8")

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            seen["url"] = request.full_url
            seen["auth"] = request.get_header("Authorization")
            seen["body"] = json.loads(request.data.decode("utf-8"))
            return _Resp({"ok": True, "content": "[]",
                          "model": {"provider": "zai-coding-cn", "model": "glm-5.3"}})

        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", fake_urlopen):
            out = self.llm.chat({}, [{"role": "user", "content": "hello"}], max_tokens=32)
            tag = self.llm.model_tag({})
        self.assertEqual(out, "[]")
        self.assertEqual(seen["url"], "http://127.0.0.1:8123/chat")
        self.assertEqual(seen["auth"], "Bearer " + self.ENV["AIMEM_LLM_BRIDGE_TOKEN"])
        self.assertEqual(seen["body"]["messages"], [{"role": "user", "content": "hello"}])
        self.assertEqual(seen["body"]["max_tokens"], 32)
        self.assertEqual(tag, "zai-coding-cn/glm-5.3")

    def test_only_a_configured_pin_rides_on_the_request(self):
        seen = []

        class _Resp:
            def __init__(self, payload):
                self.data = json.dumps(payload).encode("utf-8")

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            seen.append(json.loads(request.data.decode("utf-8")))
            return _Resp({"ok": True, "content": "[]",
                          "model": {"provider": "deepseek-account", "model": "deepseek-flash"}})

        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", fake_urlopen):
            self.llm.chat({}, [{"role": "user", "content": "x"}])
            self.llm.chat({"provider": "zai-coding-cn", "model": "glm-5.3"},
                          [{"role": "user", "content": "x"}])
            tag = self.llm.model_tag({})
        self.assertNotIn("model", seen[0], "follow mode lets the host resolve per call")
        self.assertEqual(seen[1]["model"], {"provider": "zai-coding-cn", "model": "glm-5.3"})
        self.assertEqual(tag, "deepseek-account/deepseek-flash")

    def test_models_reads_the_host_catalog(self):
        class _Resp:
            def __init__(self, payload):
                self.data = json.dumps(payload).encode("utf-8")

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            if not request.full_url.endswith("/models"):
                raise AssertionError("unexpected url " + request.full_url)
            return _Resp({"ok": True, "available": True,
                          "providers": [{"id": "deepseek-account", "name": "DeepSeek",
                                         "models": [{"id": "deepseek-flash", "name": "Flash"}]}],
                          "selection": {"provider": "deepseek-account", "model": "deepseek-flash"}})

        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", fake_urlopen):
            got = self.llm.bridge_models()
        self.assertTrue(got["available"])
        self.assertEqual(got["providers"][0]["models"][0]["id"], "deepseek-flash")
        self.assertEqual(got["selection"]["provider"], "deepseek-account")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.llm.bridge_models(), {})

    def test_invalid_config_pin_falls_back_to_the_harness_route(self):
        with mock.patch.dict(os.environ, self.ENV):
            ep = self.llm.resolve({"provider": "bad provider", "model": "bad model"})
            tag = self.llm.model_tag({"provider": "bad provider", "model": "bad model"})
        self.assertFalse(ep["pinned"])
        self.assertEqual(ep["provider"], "deepseek-account")
        self.assertEqual(ep["model"], "deepseek-flash")
        self.assertEqual(tag, "deepseek-account/deepseek-flash")

    def test_pinned_response_does_not_become_the_follow_route(self):
        class _Resp:
            def __init__(self, payload):
                self.data = json.dumps(payload).encode("utf-8")

            def read(self):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_urlopen(request, timeout=None):
            body = json.loads(request.data.decode("utf-8"))
            assert body["model"] == {"provider": "zai-coding-cn", "model": "glm-5.3"}
            return _Resp({"ok": True, "content": "[]", "model": body["model"]})

        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", fake_urlopen):
            self.llm.chat({"provider": "zai-coding-cn", "model": "glm-5.3"},
                          [{"role": "user", "content": "x"}])
            follow = self.llm.resolve({})
            tag = self.llm.model_tag({})
        self.assertFalse(follow["pinned"])
        self.assertEqual(follow["provider"], "deepseek-account")
        self.assertEqual(follow["model"], "deepseek-flash")
        self.assertEqual(tag, "deepseek-account/deepseek-flash")

    def test_bridge_errors_become_llm_errors(self):
        def fake_urlopen(request, timeout=None):
            raise OSError("connection refused")

        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(self.llm.LLMError) as caught:
                self.llm.chat({}, [{"role": "user", "content": "x"}])
        self.assertIn("bridge_unavailable", str(caught.exception))

    def test_status_reports_an_unreachable_bridge(self):
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch("aimem.llm.urllib.request.urlopen", side_effect=OSError("nope")):
            live = self.llm.bridge_status()
        self.assertFalse(live["available"])
        self.assertEqual(live["reason"], "unreachable")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.llm.bridge_status(), {})


class ReceiptMergeTest(unittest.TestCase):
    def test_disabled_preserves_mail_but_updates_attempt(self):
        from sync_receipt import read, record
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(tmp)
            mail = {"status": "partial", "windows_done": 3}
            record(cfg, {"status": "partial", "finished_at": "a", "outlook": mail})
            record(cfg, {"status": "ok", "finished_at": "b", "outlook": {"status": "disabled"}})
            with closing(connect(cfg.db_path)) as conn:
                result = read(conn)
                self.assertEqual(result["latest"]["outlook"], {"status": "disabled"})
                self.assertEqual(result["latest"]["last_mail"], dict(mail, finished_at="a"))
                self.assertEqual(result["last_attempt_at"], "b")




class ScopeSettingsTest(unittest.TestCase):
    def test_grant_patch(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"AIMEM_HOME":tmp,"DSH_HOME":tmp}), \
                mock.patch.object(plugin_runtime, "writer_lock", lambda home:nullcontext()):
            file=Path(tmp)/"config.json"
            file.write_text(json.dumps({"llm":{"enabled":True,"allowed_sources":["dsh","codex"]}}))
            for extra,expected in [({"model":{"provider":"p","model":"x"}},["dsh","codex"]),
                                    ({"allow_dsh":False},["codex"]),({"allow_dsh":True},["codex","dsh"])]:
                reply=plugin_runtime.admin_set_llm({"enabled":True,**extra})
                self.assertTrue(reply["ok"])
                self.assertEqual(json.loads(file.read_text())["llm"]["allowed_sources"],expected)
            for bad in [{"allow_dsh":1},{"allow_dsh":True,"allowed_sources":[]}]:
                self.assertFalse(plugin_runtime.admin_set_llm({"enabled":True,**bad})["ok"])

    def test_skip_revoked_mail_only(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as tmp:
            cfg=Config(home=Path(tmp))
            cfg.email={"sync_enabled":False,"scoped_folders":[]}
            with mock.patch.object(plugin_runtime,"load_local",return_value=(cfg,False)), \
                 mock.patch.object(plugin_runtime,"sync_lock",return_value=nullcontext()), \
                 mock.patch.object(plugin_runtime,"_sync_and_record",return_value={"status":"ok","sources":{"dsh":{"files":1}}}) as sync:
                result=plugin_runtime.sync_now(include_outlook=True)
                sync.assert_called_once_with(cfg, trigger="manual")
                self.assertFalse(cfg.email["sync_enabled"])
                self.assertEqual(result["sources"]["dsh"]["files"],1)
                self.assertEqual(result["outlook"]["reason"],"outlook_access_not_granted")


if __name__ == "__main__":
    unittest.main()
