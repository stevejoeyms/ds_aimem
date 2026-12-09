"""SC-09：remember 回执 + recall 串行化 + 崩溃后 dsh_chat 向量补齐（真机 Windows x64）。

A/B 同一 MCP 会话：remember -> 立刻 recall，5ms 采样 llama-server 并发数（必须 <=1）；
C 崩溃恢复：A 会话在子进程活着时被 taskkill /F（Job Object 杀子），
再用同一 AIMEM_HOME 起 B 会话，只调 recall，验证未向量化的 dsh_chat 行在 recall 内被补齐并返回。
"""
import asyncio, ctypes, json, os, shutil, sqlite3, subprocess, sys, threading, time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(os.environ.get("PROBE_ROOT") or Path(__file__).resolve().parents[1])
PKG = Path(os.environ.get("PROBE_PKG") or (ROOT / ".aimem-e2e" / "stage-0.1.20" / "package"))
BASE = ROOT / ".aimem-e2e" / "sc09"
TH32CS_SNAPPROCESS = 0x2


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]

K32 = ctypes.windll.kernel32


def snapshot():
    h = K32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if h == -1:
        return []
    e = PROCESSENTRY32()
    e.dwSize = ctypes.sizeof(e)
    out = []
    try:
        ok = K32.Process32First(h, ctypes.byref(e))
        while ok:
            out.append((e.szExeFile.decode("mbcs", "ignore").lower(),
                        int(e.th32ProcessID), int(e.th32ParentProcessID)))
            ok = K32.Process32Next(h, ctypes.byref(e))
    finally:
        K32.CloseHandle(h)
    return out


def llama_pids():
    return [pid for name, pid, _ in snapshot() if name.startswith("llama-server.exe")]


class Sampler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.stop_ev = threading.Event()
        self.samples = []
        self.max_count = 0
        self.spawns = []
        self.t0 = time.time()
        self.events = []

    def run(self):
        while not self.stop_ev.is_set():
            n = len(llama_pids())
            if not self.samples or n != self.samples[-1]:
                self.events.append([round(time.time() - self.t0, 3), n])
            self.samples.append(n)
            if n > self.max_count:
                self.max_count = n
            if n and (not self.spawns or n > self.samples[-2] if len(self.samples) > 1 else True):
                self.spawns.append(round(time.time(), 3))
            time.sleep(0.005)

    def reset(self):
        self.samples = []
        self.max_count = 0
        self.spawns = []


def db_rows(db, mid=None):
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=3)
        try:
            total = c.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0]
            one = 0
            if mid:
                one = c.execute("SELECT COUNT(*) FROM memory_embedding WHERE memory_id=?",
                                (mid,)).fetchone()[0]
            return total, one
        finally:
            c.close()
    except Exception as e:
        return "err:" + type(e).__name__, None


def setup(name):
    base = BASE / name
    shutil.rmtree(base, ignore_errors=True)
    home, dsh = base / "aimem", base / "dsh"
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
    return env, db_of(home)


def db_of(home):
    return home / "memory.db"


def payload(res):
    for b in getattr(res, "content", []) or []:
        t = getattr(b, "text", None)
        if t:
            try:
                return json.loads(t)
            except Exception:
                return {"raw": t[:300]}
    return {}


def mem_ids(recall_res):
    return [m.get("memory_id") for m in (recall_res.get("memory") or [])]


def wait_child(ppid, secs=12.0):
    end = time.time() + secs
    while time.time() < end:
        kids = [pid for name, pid, parent in snapshot()
                if parent == ppid and name.startswith("llama-server.exe")]
        if kids:
            return kids[0]
        time.sleep(0.004)
    return None


def server_pid():
    pids = [pid for name, pid, parent in snapshot()
            if parent == os.getpid() and name.startswith("python")]
    return pids[-1] if pids else None


def params(env):
    from mcp import StdioServerParameters
    return StdioServerParameters(command=sys.executable,
                                 args=["-I", "-S", "-B", str(PKG / "plugin_runtime.py")], env=env)


def client_imports():
    vendor = PKG / "vendor"
    sys.path[:0] = [str(vendor), str(vendor / "win32"), str(vendor / "win32/lib"), str(vendor / "Pythonwin")]
    if (vendor / "pywin32_system32").is_dir():
        os.add_dll_directory(str(vendor / "pywin32_system32"))
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client
    return ClientSession, stdio_client


