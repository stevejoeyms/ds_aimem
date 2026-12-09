"""SC-09 交叉验证：启动瞬间的被动同步（持有 embed lock）与 remember/recall 同时发生时是否死锁或长时间阻塞。

构造 150 个 dsh 会话文件让首次同步在 index 阶段停留数秒；服务一启动就 remember，随后立刻 recall，
记录两次调用耗时、llama 并发峰值、同步收据是否最终落地、以及服务是否仍可响应 status。
"""
import asyncio, ctypes, json, os, shutil, subprocess, sys, threading, time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(os.environ.get("PROBE_ROOT") or Path(__file__).resolve().parents[1])
PKG = Path(os.environ.get("PROBE_PKG") or (ROOT / ".aimem-e2e" / "stage-0.1.20" / "package"))
BASE = ROOT / ".aimem-e2e" / "sc09overlap"
TH32CS_SNAPPROCESS = 0x2
N_FILES = int(os.environ.get("PROBE_FILES") or "150")


class PE32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]

K32 = ctypes.windll.kernel32


def llama_count():
    h = K32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h == -1:
        return -1
    e = PE32()
    e.dwSize = ctypes.sizeof(e)
    n = 0
    try:
        ok = K32.Process32First(h, ctypes.byref(e))
        while ok:
            if e.szExeFile.decode("mbcs", "ignore").lower().startswith("llama-server.exe"):
                n += 1
            ok = K32.Process32Next(h, ctypes.byref(e))
    finally:
        K32.CloseHandle(h)
    return n


def payload(res):
    for b in getattr(res, "content", []) or []:
        t = getattr(b, "text", None)
        if t:
            try:
                return json.loads(t)
            except Exception:
                return {"raw": t[:200]}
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
    for i in range(N_FILES):
        (sess / ("session-%03d.v4.jsonl" % i)).write_text(json.dumps({
            "type": "session", "id": "s%03d" % i, "cwd": str(sess.parent),
            "messages": [{"role": "user", "content": "Topic %d: decide to use storage engine variant %d." % (i, i)},
                         {"role": "assistant", "content": "Recorded decision %d for project Hydra." % i}]}),
            encoding="utf-8")
    (sess / "session.v4.jsonl").write_text(
        json.dumps({"type": "session", "id": "s", "cwd": str(sess.parent)}) + "\n", encoding="utf-8")
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({
        "sources": {"dsh": str(dsh / "sessions")}, "backup": {"daily": False},
        "email": {"sync_enabled": False}, "llm": {"enabled": False}}), encoding="utf-8")
    env = {**os.environ, "AIMEM_HOME": str(home), "DSH_HOME": str(dsh)}
    env.pop("AIMEM_PASSIVE_SYNC_INTERVAL_HOURS", None)

    params = StdioServerParameters(command=sys.executable,
                                   args=["-I", "-S", "-B", str(PKG / "plugin_runtime.py")], env=env)
    out = {"n_files": N_FILES}
    peak = {"n": 0}
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            n = llama_count()
            if n > peak["n"]:
                peak["n"] = n
            time.sleep(0.005)

    threading.Thread(target=poll, daemon=True).start()

    async def run():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                t0 = time.time()
                try:
                    rem = payload(await s.call_tool("remember", {
                        "content": "Project Nova uses DuckDB", "kind": "decision", "scope": "nova"}))
                    out["remember_rtt_s"] = round(time.time() - t0, 3)
                    out["remember"] = {k: rem.get(k) for k in ("status", "embedded", "retry_after_ms")}
                except Exception as exc:
                    out["remember_error"] = type(exc).__name__
                t1 = time.time()
                try:
                    rec = payload(await s.call_tool("recall", {"query": "Nova database", "limit": 3}))
                    out["recall_rtt_s"] = round(time.time() - t1, 3)
                    out["recall_memory"] = [m.get("value") for m in (rec.get("memory") or [])]
                except Exception as exc:
                    out["recall_error"] = type(exc).__name__
                deadline = time.time() + 120
                last = None
                while time.time() < deadline:
                    st = payload(await s.call_tool("status", {}))
                    latest = ((st.get("maintenance") or {}).get("latest") or {})
                    last = {k: latest.get(k) for k in ("status", "outcome", "phase", "finished_at")}
                    if latest.get("status") in ("ok", "partial", "failed"):
                        break
                    await asyncio.sleep(1.0)
                out["sync_latest"] = last
                out["elapsed_to_receipt_s"] = round(time.time() - t0, 3)
                out["llama_peak"] = peak["n"]
                await asyncio.sleep(0.5)
                out["llama_left"] = llama_count()
                st = payload(await s.call_tool("status", {}))
                out["responsive_after"] = bool(st.get("counts") is not None)

    asyncio.run(run())
    stop.set()
    print("SC09_OVERLAP " + json.dumps(out, ensure_ascii=False), flush=True)


main()
