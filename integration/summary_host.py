"""在隔离 DSH 核查后台总结经真实模型桥发给模拟上游的四份请求。"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import re

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from aimem.tests.test_private_summary import PrivateSummary, RAW, FACT, scheduler
import threading
from contextlib import contextmanager


@contextmanager
def serving(server):
    with server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if getattr(self.server, "native", False):
            assert self.headers.get("x-api-key") == "dedicated"
        self.server.received.append(data)
        print("received", len(self.server.received), flush=True)
        n = len(self.server.received)
        done = n > 1
        tool = "synthetic_summary"
        output = "OK"
        if n in (2, 3, 4, 5):
            fields = data["messages"][-1]["content"]
            quote = fields if isinstance(fields, str) else fields[0]["text"]
            if "entities" in str(data.get("system")):
                answer = {
                    "entities": [
                        {"name": v, "kind": "系统", "quote": quote}
                        for v in ("报价系统", "汇率服务")
                    ],
                    "relations": [
                        {
                            "src": "报价系统",
                            "dst": "汇率服务",
                            "rel": "依赖",
                            "quote": quote,
                        }
                    ],
                }
            else:
                answer = [
                    {
                        "predicate": "决策",
                        "value": FACT,
                        "confidence": 0.95,
                        "quote": quote,
                    }
                ]
            output = json.dumps(answer, ensure_ascii=False)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(event, **fields):
            payload = json.dumps(dict(type=event, **fields))
            self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode())

        emit(
            "message_start",
            message={
                "id": "msg_" + str(len(self.server.received)),
                "type": "message",
                "role": "assistant",
                "model": "deepseek-flash",
                "content": [],
                "usage": {"input_tokens": 12, "output_tokens": 0},
            },
        )
        emit(
            "content_block_start",
            index=0,
            content_block={"type": "text", "text": ""}
            if done
            else {"type": "tool_use", "name": tool, "id": "toolu_001", "input": {}},
        )
        emit(
            "content_block_delta",
            index=0,
            delta={"type": "text_delta", "text": output}
            if done
            else {
                "type": "input_json_delta",
                "partial_json": json.dumps({}),
            },
        )
        emit("content_block_stop", index=0)
        emit(
            "message_delta",
            delta={
                "stop_reason": "end_turn" if done else "tool_use",
                "stop_sequence": None,
            },
            usage={"output_tokens": 10},
        )
        emit("message_stop")


def main():
    dsh = os.environ.get(
        "DSH_BIN",
        "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh",
    )
    with (
        tempfile.TemporaryDirectory() as tmp,
        serving(ThreadingHTTPServer(("127.0.0.1", 0), Receiver)) as up,
    ):
        up.received = []
        root = "http://127.0.0.1:" + str(up.server_port)
        path = pathlib.Path(tmp) / "patch.yml"
        path.write_text(
            json.dumps(
                [
                    {"id": "session-title-llm", "disabled": True},
                    {"id": "session-telemetry-otel", "disabled": True},
                    {"id": "llm-deepseek", "config": {"baseURL": root}},
                    {
                        "insert": [
                            dict(
                                id="summary-bridge-test",
                                name=str(
                                    pathlib.Path(__file__)
                                    .resolve()
                                    .with_name("summary-host.mjs")
                                ),
                                config=dict(pythonBin=sys.executable),
                            )
                        ]
                    },
                ]
            )
        )
        env = {
            **{
                k: os.environ[k]
                for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
                if k in os.environ
            },
            "TEMP": tmp,
            "TMP": tmp,
            "PYTHONUTF8": "1",
            "HOME": tmp,
            "USERPROFILE": tmp,
            "DSH_HOME": str(path.parent / ".dsh"),
            "PATH": os.environ["PATH"],
            "DEEPSEEK_API_KEY": "synthetic",
            "DEEPSEEK_BASE_URL": root,
            "DSH_TELEMETRY_OTLP_URL": root + "/disabled",
            "PYTHONPATH": str(pathlib.Path.cwd()),
        }
        p = subprocess.run(
            [dsh, "headless", "--patch", str(path), "-"],
            env=env,
            cwd=tmp,
            input="synthetic",
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=35,
            check=True,
        )
        assert len(up.received) == 6, len(up.received)
        assert "SYNC_PASS" in str(up.received[-1]["messages"])
        for data in up.received:
            assert all(raw not in str(data) for raw in RAW)
        for data in up.received[1:5]:
            body = str(data)
            assert FACT in body
            for kind in (
                "phone",
                "id",
                "email",
                "card",
                "landline",
                "passport",
                "permit",
                "plate",
            ):
                assert f"[{kind}_" in body, kind
            refs = re.findall(r"\[phone_[a-f0-9]+\]", body)
            assert len(refs) == 3 and refs[0] == refs[2] != refs[1]
        print("PASS 2 routes, 4 model requests, 8 categories, 2 customers")


def sync():
    for pin in (False, True):
        env = dict(os.environ)
        case = PrivateSummary("test_follow")
        try:
            case.setUp()
            os.environ.update(env)
            if pin:
                case.cfg.llm.update(
                    provider=env["AIMEM_LLM_PROVIDER"], model=env["AIMEM_LLM_MODEL"]
                )
            stats = scheduler.sync(case.cfg, full=True)["llm"]
            assert (stats["drafts"], stats["kg_entities"], stats["kg_relations"]) == (
                1,
                2,
                1,
            )
        finally:
            case.doCleanups()
    print("PASS")


if not __debug__:
    raise SystemExit("E2E requires Python assertions. Disable -O and PYTHONOPTIMIZE.")

if __name__ == "__main__":
    sync() if sys.argv[1:] == ["sync"] else main()