async def phase_ab():
    ClientSession, stdio_client = client_imports()
    env, db = setup("ab")
    sampler = Sampler()
    out = {"phase": "A/B"}
    async with stdio_client(params(env)) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            await asyncio.sleep(1.5)
            sampler.start()
            t0 = time.time()
            rem = payload(await s.call_tool("remember", {
                "content": "Project Nova uses DuckDB", "kind": "decision", "scope": "nova"}))
            out["remember_rtt_s"] = round(time.time() - t0, 3)
            out["remember"] = {k: rem.get(k) for k in ("status", "embedded", "retry_after_ms", "memory_id")}
            mid = rem.get("memory_id")
            out["embedding_rows_at_recall_start"] = db_rows(db, mid)[1]
            t1 = time.time()
            rec = payload(await s.call_tool("recall", {"query": "Nova database", "limit": 3}))
            out["recall_rtt_s"] = round(time.time() - t1, 3)
            out["recall_memory_ids"] = mem_ids(rec)
            out["recall_abstained"] = rec.get("abstained")
            out["nova_in_recall"] = bool(mid and mid in mem_ids(rec))
            await asyncio.sleep(1.0)
            sampler.stop_ev.set()
            await asyncio.sleep(0.1)
            total, one = db_rows(db, mid)
            out["embedding_rows_after"] = {"total": total, "for_memory": one}
            out["sampler"] = {"max_concurrent_llama": sampler.max_count,
                              "samples": len(sampler.samples), "spawn_marks": len(sampler.spawns),
                              "events": sampler.events[:12]}
    out["llama_left_after_ab"] = len(llama_pids())
    return out


async def phase_c():
    ClientSession, stdio_client = client_imports()
    env, db = setup("crash")
    out = {"phase": "C"}
    # --- A: remember then hard-kill while child is alive
    pidA = None
    try:
        async with stdio_client(params(env)) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await asyncio.sleep(1.2)
                pidA = server_pid()
                rem = payload(await s.call_tool("remember", {
                    "content": "Project Nova uses DuckDB", "kind": "decision", "scope": "nova"}))
                out["remember_A"] = {k: rem.get(k) for k in ("status", "embedded", "retry_after_ms", "memory_id")}
                mid = rem.get("memory_id")
                kid = wait_child(pidA)
                out["child_A_pid"] = kid
                out["rows_at_kill"] = db_rows(db, mid)
                t = time.time()
                subprocess.run(["taskkill", "/PID", str(pidA), "/F"], capture_output=True, timeout=30)
                gone = None
                while time.time() - t < 5:
                    if kid is not None and kid not in llama_pids():
                        gone = round(time.time() - t, 3)
                        break
                    time.sleep(0.004)
                out["kill_to_child_gone_s"] = gone
    except Exception as exc:
        out["phaseA_error"] = type(exc).__name__
    time.sleep(0.5)
    out["rows_after_crash"] = db_rows(db, mid)
    out["llama_after_crash"] = len(llama_pids())
    # --- B: restart on same home, recall only
    sampler = Sampler()
    try:
        async with stdio_client(params(env)) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                await asyncio.sleep(1.5)
                sampler.start()
                before = db_rows(db, mid)
                t = time.time()
                rec = payload(await s.call_tool("recall", {"query": "Nova database", "limit": 3}))
                out["recall_rtt_s"] = round(time.time() - t, 3)
                out["rows_before_recall"] = before
                out["rows_after_recall"] = db_rows(db, mid)
                out["recall_memory_ids"] = mem_ids(rec)
                out["nova_in_recall"] = bool(mid in mem_ids(rec))
                out["recall_abstained"] = rec.get("abstained")
                await asyncio.sleep(0.8)
                sampler.stop_ev.set()
                await asyncio.sleep(0.1)
                out["sampler"] = {"max_concurrent_llama": sampler.max_count, "samples": len(sampler.samples)}
    except Exception as exc:
        out["phaseB_error"] = type(exc).__name__
    out["llama_left_after_c"] = len(llama_pids())
    return out


async def main():
    results = [await phase_ab(), await phase_c()]
    print("SC09 " + json.dumps({"pkg": str(PKG), "results": results}, ensure_ascii=False), flush=True)
    for pid in llama_pids():
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)


asyncio.run(main())
