"""SC-09 降级路径：recall 持锁超时（15s）后必须降级为 FTS+图谱，不拉第二个 llama-server、不卡死。

进程内同包验证：worker 线程先占住 _get_embed_lock() 20s，主线程调 recall，
测量等待时长、返回结构、期间 llama-server 进程数（必须 0），随后释放锁做一次对照 recall。
"""
import ctypes, json, os, sys, tempfile, threading, time
from ctypes import wintypes
from pathlib import Path

PKG = Path(os.environ.get("PROBE_PKG") or (Path(__file__).resolve().parents[1] / ".aimem-e2e" / "stage-0.1.20" / "package"))
sys.path[:0] = [str(PKG), str(PKG / "src"), str(PKG / "vendor"),
                str(PKG / "vendor" / "win32"), str(PKG / "vendor" / "win32" / "lib"),
                str(PKG / "vendor" / "Pythonwin")]
os.environ.setdefault("AIMEM_PASSIVE_SYNC_INTERVAL_HOURS", "0")

import plugin_runtime
from aimem.config import Config
from aimem.db import connect, init_db

TH32CS_SNAPPROCESS = 0x2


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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="sc09lock-"))
    cfg = Config(home=tmp)
    cfg.db_path = tmp / "a.db"
    cfg.sources = {}
    cfg.preferences = {"enabled": True}
    conn = connect(cfg.db_path)
    init_db(conn)
    conn.close()
    api = plugin_runtime.LocalApi(cfg)
    out = {}
    try:
        rem = api.remember("Project Nova uses DuckDB", kind="decision", scope="nova")
        out["remember"] = {k: rem.get(k) for k in ("status", "embedded", "retry_after_ms")}
        lock = plugin_runtime._get_embed_lock()
        end = time.time() + 15
        while time.time() < end:
            if lock.acquire(False):
                lock.release()
                break
            time.sleep(0.05)
        sampler = {"max": 0}
        stop = threading.Event()

        def poll():
            while not stop.is_set():
                n = llama_count()
                if n > sampler["max"]:
                    sampler["max"] = n
                time.sleep(0.005)

        threading.Thread(target=poll, daemon=True).start()
        held = {"ok": False}

        def holder():
            held["ok"] = lock.acquire(timeout=2)
            time.sleep(20)
            lock.release()

        th = threading.Thread(target=holder)
        th.start()
        time.sleep(0.4)
        out["lock_held_by_worker"] = held["ok"]
        t = time.time()
        res = api.recall("Nova database", limit=3)
        out["blocked_recall_s"] = round(time.time() - t, 3)
        out["blocked_recall_abstained"] = res.get("abstained")
        out["blocked_recall_memory"] = [m.get("value") for m in (res.get("memory") or [])]
        out["llama_max_during_block"] = sampler["max"]
        th.join(timeout=25)
        time.sleep(0.2)
        stop.set()
        time.sleep(0.05)
        t2 = time.time()
        res2 = api.recall("Nova database", limit=3)
        out["control_recall_s"] = round(time.time() - t2, 3)
        out["control_memory"] = [m.get("value") for m in (res2.get("memory") or [])]
        out["llama_after_control"] = llama_count()
    finally:
        try:
            api.conn.close()
        except Exception:
            pass
    print("SC09_LOCK " + json.dumps(out, ensure_ascii=False), flush=True)


main()
