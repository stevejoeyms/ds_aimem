import os
import tempfile
import unittest

from aimem import graph
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore


def fresh():
    d = tempfile.mkdtemp()
    conn = connect(os.path.join(d, "t.db"))
    init_db(conn)
    return MemoryStore(conn), conn


class GraphTest(unittest.TestCase):
    def test_rebuild_and_query(self):
        s, conn = fresh()
        s.add_memory(predicate="偏好", value="终端用深色主题", scope="proj_x",
                     source_type="manual", status="active", confidence=0.9)
        s.add_memory(predicate="决策", value="图谱从台账派生", scope="global",
                     source_type="manual", status="active", confidence=0.8)
        conn.execute(
            "INSERT OR REPLACE INTO tool_use_stat(path, project, tool, source, uses)"
            " VALUES('f1', 'proj_x', 'Bash', 'claude_code', 3)")
        conn.commit()
        stats = graph.rebuild(conn)
        self.assertGreaterEqual(stats["edges"], 3)
        res = graph.query(conn, rel="偏好")
        self.assertGreaterEqual(len(res["edges"]), 1)
        kinds = {n["kind"] for n in res["nodes"]}
        self.assertIn("preference", kinds)
        res2 = graph.query(conn, node="user", depth=1)
        self.assertGreaterEqual(len(res2["edges"]), 2)
        stats2 = graph.rebuild(conn)
        self.assertEqual(stats["edges"], stats2["edges"])


if __name__ == "__main__":
    unittest.main()
