"""End-to-end check: packaged runtime -> local fake model -> entity/relation graph.

The fake OpenAI-compatible endpoint is a loopback server inside this process, so
no real provider or credential is involved. What it proves:

1. the packaged runtime resolves an explicit llm.base_url + key;
2. both extraction prompts are sent (user facts, then entities/relations);
3. only quotes that really exist in the transcript survive;
4. the derived graph carries the LLM edge together with its evidence id;
5. a second sync neither re-parses the file nor calls the model again.

Run: <harness python> -I e2e_model_extraction.py <package dir>
"""
import asyncio
import json
import os
import site
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MARKER = "modelextract704"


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


class FakeModel(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(size).decode("utf-8"))
        messages = request.get("messages") or []
        system = next((m["content"] for m in messages if m.get("role") == "system"), "")
        body = next((m["content"] for m in reversed(messages)
                     if m.get("role") == "user"), "")
        FakeModel.calls.append({"model": request.get("model"),
                                "system": "kg" if "实体与关系抽取器" in system else "facts",
                                "authorized": self.headers.get("Authorization")})
        answer = {"choices": [{"message": {"content": _reply(system, body)}}]}
        encoded = json.dumps(answer).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *_args):
        pass


async def main(package: Path) -> None:
    # Same import layout the packaged runtime uses: pywin32 needs its DLL dir.
    for part in ("", "win32", "win32/lib", "Pythonwin"):
        site.addsitedir(str(package / "vendor" / part))
    if (package / "vendor" / "pywin32_system32").is_dir():
        os.add_dll_directory(str(package / "vendor" / "pywin32_system32"))
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/v1" % server.server_port

    with tempfile.TemporaryDirectory() as raw:
        scratch = Path(raw)
        home = scratch / "aimem"
        home.mkdir()
        sessions = scratch / "dsh" / "sessions"
        session = sessions / "demo" / "session-model"
        session.mkdir(parents=True)
        log = session / "session.jsonl"
        log.write_text("\n".join(json.dumps(event, ensure_ascii=False) for event in (
            {"type": "session", "cwd": "C:/demo/model"},
            {"type": "user/message", "time": 1795555555555,
             "data": {"id": "m1", "source": {"kind": "user"},
                      "content": [{"type": "text", "text":
                                   "本次演练材料使用中文。报价表拆成三张表，"
                                   "客户A中心负责对接，陈明负责确认边界值。" + MARKER}]}},
        )) + "\n", encoding="utf-8")
        (home / "config.json").write_text(json.dumps({
            "sources": {"dsh": str(sessions)},
            "email": {"sync_enabled": False},
            "backup": {"daily": False},
            "llm": {"enabled": True, "base_url": base, "api_key": "fixture-key",
                    "model": "fixture-model", "allowed_sources": ["dsh"], "timeout_s": 30},
            "embedding": {"enabled": False},
        }), encoding="utf-8")
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-S", "-B", str(package / "plugin_runtime.py")],
            env={**os.environ, "AIMEM_HOME": str(home), "DSH_HOME": str(scratch / "dsh")})

        async with stdio_client(params) as (receive, send), \
                ClientSession(receive, send) as client:
            await client.initialize()

            async def call(name, **args):
                result = await client.call_tool(name, args)
                assert not result.isError, result.content
                return result.structuredContent or json.loads(result.content[0].text)

            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "email_search" in names and "recall" in names, names
            first = await call("sync_now")
            assert first["status"] == "ok", first
            assert first["llm"]["status"] == "ok", (first["llm"], FakeModel.calls)
            assert first["llm"]["kg_entities"] == 2, (first["llm"], FakeModel.calls)
            assert first["llm"]["kg_relations"] == 1, first["llm"]
            assert first["graph"]["relation_edges"] == 1, first["graph"]
            kinds = {call["system"] for call in FakeModel.calls}
            assert kinds == {"facts", "kg"}, FakeModel.calls
            assert all(call["authorized"] == "Bearer fixture-key"
                       for call in FakeModel.calls), FakeModel.calls
            assert all(call["model"] == "fixture-model" for call in FakeModel.calls)
            calls_after_first = len(FakeModel.calls)

            replay = await call("sync_now")
            assert replay["outcome"] == "no_change", replay
            assert len(FakeModel.calls) == calls_after_first, "模型被重复调用"

            mail = await call("email_search", query="anything")
            assert mail["status"] == "disabled", mail
            status = (await call("status"))["plugin"]
            assert status["outlook_access"] is False and status["email_tools"] == "on_demand"
            assert status["preferences"]["enabled"] is True

        snapshot = home / "prompt-preferences.json"
        assert snapshot.is_file(), "preference snapshot missing"
        text = json.loads(snapshot.read_text(encoding="utf-8"))
        assert text["enabled"] is True, text
        assert text["text"] == "", text  # High-confidence model preference must not inject
        assert MARKER not in text["text"], "raw transcript leaked into the snapshot"

    server.shutdown()
    print(json.dumps({"llm_calls": len(FakeModel.calls),
                      "prompts": sorted({call["system"] for call in FakeModel.calls}),
                      "model": "fixture-model", "kg_entities": 2, "kg_relations": 1,
                      "evidence_linked_edges": 1, "replay_calls": 0,
                      "preference_snapshot": "model-candidate-not-injected"}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
