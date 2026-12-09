"""Short-lived private loopback embedding runtime; no background scheduling."""
from contextlib import contextmanager
import os
import socket
import subprocess
import threading
import time
from urllib.request import build_opener, ProxyHandler

from aimem.embed import LOCAL_BGE_MODEL, _NoRedirect

_CHILDREN_LOCK = threading.Lock()
_ACTIVE_CHILDREN: set = set()
_SHUTTING_DOWN = False
_JOB_HANDLE = None


def _is_windows() -> bool:
    return os.name == "nt"


def _get_kernel32():
    """Return kernel32 WinDLL with Win64-safe Job Object argtypes/restype, or None."""
    if not _is_windows():
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def _ensure_kill_on_close_job():
    """Lazily create a Windows Job Object with KILL_ON_JOB_CLOSE (caller holds _CHILDREN_LOCK)."""
    global _JOB_HANDLE
    if _JOB_HANDLE is not None:
        return _JOB_HANDLE
    k32 = _get_kernel32()
    if k32 is None:
        return None
    import ctypes

    class _BASIC_LIMIT_INFO(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64)]

    class _EXTENDED_LIMIT_INFO(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT_INFO),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _EXTENDED_LIMIT_INFO()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        k32.CloseHandle(job)
        return None
    _JOB_HANDLE = job
    return _JOB_HANDLE


def _assign_child_to_job(child) -> bool:
    """Best-effort attach a spawned child process to the KILL_ON_JOB_CLOSE Job Object."""
    handle = getattr(child, "_handle", None)
    if not handle or not _is_windows():
        return False
    try:
        job = _ensure_kill_on_close_job()
        k32 = _get_kernel32()
        if not job or k32 is None:
            return False
        return bool(k32.AssignProcessToJobObject(job, handle))
    except Exception:
        return False


def terminate_active_children(timeout: float = 5.0) -> int:
    """Mark runtime shutting down and terminate any still-running llama-server children."""
    global _SHUTTING_DOWN
    with _CHILDREN_LOCK:
        _SHUTTING_DOWN = True
        children = list(_ACTIVE_CHILDREN)
    terminated = 0
    for child in children:
        try:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=timeout)
                terminated += 1
        except Exception:
            try:
                child.kill()
            except Exception:
                pass
    return terminated


@contextmanager
def local_embedding(root, cfg):
    model = root / "embed" / LOCAL_BGE_MODEL
    exe = root / "embed" / "bin" / "llama-server.exe"
    child = None
    prev_base_url = cfg.embedding.get("base_url")
    prev_enabled = cfg.embedding.get("enabled")
    try:
        if not prev_base_url and model.is_file() and exe.is_file():
            with socket.socket() as candidate:
                candidate.bind(("127.0.0.1", 0))
                port = candidate.getsockname()[1]
            with _CHILDREN_LOCK:
                if _SHUTTING_DOWN:
                    child = None
                else:
                    child = subprocess.Popen([
                        str(exe), "-m", str(model), "--alias", LOCAL_BGE_MODEL,
                        "--embeddings", "--pooling", "cls", "--host", "127.0.0.1",
                        "--port", str(port), "--threads", str(max(1, min(4, os.cpu_count() or 1))),
                        "--ctx-size", "512", "--parallel", "1",
                    ], cwd=exe.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
                    _ACTIVE_CHILDREN.add(child)
                    _assign_child_to_job(child)
            if child is not None:
                root_url = f"http://127.0.0.1:{port}"
                opener = build_opener(ProxyHandler({}), _NoRedirect())
                until = time.monotonic() + 15
                while child.poll() is None and time.monotonic() < until:
                    try:
                        with opener.open(root_url + "/health", timeout=0.4) as health:
                            if health.status == 200 and child.poll() is None:
                                cfg.embedding["base_url"] = root_url + "/v1"
                                break
                    except OSError:
                        pass
                    time.sleep(0.12)
    except OSError:
        pass
    if "base_url" not in cfg.embedding:
        cfg.embedding["enabled"] = False
    try:
        yield
    finally:
        if child is not None:
            if prev_base_url is None:
                cfg.embedding.pop("base_url", None)
            else:
                cfg.embedding["base_url"] = prev_base_url
            if prev_enabled is None:
                cfg.embedding.pop("enabled", None)
            else:
                cfg.embedding["enabled"] = prev_enabled
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)
            with _CHILDREN_LOCK:
                _ACTIVE_CHILDREN.discard(child)
