"""Regression tests for explicitly sourced, non-user graph edges."""
import sqlite3
import unittest

from aimem.db import init_db
from aimem.ledger import MemoryStore
from aimem.relations import iter_evidence_relations
from aimem.util import content_hash


# The real footprint, with a synthetic home path. MemoryStore flattens the
# original tree into one line, just as it does when archiving user chats.
INVENTORY = (
    "C:\\Users\\fixture\\.local-embed\\ ← 通用插件，总共 ~50 MB\n"
    "├── bin\\llama-server.exe ← llama.cpp CPU 版（+ 运行库）\n"
    "├── models\\bge-small-zh-v1.5-q8_0.gguf ← 25 MB 量化模型（512 维）\n"
    "└── start-embed.ps1 ← 一键启动"
)


def edge(evidence_id, src_kind, src, dst_kind, dst, rel):
    return dict(src_kind=src_kind, src=src, dst_kind=dst_kind, dst=dst,
                rel=rel, evidence_id=evidence_id)


class EvidenceRelationsTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        init_db(self.conn)
        self.store = MemoryStore(self.conn)
        self.locator = 0

    def archive(self, excerpt, *, kind="session_message", speaker="user", source="dsh"):
        self.locator += 1
        return self.store.add_evidence(
            kind=kind, source_type=source, source_id="fixture-chat",
            locator=str(self.locator), speaker=speaker, excerpt=excerpt,
            content_hash=content_hash(excerpt),
        )

    def test_typed_explicit_clauses(self):
        eid = self.archive("aimem 目前使用 SQLite 存储事实台账。aimem 用 FTS5 做全文检索。"
                           "FTS5 是 SQLite 的全文检索扩展。")
        self.assertEqual(list(iter_evidence_relations(self.conn)), [
            edge(eid, "project", "aimem", "database", "SQLite", "uses"),
            edge(eid, "project", "aimem", "technology", "FTS5", "uses"),
            edge(eid, "technology", "FTS5", "database", "SQLite", "extension_of"),
        ])

    def test_real_inventory_provides_two_hop_provenance_without_proposed_use(self):
        eid = self.archive("我想把知识图谱也做一下，然后用本地的embedding服务。\n" + INVENTORY)
        self.assertEqual(list(iter_evidence_relations(self.conn)), [
            edge(eid, "package", ".local-embed", "tool", "llama-server.exe", "contains"),
            edge(eid, "tool", "llama-server.exe", "tool", "llama.cpp", "variant_of"),
            edge(eid, "package", ".local-embed", "model", "bge-small-zh-v1.5-q8_0.gguf", "contains"),
            edge(eid, "model", "bge-small-zh-v1.5-q8_0.gguf", "dimension", "512", "has_dimension"),
            edge(eid, "package", ".local-embed", "tool", "start-embed.ps1", "contains"),
        ])

    def test_abstains_on_unasserted_or_unreliable_text(self):
        for text in (
            "以后让 aimem 用 SQLite 吧。",
            "aimem 没有使用 SQLite。",
            "aimem 曾经用 SQLite 存储事实台账。",
            "aimem uses SQLite. It no longer does.",
            "aimem uses SQLite. Is that correct?",
            "FTS全称是啥？所以FTS跟embedding本质上都是为了召回？",
            "如果需要，aimem 用 FTS5 做全文检索。",
            "回复如下：aimem 使用 SQLite。",
            "Assistant: aimem uses SQLite.",
            "看下别人给的方案：\x60\x60\x60 aimem 用 SQLite 存储台账。",
            "\x60\x60\x60\naimem uses SQLite.\n\x60\x60\x60",
            "> aimem uses SQLite.",
            "\"aimem uses SQLite.\"",
            "'aimem uses SQLite.'",
            "aimem uses SQLite…",
            "assistant replied. " + INVENTORY,
            "等以后安装吧。 " + INVENTORY,
            "如果以后要用本地的embedding服务。 " + INVENTORY,
            INVENTORY.replace("512 维", "512 维？"),
            INVENTORY.replace("└──", "├──"),
        ):
            self.archive(text)
        self.assertEqual(list(iter_evidence_relations(self.conn)), [])

    def test_requires_original_chat_source_and_user_role(self):
        text = "aimem uses SQLite."
        for kwargs in ({"speaker": "assistant"}, {"source": "llm:fixture"},
                       {"kind": "email"}, {"source": "generic_md"},
                       {"source": "generic_jsonl"}, {"source": "manual"}):
            self.archive(text, **kwargs)
        self.assertEqual(list(iter_evidence_relations(self.conn)), [])

    def test_repeatability_incrementality_and_no_writes(self):
        first = self.archive("aimem uses SQLite. aimem uses SQLite.")
        watermark = self.conn.execute("SELECT MAX(rowid) FROM evidence").fetchone()[0]
        second = self.archive("aimem uses SQLite.", source="codex")
        self.conn.commit()
        self.conn.execute("PRAGMA query_only=ON")
        changes = self.conn.total_changes
        full = list(iter_evidence_relations(self.conn))
        self.assertEqual([row["evidence_id"] for row in full], sorted([first, second]))
        self.assertEqual(list(iter_evidence_relations(self.conn)), full)
        self.assertEqual(list(iter_evidence_relations(self.conn, after_rowid=watermark)), [
            edge(second, "project", "aimem", "database", "SQLite", "uses"),
        ])
        self.assertEqual(self.conn.total_changes, changes)


if __name__ == "__main__":
    unittest.main()
