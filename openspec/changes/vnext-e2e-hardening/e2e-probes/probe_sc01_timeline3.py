
"""SC-01 时间线取证 v2：两条独立轮询（只查 DB / 只查进程），避免互相拖慢。"""
import asyncio, json, os, shutil, sqlite3, subprocess, sys, threading, time
from pathlib import Path

ROOT = Path(os.environ.get("PROBE_ROOT") or Path(__file__).resolve().parents[1])
PKG = Path(os.environ.get("PROBE_PKG") or (ROOT / ".aimem-e2e" / "stage-0.1.20" / "package"))
BASE = ROOT / ".aimem-e2e" / "sc01timeline3"


def llama_count():
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                         timeout=30).stdout
    return sum(1 for line in out.splitlines()
               if line.lower().startswith('"llama-server.exe"'))


def rows(db):
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0]
        finally:
            c.close()
    except Exception as e:
        return "err:" + type(e).__name__


def payload(res):
    for b in getattr(res, "content", []) or []:
        t = getattr(b, "text", None)
        if t:
            try:
                return json.loads(t)
            except Exception:
                return {"raw": t}
    return {}


def main():
    vendor = PKG / "vendor"
    sys.path[:0] = [str(vendor), str(vendor / "win32"), str(vendor / "win32/lib"), str(vendor / "Pythonwin")]
    if (vendor / "pywin32_system32").is_dir():
        os.add_dll_directory(str(vendor / "pywin32_system32"))
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    shutil.rmtree(BASE, ignore_errors=True)
    home, dsh = BASE / "aimem", BASE / "dsh"
    sess = dsh / "sessions" / "p" / "s"
    sess.mkdir(parents=True, exist_ok=True)
    (sess / "session.v4.jsonl").write_text(
        json.dumps({"type": "session", "id": "s", "cwd": str(sess.parent)}) + "\n", encoding="utf-8")
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({
        "sources": {"dsh": str(dsh / "sessions")}, "backup": {"daily": False},
        "email": {"sync_enabled": False}, "llm": {"enabled": False}}), encoding="utf-8")
    env = {**os.environ, "AIMEM_HOME": str(home), "DSH_HOME": str(dsh),
           "AIMEM_PASSIVE_SYNC_INTERVAL_HOURS": "0"}
    db = home / "memory.db"
    params = StdioServerParameters(command=sys.executable,
                                   args=["-I", "-S", "-B", str(PKG / "plugin_runtime.py")], env=env)
    db_events, proc_events = [], []
    stop = threading.Event()

    async def run():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await asyncio.sleep(2.0)
                t0 = time.time()

                def poll_db():
                    last = None
                    while not stop.is_set():
                        n = rows(db)
                        if n != last:
                            db_events.append((round(time.time() - t0, 3), n))
                            last = n
                        time.sleep(0.02)

                def poll_proc():
                    last = None
                    while not stop.is_set():
                        n = llama_count()
                        if n != last:
                            proc_events.append((round(time.time() - t0, 3), n))
                            last = n
                        time.sleep(0.1)

                for fn in (poll_db, poll_proc):
                    threading.Thread(target=fn, daemon=True).start()
                res = payload(await s.call_tool("remember", {
                    "content": "Orion 项目采用 PostgreSQL 16", "kind": "decision", "scope": "orion"}))
                t_ret = round(time.time() - t0, 3)
                await asyncio.sleep(4.0)
                stop.set()
                await asyncio.sleep(0.3)
                print("SC01_TIMELINE " + json.dumps({
                    "remember_return_s": t_ret,
                    "remember_result": {k: res.get(k) for k in ("status", "embedded", "memory_id")},
                    "db_events": db_events, "proc_events": proc_events,
                }, ensure_ascii=False), flush=True)

    asyncio.run(run())


main()
