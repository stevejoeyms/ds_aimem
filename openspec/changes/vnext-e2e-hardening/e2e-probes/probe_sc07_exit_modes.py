
"""SC-07 退出方式对比：graceful(stdin 关闭) vs hard(taskkill /F, 不带 /T)。

用 Toolhelp 快照按 ppid 精确定位 remember 后台线程拉起的 llama-server 子进程，
在"子进程刚起来、向量行尚未落库"的窗口内触发退出，比较两种退出方式下子进程是否残留。
"""
import ctypes, json, os, shutil, sqlite3, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(os.environ.get("PROBE_ROOT") or Path(__file__).resolve().parents[1])
PKG = Path(os.environ.get("PROBE_PKG") or (ROOT / ".aimem-e2e" / "stage-0.1.19" / "package"))
MODES = tuple(m for m in (os.environ.get("PROBE_MODES") or "graceful,hard").split(",") if m)
TAG = os.environ.get("PROBE_TAG") or ""
BASE = ROOT / ".aimem-e2e" / "sc07exit"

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


def alive(pid):
    return any(p == pid for _, p, _ in snapshot())


def children(ppid):
    return [pid for name, pid, parent in snapshot()
            if parent == ppid and name.startswith("llama-server.exe")]


def emb_rows(db):
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
        try:
            return c.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0]
        finally:
            c.close()
    except Exception as e:
        return "err:" + type(e).__name__


def setup(tag):
    base = BASE / tag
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
    return env, home / "memory.db"


def attempt(mode, tag):
    env, db = setup(tag)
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
        return {"mode": mode, "error": "子进程未出现"}

    rows_at = emb_rows(db)
    t_act = time.time()
    if mode == "graceful":
        try:
            proc.stdin.close()
        except Exception:
            pass
    else:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/F"], capture_output=True, timeout=30)
    gone_at, parent_exit = None, None
    while time.time() - t_act < 8:
        if gone_at is None and not alive(kid):
            gone_at = round(time.time() - t_act, 3)
        if parent_exit is None and proc.poll() is not None:
            parent_exit = round(time.time() - t_act, 3)
        if gone_at is not None and parent_exit is not None:
            break
        time.sleep(0.05)
    survivors = [pid for pid in children(proc.pid) + ([kid] if alive(kid) else [])]
    report = {"mode": mode, "child_first_seen_s": t_kid, "embedding_rows_at_exit": rows_at,
              "child_busy_at_exit": rows_at == 0,
              "parent_exit_s": parent_exit, "child_gone_s": gone_at,
              "child_survived_8s": gone_at is None,
              "survivors": sorted(set(survivors))}
    for pid in sorted(set(survivors)):
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    if proc.poll() is None:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/F"], capture_output=True)
    return report


def main():
    out = {"graceful": [], "hard": []}
    for mode in MODES:
        for i in range(2):
            out[mode].append(attempt(mode, TAG + "%s%d" % (mode, i)))
    print("SC07_EXIT " + json.dumps(out, ensure_ascii=False), flush=True)


main()
