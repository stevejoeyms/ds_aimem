import sqlite3
import unittest
from unittest.mock import patch

from aimem import entity, graph
from aimem.db import init_db
from aimem.ledger import MemoryStore


class GraphPathsTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.store = MemoryStore(self.conn)
        self.ev = self.store.add_evidence(kind="session_message", source_type="dsh",
                                          source_id="session", locator="msg", speaker="user",
                                          excerpt="Project uses Engine. Engine depends on Core.")
        self.conn.commit()

    def project(self):
        rows = [dict(src_kind="project", src="Project", dst_kind="tool", dst="Engine",
                     rel="uses", evidence_id=self.ev),
                dict(src_kind="tool", src="Engine", dst_kind="tool", dst="Core",
                     rel="depends_on", evidence_id=self.ev)]
        with patch("aimem.relations.iter_evidence_relations", return_value=rows):
            return graph.rebuild(self.conn)

    def test_path_filters_and_live_provenance(self):
        self.project()
        one = graph.query(self.conn, node="Project")
        self.assertEqual(len(one["edges"]), 1)
        result = graph.query(self.conn, node="Project", depth=2, evidence_only=True)
        self.assertEqual([e["rel"] for e in result["edges"]], ["uses", "depends_on"])
        self.assertEqual(result["paths"][0]["edges"], [e["edge_id"] for e in result["edges"]])
        for edge in result["edges"]:
            self.assertEqual(edge["evidence"][0]["locator"], "msg")
            self.assertTrue(edge["evidence"][0]["untrusted_source"])
        self.assertEqual(len(graph.query(self.conn, node="Project", rel="uses", depth=2)["edges"]), 1)
        self.assertTrue(graph.query(self.conn, node="Project", depth=2, limit=1)["limit_reached"])
        self.conn.execute("DELETE FROM evidence WHERE evidence_id=?", (self.ev,))
        self.assertFalse(graph.query(self.conn, node="Project", depth=2)["paths"])

    def test_skip_user_as_bridge_and_retract_without_rebuild(self):
        mids = [self.store.add_memory(predicate="事实", value=name, status="active",
                    evidence_id=self.ev, source_type="manual")[0] for name in ("one", "two")]
        self.project()
        result = graph.query(self.conn, node="one", depth=2)
        self.assertEqual({n["name"] for n in result["nodes"]}, {"one", "user"})
        self.assertTrue(graph.query(self.conn, node="one", depth=2, include_user=True)["paths"])
        self.store.retract(mids[0])
        self.assertFalse(graph.query(self.conn, node="one", depth=2)["edges"])

    def test_typed_alias_undo_and_atomic_failure(self):
        entity.set_typed_alias(self.conn, "tool", "Core", "Core Lib")
        self.assertEqual(entity.typed_name(self.conn, "project", "Core"), ("Core", "core"))
        with self.assertRaises(ValueError):
            entity.set_typed_alias(self.conn, "tool", "Core Lib", "Something else")
        self.project()
        result = graph.query(self.conn, node="Core")
        self.assertIn("Core Lib", [n["name"] for n in result["nodes"]])
        with patch("aimem.relations.iter_evidence_relations", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                graph.rebuild(self.conn)
        self.assertEqual(graph.query(self.conn, node="Core")["paths"], result["paths"])
        self.assertEqual(graph.query(self.conn, node="Core")["edges"], result["edges"])
        entity.set_typed_alias(self.conn, "tool", "Core", None)
        self.project()
        self.assertIn("Core", [n["name"] for n in graph.query(self.conn, node="Core")["nodes"]])

    def test_different_assertions_and_long_names_preserved(self):
        for value, scope in (("a"*85+"x", "x"), ("a"*85+"x", "y"), ("a"*85+"y", "y")):
            self.store.add_memory(predicate="事实", value=value, scope=scope, status="active",
                                  source_type="manual", evidence_id=self.ev)
        self.project()
        r = graph.query(self.conn, node="user", rel="事实")
        self.assertEqual(len(r["edges"]), 3)
        self.assertEqual(len({e["dst"] for e in r["edges"]}), 2)
        self.assertEqual({e["scope"] for e in r["edges"]}, {"x", "y"})

    def test_recent_mode_and_dirty_entity_filter(self):
        from aimem.entity import is_valid_entity_name
        self.assertFalse(is_valid_entity_name('"_comment": "abc"'))
        self.assertFalse(is_valid_entity_name('$user" Write-Host'))
        self.assertTrue(is_valid_entity_name("Orion"))
        self.store.add_memory(predicate="事实", value="Orion", scope="orion",
                              status="active", source_type="manual", evidence_id=self.ev)
        self.store.add_memory(predicate="事实", value='"_comment": "ignored"', scope="orion",
                              status="active", source_type="manual", evidence_id=self.ev)
        self.project()
        res = graph.query(self.conn, node=None, limit=5)
        self.assertEqual(res.get("mode"), "recent")
        self.assertTrue(res["edges"])
        names = {n["name"] for n in res["nodes"]}
        self.assertIn("Orion", names)
        self.assertNotIn('"_comment": "ignored"', names)
