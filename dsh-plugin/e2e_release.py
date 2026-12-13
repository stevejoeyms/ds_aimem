"""Exercise the exact Windows archive over MCP stdio with disposable data."""
import asyncio
import json
import msvcrt
import os
from contextlib import contextmanager
from pathlib import Path
import site
import sqlite3
import subprocess
import sys
import tarfile
import tempfile


@contextmanager
def hold_db_lock(db):
    # This runs in the client process, independently of the actual MCP child.
    with db.with_name(db.name + ".sync.lock").open("a+b") as handle:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def fixture(path, ident, text, kind="user"):
    write_dsh_frame(path, {"type": "user/message", "time": 1795555555555,
                          "data": {"id": ident, "source": {"kind": kind},
                                   "content": [{"type": "text", "text": text}]}})


def write_dsh_frame(path, event):
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    if path.suffix == ".zstd":
        from zstandard import ZstdCompressor
        line = ZstdCompressor().compress(line)
    with path.open("ab") as f:
        f.write(line)


def kiro_message(path, ident, text, kind="user"):
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": ident, "timestamp": "2026-11-26T03:00:00Z",
                            "payload": {"type": kind, "content": text}}) + "\n")


async def run(package, scratch, *, check_lock=False, check_index_recovery=False):
    site.addsitedir(str(package / "vendor"))
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    aimem = scratch / "aimem"
    aimem.mkdir()
    home = scratch / "dsh"
    sessions = home / "sessions"
    session = sessions / "demo" / "session-e2e"
    session.mkdir(parents=True)
    v4 = "--check-dsh-v4" in sys.argv[2:]
    path = session / ("session.v4.jsonl.zstd" if v4 else "session.jsonl")
    write_dsh_frame(path, {"type": "session", "cwd": "C:/demo/project", "version": 4 if v4 else 1})
    if v4:
        # Desktop can leave a legacy file next to the current concatenated-frame log.
        fixture(session / "session.jsonl.zstd", "legacy", "legacydshshadow701")
    fixture(path, "u1", "以后默认用中文回答。releaseevidence593")
    fixture(path, "swim", "我喜欢每周去游泳馆练习自由泳。")
    fixture(path, "u2", "Decision [CAC/UAT] propose: April 12")
    fixture(path, "relation", "aimem uses SQLite.")
    fixture(path, "s1", "scheduleecho441", "schedule")
    kiro = scratch / "kiro"
    source = kiro / "workspace-fixture" / "session-kiro-fixture"
    source.mkdir(parents=True)
    (source / "session.json").write_text(json.dumps({"id": "kiro-fixture",
        "workspacePaths": ["C:/demo/fieldwork"]}), encoding="utf-8")
    kiro_path = source / "messages.jsonl"
    kiro_message(kiro_path, "k1", "我喜欢出门用相机拍摄鸟类。kiroarchive657")
    kiro_message(kiro_path, "k2", "<session_context>kirocontext681</session_context>")
    config_path = aimem / "config.json"
    sources = {"dsh": str(sessions), "kiro": str(kiro)}
    config = {"sources": sources, "backup": {"daily": False},
              "email": {"sync_enabled": True, "sync_folder": "Inbox"},
              "decisions": {"projects": {"CAC": {"dsh_cwd": ["C:/demo/project"]}}}}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    params = StdioServerParameters(command=sys.executable,
             args=["-I", "-S", "-B", str(package / "plugin_runtime.py")],
             env={**os.environ, "AIMEM_HOME": str(aimem), "DSH_HOME": str(home)})

    if "--check-local-outlook" in sys.argv[2:]:
        original = config_path.read_bytes()
        for arguments, code in ((["outlook", "select", "--help"], 0),
                                (["outlook", "select", "--folder", "Fixture/*", "--recent-only"], 2),
                                (["unexpected-command"], 1)):
            command = subprocess.run([sys.executable, *params.args, *arguments], env=params.env,
                input=b"", capture_output=True, timeout=15)
            assert command.returncode == code, (arguments, command.returncode, command.stderr)
            if code == 0:
                assert b"--history-from" in command.stdout and b"--recent-only" in command.stdout
            assert config_path.read_bytes() == original
            assert not (aimem / "memory.db").exists()
        print("local Outlook entry passed: help, invalid selection, unknown command; no database or config writes")

    if "--check-local-outlook-diagnosis" in sys.argv[2:]:
        fixture_folder = "Fixture Account/Projects"
        cfg = {**config, "email": {"plugin_outlook_enabled": True, "plugin_outlook_folders": [fixture_folder],
                                   "plugin_outlook_identities": {}}}
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        before = config_path.read_bytes()
        files_before = set(aimem.iterdir())
        command = subprocess.run([sys.executable, *params.args, "outlook", "check", "--resolve"],
                                 env=params.env, input=b"", capture_output=True, timeout=15)
        assert command.returncode == 2, command.stderr
        assert json.loads(command.stdout) == {"status": "needs_attention", "mode": "recent_only",
                                              "folders": [{"path": fixture_folder, "status": "invalid_binding"}]}
        assert config_path.read_bytes() == before and set(aimem.iterdir()) == files_before
        config_path.write_text(json.dumps(config), encoding="utf-8")
        print("local Outlook diagnosis passed: invalid grant, no COM needed, no database or config writes")

    if "--check-outlook-progress" in sys.argv[2:]:
        from contextlib import closing
        from hashlib import sha256

        fixture_home = scratch / "progress-fixture"
        fixture_home.mkdir()
        cfg_path = fixture_home / "config.json"
        ledger = fixture_home / "custom-ledger.db"
        folder = "Fixture/Projects"
        floor = "2026-01-01T00:00:00+00:00"
        covered = "2026-01-02T00:00:00+00:00"
        identity = ["fixture-store", "fixture-folder"]
        config_fixture = {"db_path": str(ledger), "email": {"plugin_outlook_enabled": True,
                          "plugin_outlook_folders": [folder], "plugin_outlook_history_from": floor,
                          "plugin_outlook_identities": {folder: identity}}}
        cfg_path.write_text(json.dumps(config_fixture), encoding="utf-8")

        def check_progress():
            before = {p.name: p.read_bytes() for p in fixture_home.iterdir()}
            result = subprocess.run([sys.executable, *params.args, "outlook", "check", "--progress"],
                env={**params.env, "AIMEM_HOME": str(fixture_home)}, input=b"", capture_output=True, timeout=15)
            assert result.returncode == 0, result.stderr
            assert {p.name: p.read_bytes() for p in fixture_home.iterdir()} == before
            out = json.loads(result.stdout)
            assert out["status"] == "ok" and out["mode"] == "backfill"
            row, = out["folders"]
            assert row["path"] == folder and row["status"] == "bound"
            assert all(part not in result.stdout.decode("utf-8") for part in identity)
            return row["progress"]

        assert check_progress() == {"status": "not_started"}
        with closing(sqlite3.connect(ledger)) as db, db:
            key = sha256("\0".join((folder, *identity, floor)).encode()).hexdigest()
            db.execute("CREATE TABLE outlook_progress(scope_key TEXT PRIMARY KEY, covered_to TEXT NOT NULL)")
            db.execute("INSERT INTO outlook_progress VALUES(?,?)", (key, covered))
            db.execute("CREATE TABLE outlook_recheck(scope_key TEXT PRIMARY KEY, next_at TEXT, stop_at TEXT)")
            db.execute("INSERT INTO outlook_recheck VALUES(?,?,?)", (key, floor, covered))
        assert check_progress() == {"status": "checkpoint_saved", "covered_to_utc": covered, "recheck_pending": True}
        config_fixture["email"]["plugin_outlook_history_from"] = covered
        cfg_path.write_text(json.dumps(config_fixture), encoding="utf-8")
        assert check_progress() == {"status": "not_started"}
        print("Outlook progress passed: exact grant, custom ledger, no config or database writes")

    async def call(client, name, **params):
        result = await client.call_tool(name, params)
        assert not result.isError, result.content
        return result.structuredContent or json.loads(result.content[0].text)

    async with stdio_client(params) as (receive, send), ClientSession(receive, send) as client:
        await client.initialize()
        assert {t.name for t in (await client.list_tools()).tools} == {
            "status", "configure_sources", "sync_now", "recall", "memory_options", "setup_memory",
            "remember", "memory_graph", "configure_llm", "list_models", "email_evidence_recall",
            "email_search", "email_read", "email_ingest"}
        mail = await call(client, "email_search", query="releaseevidence593")
        assert mail["status"] == "disabled", mail
        assert (await call(client, "email_ingest", entry_ids=["fixture-entry"]))["status"] == "disabled"
        denied = await call(client, "configure_sources", sources=["dsh"], outlook_sync=True,
                            outlook_folder="Account/Inbox/CAC")
        assert denied["status"] == "not_configured", denied
        no_grant = await call(client, "sync_now", include_outlook=True)
        assert no_grant == {"status": "not_configured", "outcome": "not_started",
                            "outlook": {"status": "disabled", "reason": "outlook_access_not_granted"}}
        db_path = aimem / "memory.db"
        if check_lock:
            with hold_db_lock(db_path):
                assert await call(client, "sync_now") == {"status": "busy", "outcome": "not_started"}
                assert not db_path.exists(), "busy sync created a database"
        if "--check-outlook-grant" in sys.argv[2:]:
            grant = "Fixture Account/Projects"
            config["email"].update(plugin_outlook_folder=grant, plugin_outlook_enabled=False,
                                   plugin_outlook_authorized=True)
            config_path.write_text(json.dumps(config), encoding="utf-8")
            assert (await call(client, "status"))["plugin"]["outlook_sync"] is False
            rejected = await call(client, "configure_sources", sources=list(sources),
                                  outlook_sync=True, outlook_folder="Fixture Account/Other")
            assert rejected["status"] == "not_configured"
            accepted = await call(client, "configure_sources", sources=list(sources),
                                  outlook_sync=True, outlook_folder=grant)
            assert accepted["status"] == "configured" and accepted["outlook_access"] is True
            assert accepted["outlook_sync"] is False
            # Out-of-scope search proves the new point-access grant is visible
            # immediately in the same MCP session without needing Outlook COM.
            outside = await call(client, "email_search", query="fixture", folder="Fixture Account/Other")
            assert outside["status"] == "outside_grant"
            granted_status = (await call(client, "status"))["plugin"]
            assert granted_status["outlook_sync"] is False
            assert granted_status["outlook_sync_mode"] == "explicit_per_run"
            assert granted_status["outlook_access"] is True
            assert granted_status["outlook_folders"] == 1
            saved = json.loads(config_path.read_text(encoding="utf-8"))["email"]
            assert saved["sync_folder"] == "Inbox" and saved["sync_enabled"] is True
            selections = [grant, "Fixture Other/Finance"]
            config["email"].update(plugin_outlook_folders=selections, plugin_outlook_enabled=False)
            config_path.write_text(json.dumps(config), encoding="utf-8")
            assert (await call(client, "configure_sources", sources=list(sources), outlook_sync=True,
                               outlook_folder=grant))["status"] == "not_configured"
            assert (await call(client, "configure_sources", sources=list(sources), outlook_access=True))["outlook_access"] is True
            assert (await call(client, "configure_sources", sources=list(sources)))["outlook_access"] is True
            conflict = await call(client, "configure_sources", sources=list(sources),
                                  outlook_access=False, outlook_sync=True)
            assert conflict["status"] == "invalid_arguments"
            saved = json.loads(config_path.read_text(encoding="utf-8"))["email"]
            assert saved["plugin_outlook_folders"] == selections and saved["sync_folder"] == "Inbox"
            await call(client, "configure_sources", sources=list(sources), outlook_sync=False)
            revoked = (await call(client, "status"))["plugin"]
            assert revoked["outlook_sync"] is False and revoked["outlook_access"] is False
        synced = await call(client, "sync_now")
        assert synced["status"] == "ok" and synced["sources"]["dsh"]["parsed"] == 1, synced
        assert synced["outlook"]["status"] == "disabled" and synced["embedding"]["dim"] == 512, synced
        assert synced["sources"]["dsh"]["decisions"]["affected_issues"] == 1, synced
        assert synced["sources"]["kiro"]["parsed"] == 1
        assert synced["dreaming"]["edges_projected"] == 1 and synced["graph"]["relation_edges"] == 1
        assert not any(marker in json.dumps(synced) for marker in ("releaseevidence593", "kiroarchive657"))
        if check_lock:
            before = (await call(client, "status"))["maintenance"]
            with hold_db_lock(db_path):
                assert await call(client, "sync_now") == {"status": "busy", "outcome": "not_started"}
                assert (await call(client, "status"))["maintenance"] == before
        replay = await call(client, "sync_now")
        assert replay["outcome"] == "no_change" and replay["sources"]["dsh"]["parsed"] == 0, replay
        assert replay["sources"]["kiro"]["skipped"] == 1
        assert replay["dreaming"]["processed"] == 0
        if v4 and "--check-dsh-torn-tail" in sys.argv[2:]:
            from contextlib import closing
            from zstandard import ZstdCompressor

            marker = "v4tailmarker671"
            tail = json.dumps({"type": "user/message", "time": 1795555555555,
                               "data": {"id": "torn", "source": {"kind": "user"},
                                        "content": [{"type": "text", "text": marker}]}})
            frame = ZstdCompressor(write_checksum=True).compress((tail + "\n").encode("utf-8"))
            def tail_count():
                with closing(sqlite3.connect(db_path)) as db:
                    return db.execute("SELECT count(*) FROM evidence WHERE instr(excerpt, ?) > 0",
                                      (marker,)).fetchone()[0]

            previous_success = (await call(client, "status"))["maintenance"]["last_success_at"]
            with path.open("ab") as f:
                f.write(frame[:-1])
            torn = await call(client, "sync_now")
            observed = (torn["status"], torn["sources"]["dsh"]["errors"], tail_count())
            torn_receipt = (await call(client, "status"))["maintenance"]
            with path.open("ab") as f:
                f.write(frame[-1:])
            recovered = await call(client, "sync_now")
            final_replay = await call(client, "sync_now")
            assert (recovered["status"], final_replay["outcome"], tail_count()) == ("ok", "no_change", 1)
            assert observed == ("partial", 1, 0), "truncated zstd tail was not rejected: %r" % (observed,)
            assert torn_receipt == {"latest": torn, "last_success_at": previous_success}
            print("Desktop DSH v4 torn tail passed: partial, last success retained, completion imported once")
        if "--check-dreaming-recovery" in sys.argv[2:]:
            from contextlib import closing
            previous_success = (await call(client, "status"))["maintenance"]["last_success_at"]
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("CREATE TRIGGER fixture_fail_projection BEFORE INSERT ON relation_projection "
                           "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
            fixture(path, "new-relation", "aimem uses FTS5.")
            failed = await call(client, "sync_now")
            assert failed["status"] == "partial" and failed["intake_status"] == "ok", failed
            assert failed["dreaming"]["status"] == "failed" and failed["sources"]["dsh"]["parsed"] == 1
            assert (await call(client, "status"))["maintenance"]["last_success_at"] == previous_success
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("DROP TRIGGER fixture_fail_projection")
            healed = await call(client, "sync_now")
            assert healed["status"] == "ok" and healed["outcome"] == "processed", healed
            assert healed["sources"]["dsh"]["parsed"] == 0 and healed["dreaming"]["edges_projected"] == 1
            assert healed["graph"]["relation_edges"] == 2
            print("Dreaming recovery passed: committed evidence, partial receipt, then one missing relation projected")
        kiro_message(kiro_path, "k3", "Kiro sync increment kiroappend683")
        kiro_change = await call(client, "sync_now")
        assert kiro_change["outcome"] == "processed"
        assert kiro_change["sources"]["dsh"]["skipped"] == 1
        assert kiro_change["sources"]["kiro"]["parsed"] == 1
        fixture(path, "u3", "Decision [CAC/UAT] report: April 19")
        changed = await call(client, "sync_now")
        assert changed["sources"]["dsh"]["decisions"]["inserted"] == 1, changed
        assert changed["sources"]["kiro"]["skipped"] == 1
        if check_index_recovery:
            model = package / "embed" / "bge-small-zh-v1.5-q8_0.gguf"
            parked = model.with_suffix(".offline-test")
            previous_success = (await call(client, "status"))["maintenance"]["last_success_at"]
            fixture(path, "index-recovery", "我喜欢周五练习古典吉他。")
            model.rename(parked)
            try:
                degraded = await call(client, "sync_now")
                assert degraded["status"] == "partial" and degraded["outcome"] == "incomplete", degraded
                assert degraded["intake_status"] == "ok" and degraded["sources"]["dsh"]["parsed"] == 1
                assert degraded["vector_index_ready"] is False
                maintenance = (await call(client, "status"))["maintenance"]
                assert maintenance == {"latest": degraded, "last_success_at": previous_success}
            finally:
                parked.rename(model)
            changed = await call(client, "sync_now")
            assert changed["status"] == "ok" and changed["outcome"] == "processed", changed
            assert changed["sources"]["dsh"]["parsed"] == 0 and changed["embedding"]["new"] == 1, changed
            assert (await call(client, "status"))["maintenance"]["latest"] == changed
            print("index recovery passed: committed import, partial receipt, then one missing vector rebuilt")
        if "--check-outlook-diagnostics" in sys.argv[2:]:
            private_path = "Fixture Private/Unavailable"
            saved_email = config["email"].copy()
            config["email"].update(plugin_outlook_enabled=True, plugin_outlook_folders=[private_path],
                                   plugin_outlook_identities={})
            config_path.write_text(json.dumps(config), encoding="utf-8")
            before = config_path.read_bytes()
            default_sync = await call(client, "sync_now")
            assert default_sync["status"] == "ok" and default_sync["outlook"] == {"status": "disabled"}
            prev = (await call(client, "status"))["maintenance"]["last_success_at"]
            diagnostic = await call(client, "sync_now", include_outlook=True)
            assert diagnostic["status"] == "partial" and diagnostic["outcome"] == "incomplete"
            assert diagnostic["outlook"]["folders_binding_invalid"] == 1
            assert diagnostic["outlook"]["folders_identity_changed"] == 0
            assert private_path not in json.dumps(diagnostic)
            assert (await call(client, "status"))["maintenance"] == {"latest": diagnostic, "last_success_at": prev}
            next_run = await call(client, "sync_now", include_outlook=False)
            assert next_run["status"] == "ok" and next_run["outlook"] == {"status": "disabled"}
            assert config_path.read_bytes() == before
            config["email"] = saved_email
            config_path.write_text(json.dumps(config), encoding="utf-8")
            print("Outlook sync policy passed: defaults off, explicit run scoped and not persisted, no path in receipt")
        if "--check-outlook-revoke" in sys.argv[2:]:
            from contextlib import closing
            grant = "Fixture Account/Projects"
            config["email"].update(plugin_outlook_folders=[grant], plugin_outlook_folder=grant,
                                   plugin_outlook_identities={grant: ["fixture-store", "fixture-folder"]},
                                   plugin_outlook_enabled=True, plugin_outlook_history_from="2026-01-01T00:00:00Z")
            config_path.write_text(json.dumps(config), encoding="utf-8")
            granted = (await call(client, "status"))["plugin"]
            assert granted["outlook_sync"] is False and granted["outlook_access"] is True
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("INSERT INTO evidence(evidence_id,kind,source_type,source_id,excerpt) VALUES(?,?,?,?,?)",
                           ("fixture-mail", "email_paragraph", "email_outlook", "fixture", "synthetic retained evidence"))
            command = [sys.executable, *params.args, "outlook", "revoke"]
            with hold_db_lock(db_path):
                before = config_path.read_bytes()
                busy = subprocess.run(command, env=params.env, capture_output=True, timeout=15)
                assert busy.returncode == 75 and config_path.read_bytes() == before
            revoke = subprocess.run(command, env=params.env, capture_output=True, timeout=15)
            assert revoke.returncode == 0, revoke.stderr
            assert json.loads(revoke.stdout) == {"status": "revoked", "outlook_sync": False}
            saved = json.loads(config_path.read_text(encoding="utf-8"))["email"]
            assert saved["sync_folder"] == "Inbox" and saved["sync_enabled"] is True
            assert not any(k in saved for k in ("plugin_outlook_folders", "plugin_outlook_folder",
                                              "plugin_outlook_history_from", "plugin_outlook_identities"))
            assert (await call(client, "email_read", entry_id="fixture-mail"))["status"] == "disabled"
            assert (await call(client, "sync_now", include_outlook=True)) == no_grant
            for folder in ("", grant):
                assert (await call(client, "configure_sources", sources=list(sources), outlook_sync=True,
                                   outlook_folder=folder))["status"] == "not_configured"
            assert (await call(client, "status"))["plugin"]["outlook_sync"] is False
            changed = await call(client, "sync_now")
            assert changed["outlook"]["status"] == "disabled" and changed["status"] == "ok"
            with closing(sqlite3.connect(db_path)) as db:
                assert db.execute("SELECT excerpt FROM evidence WHERE evidence_id='fixture-mail'").fetchone() == ("synthetic retained evidence",)
            config["email"] = saved
            print("Outlook revoke passed: busy leaves grant intact, local revoke, MCP re-enable denied, evidence retained")
        if "--check-missing-sources-recovery" in sys.argv[2:]:
            from contextlib import closing

            extra = {"qoder": str(scratch / "qoder-not-installed"),
                     "qoder_cn": str(scratch / "qoder-cn-not-installed")}
            config["sources"] = {**sources, **extra}
            config_path.write_text(json.dumps(config), encoding="utf-8")
            previous = (await call(client, "status"))["maintenance"]["last_success_at"]
            missing = await call(client, "sync_now")
            assert missing["status"] == "partial" and missing["outcome"] == "incomplete"
            assert all(missing["sources"][k]["status"] == "missing" for k in extra)
            assert (await call(client, "status"))["maintenance"]["last_success_at"] == previous
            def counts():
                with closing(sqlite3.connect(db_path)) as db:
                    return [db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                            for table in ("evidence", "graph_edge", "memory_embedding")]

            before = counts()
            assert (await call(client, "configure_sources", sources=list(sources),
                               outlook_sync=False))["status"] == "configured"
            assert json.loads(config_path.read_text(encoding="utf-8"))["sources"] == sources
            assert (await call(client, "status"))["maintenance"]["latest"] == missing
            changed = await call(client, "sync_now")
            assert changed["status"] == "ok" and changed["outcome"] == "no_change"
            assert changed["outlook"]["status"] == "disabled"
            assert (await call(client, "status"))["maintenance"] == {
                "latest": changed, "last_success_at": changed["finished_at"]}
            assert counts() == before
            print("Missing source recovery passed: exact removal, no deletions, next receipt ok/no_change")
        config["sources"] = {**sources, "dsh": str(home / "missing")}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        partial = await call(client, "sync_now")
        assert partial["status"] == "partial", partial
        receipt = (await call(client, "status"))["maintenance"]
        assert receipt["latest"]["status"] == "partial" and receipt["last_success_at"] == changed["finished_at"], receipt

    config["sources"] = sources
    config["serve"] = {"model_conversation_recall": True}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    async with stdio_client(params) as (receive, send), ClientSession(receive, send) as client:
        await client.initialize()
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"status", "configure_sources", "sync_now", "recall", "memory_options", "setup_memory",
            "remember", "memory_graph", "configure_llm", "list_models", "email_evidence_recall",
                         "email_search", "email_read", "email_ingest"}, names
        status = (await call(client, "status"))["plugin"]
        assert status["recall_tool"] == "model_decided"
        assert status["outlook_recall"] is True
        assert status["email_tools"] == "on_demand"
        assert status["preferences"]["enabled"] is True
        recalled = await call(client, "recall", query="releaseevidence593")
        assert recalled["evidence"], recalled
        assert any("releaseevidence593" in json.dumps(row) for row in recalled["evidence"]), recalled
        for name, args in (("memory_get", {"memory_id": "fixture"}),
                           ("memory_graph", {}),
                           ("decision_lookup", {"project": "CAC", "issue": "UAT"}),
                           ("email_evidence_recall", {"query": "releaseevidence593"}),
                           ("evidence_search", {"query": "releaseevidence593"})):
            response = await client.call_tool(name, args)
            assert response.isError, name
        assert json.loads(config_path.read_text(encoding="utf-8"))["serve"]["model_conversation_recall"] is True

    db = sqlite3.connect(aimem / "memory.db")
    try:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM decision_event").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM plugin_sync_receipt").fetchone()[0] == 1
        for excluded in ("scheduleecho441", "legacydshshadow701"):
            assert db.execute("SELECT count(*) FROM evidence WHERE instr(excerpt, ?) > 0",
                              (excluded,)).fetchone()[0] == 0
        if v4:
            for expected in ("releaseevidence593", "aimem uses SQLite."):
                assert db.execute("SELECT count(*) FROM evidence WHERE source_type='dsh' AND instr(excerpt, ?) > 0",
                                  (expected,)).fetchone()[0] == 1
            print("Desktop DSH v4 passed: concatenated frames, append/replay, schedule and legacy shadow excluded")
    finally:
        db.close()
    print("archive stdio E2E passed: model-decided recall with citations, Outlook excluded, append/replay, sync receipts, 512d BGE, integrity")


if __name__ == "__main__":
    if sys.argv[1] == "--extracted-worker":
        package, scratch = map(Path, sys.argv[2:4])
        flags = sys.argv[4:]
        # Keep the existing checks' argument convention inside run().
        sys.argv[1:] = [str(package), *flags]
        asyncio.run(run(package, scratch, check_lock="--check-lock" in flags,
                        check_index_recovery="--check-index-recovery" in flags))
    else:
        # Windows cannot remove loaded extension DLLs until the worker exits.
        with tempfile.TemporaryDirectory(prefix="aimem-release-") as tmp:
            scratch = Path(tmp)
            with tarfile.open(sys.argv[1], "r:gz") as tar:
                tar.extractall(scratch, filter="data")
            result = subprocess.run([sys.executable, "-I", "-S", "-B", __file__,
                                     "--extracted-worker", str(scratch / "package"), str(scratch), *sys.argv[2:]])
        raise SystemExit(result.returncode)
