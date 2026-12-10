"""End-to-end check: packaged runtime -> harness model bridge -> memory ledger.

The bridge here is a loopback server standing in for the plugin host, speaking the
same protocol the real host serves (/status + /chat, bearer token). What it proves:

1. the packaged runtime authenticates to the bridge with the injected token and
   never needs a provider, endpoint, or key of its own;
2. both extraction prompts reach the bridge, which answers as the current model;
3. recorded evidence carries the harness model tag (provider/model);
4. a second sync neither re-parses the file nor calls the model again.

Run: <harness python> -I e2e_llm_bridge.py <package dir>
"""
import asyncio
import json
import os
import site
import sqlite3
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MARKER = "bridgepath913"
TOKEN = "t" * 64
PROVIDER = "deepseek-account"
MODEL = "deepseek-flash"
PIN_PROVIDER = "zai-coding-cn"
PIN_MODEL = "glm-5.3"


def _reply(system: str, body: str) -> str:
    quote = next((line.strip() for line in body.splitlines() if MARKER in line),
                 body.strip()[:80])
    if "实体与关系抽取器" in system:
        payload = {"entities": [
            {"name": MARKER, "kind": "项目", "quote": quote},
            {"name": "中文", "kind": "文档", "quote": quote},
        ], "relations": [
            {"src": MARKER, "rel": "引用", "dst": "中文", "quote": quote},
        ]}
    else:
        payload = [{"predicate": "偏好", "value": "默认用中文回答",
                    "confidence": 0.9, "quote": quote}]
    return json.dumps(payload, ensure_ascii=False)


class Bridge(BaseHTTPRequestHandler):
    calls = []

    def _send(self, payload):
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _authorized(self) -> bool:
        return self.headers.get("Authorization") == "Bearer " + TOKEN

    def do_GET(self):
        if self.path.split("?")[0] == "/models":
            if not self._authorized():
                return self._send({"ok": False, "error": "unauthorized"})
            return self._send({"ok": True, "available": True, "providers": [
                {"id": PROVIDER, "name": "DeepSeek Account", "models": [
                    {"id": MODEL, "name": "DeepSeek Flash"}]},
                {"id": PIN_PROVIDER, "name": "ZAI Coding", "models": [
                    {"id": PIN_MODEL, "name": "GLM"}]},
            ], "selection": {"provider": PROVIDER, "model": MODEL}})
        if self.path != "/status":
            return self._send({"ok": False, "error": "not_found"})
        if not self._authorized():
            return self._send({"ok": False, "error": "unauthorized"})
        self._send({"ok": True, "available": True,
                    "model": {"provider": PROVIDER, "model": MODEL}})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(size).decode("utf-8"))
        if self.path != "/chat" or not self._authorized():
            return self._send({"ok": False, "error": "unauthorized"})
        messages = request.get("messages") or []
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        body = next((m["content"] for m in reversed(messages)
                     if m.get("role") == "user"), "")
        pinned = request.get("model") if isinstance(request.get("model"), dict) else None
        Bridge.calls.append({"system": "kg" if "实体与关系抽取器" in system else "facts",
                             "max_tokens": request.get("max_tokens"), "model": pinned})
        self._send({"ok": True, "content": _reply(system, body),
                    "model": pinned or {"provider": PROVIDER, "model": MODEL}})

    def log_message(self, *_args):
        pass


