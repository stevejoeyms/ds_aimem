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
