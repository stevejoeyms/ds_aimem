"""固定合成语料，运行 python -m aimem.tests.recall_benchmark。"""

import json
import statistics
import tempfile
import time
from pathlib import Path

from aimem import backup, db, retrieval, scheduler
from aimem.config import Config


def write_session(root, name, text, project, reply, stamp):
    path = root / "demo" / name / "session.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {
            "type": "session",
            "version": 4,
            "id": name,
            "createdAt": stamp,
            "cwd": project,
        },
        {
            "type": "user/message",
            "seq": 1,
            "time": str(stamp),
            "data": {
                "content": [{"type": "text", "text": text}],
                "source": {"kind": "user", "rpcId": "abc"},
                "role": "user",
                "id": "u1",
            },
        },
        {
            "type": "assistant/message",
            "seq": 2,
            "time": str(stamp + 100),
            "data": {
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": reply}],
                }
            },
        },
        {
            "type": "user/message",
            "seq": 3,
            "time": str(stamp + 200),
            "data": {
                "content": [{"type": "text", "text": "按第二个方案。"}],
                "source": {"kind": "user", "rpcId": "def"},
                "role": "user",
                "id": "u2",
            },
        },
    ]
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
        encoding="utf8",
    )
    return path


def benchmark(size=60):
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Config(home=Path(tmp))
        root = cfg.home / "sessions"
        cfg.sources = {"dsh": str(root)}
        cfg.email["sync_enabled"] = False
        cfg.backup["daily"] = False
        for i in range(size):
            text = f"讨论主题 PROJECT{i}，" + "".join(
                f"第{j}笔异常来自地区{i * j}，金额{j * 43 + i}元。" for j in range(65)
            )
            text += f"因为物流超时，最终使用 TAIL{i}。"
            write_session(
                root,
                f"session-{i}",
                text,
                f"/work/{i}/same",
                f"备选 PLAN{i}，建议先小范围试验。",
                1787824122606 + i * 1000,
            )
        result = scheduler.sync(cfg)["sources"]["dsh"]
        assert result["parsed"] == size and result["errors"] == 0
        snap = Path(backup.snapshot(cfg, "baseline"))
        conn = db.connect(cfg.db_path)
        try:
            timings = []
            counts = {}
            for kind in ("PROJECT", "TAIL", "PLAN", "ABSENT"):
                count = 0
                for i in range(20):
                    start = time.perf_counter()
                    rows = retrieval.search_evidence(conn, kind + str(i), limit=3)
                    timings.append((time.perf_counter() - start) * 1000)
                    if kind == "ABSENT":
                        count += bool(rows)
                    else:
                        count += any(
                            Path(row["source_id"]).name == f"session-{i}"
                            for row in rows
                        )
                counts[kind] = count
            print(
                json.dumps(
                    {
                        "top3_of_20": counts,
                        "median_ms": round(statistics.median(timings), 3),
                        "p95_ms": round(sorted(timings)[75], 3),
                        "snapshot_bytes": snap.stat().st_size,
                        "db_pages_bytes": conn.execute("PRAGMA page_count").fetchone()[
                            0
                        ]
                        * conn.execute("PRAGMA page_size").fetchone()[0],
                    }
                )
            )
        finally:
            conn.close()


if __name__ == "__main__":
    benchmark()