async def main(package: Path) -> None:
    for part in ("", "win32", "win32/lib", "Pythonwin"):
        site.addsitedir(str(package / "vendor" / part))
    if (package / "vendor" / "pywin32_system32").is_dir():
        os.add_dll_directory(str(package / "vendor" / "pywin32_system32"))
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_port

    with tempfile.TemporaryDirectory() as raw:
        scratch = Path(raw)
        home = scratch / "aimem"
        home.mkdir()
        sessions = scratch / "dsh" / "sessions"
        session = sessions / "demo" / "session-bridge"
        session.mkdir(parents=True)
        (session / "session.jsonl").write_text("\n".join(json.dumps(event, ensure_ascii=False)
            for event in (
                {"type": "session", "cwd": "C:/demo/bridge"},
                {"type": "user/message", "time": 1795555555555,
                 "data": {"id": "m1", "source": {"kind": "user"},
                          "content": [{"type": "text", "text":
                                       "本次演练材料使用中文。报价表拆成三张表，"
                                       "客户A中心负责对接，陈明负责确认边界值。" + MARKER}]}},
            )) + "\n", encoding="utf-8")
        # No provider, endpoint, model, or key anywhere: only digest preferences.
        (home / "config.json").write_text(json.dumps({
            "sources": {"dsh": str(sessions)},
            "email": {"sync_enabled": False},
            "backup": {"daily": False},
            "llm": {"enabled": True, "allowed_sources": ["dsh"], "timeout_s": 30},
            "embedding": {"enabled": False},
        }), encoding="utf-8")
        # No background sync may consume the fixture before the explicit call.
        env = {**os.environ, "AIMEM_HOME": str(home), "DSH_HOME": str(scratch / "dsh"),
               "AIMEM_LLM_BRIDGE_URL": base, "AIMEM_LLM_BRIDGE_TOKEN": TOKEN,
               "AIMEM_LLM_PROVIDER": PROVIDER, "AIMEM_LLM_MODEL": MODEL,
               "AIMEM_PASSIVE_SYNC_INTERVAL_HOURS": "0", "AIMEM_IDLE_SYNC_SECONDS": "0"}
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-S", "-B", str(package / "plugin_runtime.py")], env=env)

        async with stdio_client(params) as (receive, send), \
                ClientSession(receive, send) as client:
            await client.initialize()

            async def call(name, **args):
                result = await client.call_tool(name, args)
                assert not result.isError, result.content
                return result.structuredContent or json.loads(result.content[0].text)

            async def sync():
                result = await call("sync_now")
                if result.get("status") == "busy":
                    await asyncio.sleep((result.get("retry_after_ms") or 3000) / 1000)
                    result = await call("sync_now")
                return result

            first = await sync()
            assert first["status"] == "ok", first
            assert first["llm"]["status"] == "ok", (first["llm"], Bridge.calls)
            assert first["llm"]["kg_entities"] == 2, (first["llm"], Bridge.calls)
            assert first["llm"]["kg_relations"] == 1, first["llm"]
            assert {entry["system"] for entry in Bridge.calls} == {"facts", "kg"}, Bridge.calls
            calls_after_first = len(Bridge.calls)
            assert calls_after_first >= 2, Bridge.calls

            replay = await sync()
            assert replay["outcome"] == "no_change", replay
            assert len(Bridge.calls) == calls_after_first, "模型被重复调用"

            catalog = await call("list_models")
            assert catalog["available"] is True, catalog
            assert {entry["id"] for entry in catalog["providers"]} == {PROVIDER, PIN_PROVIDER}, catalog

            status = await call("status")
            prefs = status["plugin"]["llm"]
            assert prefs["model"]["label"] == PROVIDER + " / " + MODEL, prefs
            assert prefs["model"]["source"] == "dsh", prefs
            assert prefs["bridge"]["available"] is True, prefs

            pinned = await call("configure_llm", enabled=True,
                                model=PIN_PROVIDER + "/" + PIN_MODEL)
            assert pinned["llm"]["model"]["source"] == "configured", pinned
            assert pinned["llm"]["model"]["label"] == PIN_PROVIDER + " / " + PIN_MODEL, pinned

            second_session = sessions / "demo" / "session-pinned"
            second_session.mkdir(parents=True, exist_ok=True)
            (second_session / "session.jsonl").write_text("\n".join(json.dumps(event, ensure_ascii=False)
                for event in (
                    {"type": "session", "cwd": "C:/demo/pinned"},
                    {"type": "user/message", "time": 1795555566666,
                     "data": {"id": "m2", "source": {"kind": "user"},
                              "content": [{"type": "text",
                                           "text": "Pinned run 演练：交付节奏以双周为单位，"
                                                   "评审安排在每双周周三，客户不接受临时插单。"}]}},
                )) + "\n", encoding="utf-8")
            pinned_run = await sync()
            assert pinned_run["status"] == "ok", pinned_run
            assert any(entry["model"] == {"provider": PIN_PROVIDER, "model": PIN_MODEL}
                       for entry in Bridge.calls), Bridge.calls

        conn = sqlite3.connect(str(home / "memory.db"))
        try:
            tags = {row[0] for row in conn.execute(
                "SELECT DISTINCT source_type FROM evidence WHERE source_type LIKE 'llm:%'")}
        finally:
            conn.close()
        assert tags == {"llm:%s/%s" % (PROVIDER, MODEL),
                        "llm:%s/%s" % (PIN_PROVIDER, PIN_MODEL)}, tags
        raw = json.loads((home / "config.json").read_text(encoding="utf-8"))
        assert set(raw["llm"]) <= {"enabled", "allowed_sources", "timeout_s",
                                   "provider", "model"}, raw["llm"]
        assert raw["llm"]["provider"] == PIN_PROVIDER and raw["llm"]["model"] == PIN_MODEL, raw["llm"]

    server.shutdown()
    print(json.dumps({"bridge_calls": len(Bridge.calls),
                      "prompts": sorted({entry["system"] for entry in Bridge.calls}),
                      "model_tags": sorted(tags),
                      "pinned_calls": sum(1 for entry in Bridge.calls if entry["model"]),
                      "kg_entities": 2, "kg_relations": 1,
                      "replay_calls": 0, "config_llm_keys": sorted(raw["llm"])},
                     ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
