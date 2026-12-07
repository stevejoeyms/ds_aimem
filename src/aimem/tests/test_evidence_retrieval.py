import asyncio
import sqlite3
import unittest
from unittest.mock import Mock

from aimem.db import init_db
from aimem.email.backend import EmailFull
from aimem.email.ingest import CHUNK_CHARS, MAX_PARAGRAPH_CHUNKS, ingest_email, is_email_indexed
from aimem.graph import rebuild
from aimem.ledger import MemoryStore
from aimem.mcp_server import Api, build_server
from aimem.retrieval import recall_evidence, search_evidence


class EvidenceRetrievalTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        init_db(self.conn)
        self.store = MemoryStore(self.conn)

    def email(self, eid, subject, body, **kwargs):
        return ingest_email(self.store, EmailFull(eid, subject, body=body, sender="Fixture"), **kwargs)

    def search(self, query, **kwargs):
        return search_evidence(self.conn, query, **kwargs)

    def test_late_body_backlink_and_quote_boundary(self):
        body = ("Initial section " + "word " * 130 + "\r\n\r\n"
                "UAT verifies SIT and the PRD.\r\n\r\n-----Original Message-----\r\nQuotedBeacon")
        legacy = self.store.add_evidence(kind="email", source_type="email_outlook", source_id="CAC1",
                                         excerpt="CAC MQ")
        self.assertFalse(is_email_indexed(self.store, "CAC1"))
        self.assertEqual(self.search("MQ", source_type="email_outlook")[0]["evidence_id"], legacy)
        result = self.email("CAC1", "CAC MQ", body)
        repeated = self.email("CAC1", "CAC MQ", body)
        self.assertEqual(result["evidence_ids"], repeated["evidence_ids"])
        self.assertTrue(is_email_indexed(self.store, "CAC1"))
        for acronym in ("MQ", "UAT", "SIT", "PRD"):
            row, = self.search(acronym, source_type="email_outlook")
            self.assertEqual(row["source_id"], "CAC1")
            self.assertTrue(row["untrusted_source"])
            self.assertIn(row["evidence_id"], result["evidence_ids"])
            self.assertIn("outlook:", row["locator"])
        self.assertFalse(self.search("QuotedBeacon", source_type="email_outlook"))
        self.assertFalse(self.search("MQ"))

    def test_budgets_and_atomic_rollback(self):
        oversized = "\n\n".join(f"section {i} " + "x" * 590 for i in range(70))
        marker = Mock(side_effect=RuntimeError("fail"))
        with self.assertRaises(RuntimeError):
            self.email("A", "S" * 1500, oversized, before_commit=marker)
        self.assertFalse(is_email_indexed(self.store, "A"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM evidence").fetchone()[0], 0)
        ok = self.email("A", "S" * 1500, oversized)
        self.assertEqual(len(ok["paragraph_evidence_ids"]), MAX_PARAGRAPH_CHUNKS)
        rows = self.conn.execute("SELECT kind,excerpt FROM evidence").fetchall()
        self.assertTrue(all(len(r["excerpt"]) <= CHUNK_CHARS for r in rows if r["kind"] != "email"))
        self.conn.rollback()
        self.assertFalse(is_email_indexed(self.store, "A"))

    def test_exact_then_lexical_then_semantic_and_hard_filters(self):
        add = self.store.add_evidence
        exact = add(kind="session_message", source_type="dsh", source_id="CAC",
                    excerpt="CAC UAT checklist")
        lexical = add(kind="session_message", source_type="dsh", source_id="CAC",
                      excerpt="checklist CAC UAT")
        same_name = add(kind="session_message", source_type="dsh", source_id="Other",
                        excerpt="CAC UAT checklist")
        vector = add(kind="session_message", source_type="dsh", source_id="CAC",
                     excerpt="CAC UAT validation plan")
        low = add(kind="session_message", source_type="dsh", source_id="CAC",
                  excerpt="CAC UAT broad update")
        wrong_anchor = add(kind="session_message", source_type="dsh", source_id="CAC",
                           excerpt="OTHER UAT validation plan")
        mail = self.email("CAC", "CAC UAT validation plan", "Body")["evidence_ids"][0]
        provider = Mock(return_value=[(mail, .99), (wrong_anchor, .99), (same_name, .99),
                                      (low, .49), (vector, .88)])
        hits = self.search("CAC UAT checklist", source_type="dsh", source_id="CAC", semantic=provider)
        self.assertEqual([(r["evidence_id"], r["match"]) for r in hits],
                         [(exact, "exact"), (lexical, "lexical"), (vector, "semantic")])
        self.assertFalse(self.search("UA"))
        self.assertFalse(self.search("%_"))
        self.assertFalse(self.search("not-in-fixture-91f"))
        self.assertEqual(recall_evidence(None, "CAC", semantic=provider)["reason"], "no_historical_intent")
        abstained = recall_evidence(self.conn, "not-in-fixture-91f", historical_intent=True)
        self.assertTrue(abstained["abstained"])

    def test_retraction_all_outlook_chunks_and_no_revived_search(self):
        result = self.email("A", "CAC UAT", "UniqueRevokedMail", auto=True)
        self.assertTrue(self.search("UniqueRevokedMail", source_type="email_outlook"))
        for m in result["added"]:
            self.conn.execute("UPDATE memory SET status='retracted' WHERE memory_id=?", (m["memory_id"],))
        self.email("A", "CAC UAT", "UniqueRevokedMail", auto=True)
        self.assertFalse(self.search("UniqueRevokedMail", source_type="email_outlook"))

    def test_mcp_email_not_visible_in_generic_search_get_or_graph(self):
        row = self.email("A", "UniqueMcpMail", "Content", auto=True)
        api = Api(cfg=object(), email_factory=Mock(side_effect=AssertionError("COM not allowed")))
        api._conn, api._store = self.conn, self.store
        memory_id = row["added"][0]["memory_id"]
        rebuild(self.conn)
        self.assertFalse(api.memory_search("UniqueMcpMail")["results"])
        self.assertIn("error", api.memory_get(memory_id))
        self.assertNotIn("UniqueMcpMail", str(api.memory_graph()))
        self.assertFalse(api.evidence_search("UniqueMcpMail", source_type="email_outlook")["results"])
        self.assertTrue(api.email_evidence_recall("UniqueMcpMail")["results"])

    def test_mcp_tool_registration_is_opt_in(self):
        try:
            import mcp
        except ImportError:
            self.skipTest("mcp SDK unavailable")
        api = Api(cfg=object())
        names = lambda server: {t.name for t in asyncio.run(server.list_tools())}
        self.assertEqual(names(build_server(api, register_memory_tools=False)), {"status"})
        self.assertNotIn("email_read", names(build_server(api)))
        self.assertIn("email_evidence_recall", names(build_server(api, register_email_recall=True)))

    def test_semantic_score_threshold_default_and_override(self):
        mid_hi = self.store.add_evidence(
            kind="session_message", source_type="dsh", source_id="s-hi",
            excerpt="数据库迁移方案讨论")
        mid_lo = self.store.add_evidence(
            kind="session_message", source_type="dsh", source_id="s-lo",
            excerpt="无关的周末天气闲聊")
        provider = lambda *_a, **_kw: [(mid_hi, 0.60), (mid_lo, 0.40)]
        hits = self.search("完全不同的同义词", source_type="dsh", semantic=provider)
        self.assertEqual([r["evidence_id"] for r in hits], [mid_hi])
        strict_hits = self.search("完全不同的同义词", source_type="dsh",
                                  semantic=provider, min_semantic_score=0.70)
        self.assertEqual(strict_hits, [])
