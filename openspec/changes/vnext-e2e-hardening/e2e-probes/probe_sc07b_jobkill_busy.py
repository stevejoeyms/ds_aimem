"""SC-07b：Windows 硬杀（taskkill /F，不带 /T）后 Job Object 回收子进程的时延与残留。

复用 probe_sc07_hardkill 的场景与目录约定，但把"杀后是否存活"升级为 4ms 轮询测到
子进程消失时刻，并区分 parent_exit_s / child_gone_s；每轮记录子进程 PID、
杀前 embedding 行数（=0 表示子进程仍在忙）、杀前 WorkingSet 与监听端口。
"""
import ctypes, json, os, shutil, sqlite3, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(os.environ.get("PROBE_ROOT") or Path(__file__).resolve().parents[1])
PKG = Path(os.environ.get("PROBE_PKG") or (ROOT / ".aimem-e2e" / "stage-0.1.20" / "package"))
BASE = ROOT / ".aimem-e2e" / "sc07b-busy"
N = int(os.environ.get("PROBE_N") or "5")
WAIT = float(os.environ.get("PROBE_WAIT") or "5")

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


def children(ppid):
    return [pid for name, pid, parent in snapshot()
            if parent == ppid and name.startswith("llama-server.exe")]


def alive(pid):
    return any(p == pid for _, p, _ in snapshot())


def llama_total():
    return sum(1 for name, _, _ in snapshot() if name.startswith("llama-server.exe"))


def proc_info(pid):
    mem, ports = None, []
    out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, timeout=30).stdout
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 5 and parts[1].isdigit() and int(parts[1]) == pid:
            try:
                mem = round(int(parts[4].replace(",", "").replace(" K", "").strip()) / 1024.0, 1)
            except ValueError:
                mem = None
    try:
        net = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                             timeout=30).stdout
        for line in net.splitlines():
            cols = line.split()
            if len(cols) >= 5 and cols[-1] == str(pid) and "LISTENING" in line:
                ports.append(cols[1])
    except Exception:
        pass
    return mem, ports


def emb_rows(db):
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0]
        finally:
            c.close()
    except Exception as e:
        return "err:" + type(e).__name__


def setup(i):
    base = BASE / ("run%d" % i)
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
    return home / "memory.db"


def attempt(i):
    db = setup(i)
    env = {**os.environ, "AIMEM_HOME": str(db.parent), "DSH_HOME": str(db.parent.parent / "dsh"),
           "AIMEM_PASSIVE_SYNC_INTERVAL_HOURS": "0"}
    proc = subprocess.Popen([sys.executable, "-I", "-S", "-B", str(PKG / "plugin_runtime.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def send(obj):
        proc.stdin.write((json.dumps(obj) + "\n").encode())
        proc.stdin.flush()

    send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                     "clientInfo": {"name": "probe", "version": "0"}}})
    time.sleep(1.2)
    send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    time.sleep(0.5)
    t0 = time.time()
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "remember", "arguments": {
              "content": "Orion 项目采用 PostgreSQL 16", "kind": "decision", "scope": "orion"}}})
    kid, t_kid = None, None
    while time.time() - t0 < 12:
        found = children(proc.pid)
        if found:
            kid, t_kid = found[0], round(time.time() - t0, 3)
            break
        time.sleep(0.004)
    if kid is None:
        proc.kill()
        return {"run": i, "error": "child never spawned"}
    # 先让子进程稳定存活一小段（加载中），命中"子进程健在"窗口再硬杀
    time.sleep(float(os.environ.get("PROBE_HOLD") or "1.0"))
    child_alive_at_kill = alive(kid)
    mem, ports = proc_info(kid)
    rows_at = emb_rows(db)
    subprocess.run(["taskkill", "/PID", str(proc.pid), "/F"], capture_output=True, timeout=30)
    t_kill = time.time()
    parent_exit = child_gone = None
    limit = time.time() + WAIT
    while time.time() < limit:
        if parent_exit is None and proc.poll() is not None:
            parent_exit = round(time.time() - t_kill, 3)
        if child_gone is None and not alive(kid):
            child_gone = round(time.time() - t_kill, 3)
        if parent_exit is not None and child_gone is not None:
            break
        time.sleep(0.004)
    rec = {"run": i, "child_pid": kid, "child_first_seen_s": t_kid,
           "embedding_rows_at_kill": rows_at, "child_busy_at_kill": rows_at == 0,
           "listening_at_kill": ports or [],
           "child_alive_at_kill": child_alive_at_kill,
           "child_wset_mb": mem, "child_listening_ports": ports,
           "parent_exit_s": parent_exit, "child_gone_s": child_gone,
           "child_survived_%ss" % int(WAIT): child_gone is None,
           "llama_leftover_after_run": llama_total()}
    for pid in children(proc.pid):
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    return rec


def main():
    rows = [attempt(i + 1) for i in range(N)]
    print("SC07B_BUSY " + json.dumps({
        "pkg": str(PKG), "n": N,
        "orphaned": sum(1 for r in rows if r.get("child_gone_s") is None),
        "runs": rows,
        "llama_leftover_final": llama_total()}, ensure_ascii=False), flush=True)


main()
