"""Short-lived private loopback embedding runtime; no background scheduling."""
from contextlib import contextmanager
import os
import socket
import subprocess
import time
from urllib.request import build_opener, ProxyHandler

from aimem.embed import LOCAL_BGE_MODEL, _NoRedirect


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
            child = subprocess.Popen([
                str(exe), "-m", str(model), "--alias", LOCAL_BGE_MODEL,
                "--embeddings", "--pooling", "cls", "--host", "127.0.0.1",
                "--port", str(port), "--threads", str(max(1, min(4, os.cpu_count() or 1))),
                "--ctx-size", "512", "--parallel", "1",
            ], cwd=exe.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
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
