import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aimem import graph, kg_extract
from aimem.config import Config
from aimem.db import connect, init_db
from aimem.ledger import MemoryStore

BODY = ("上周我把 CAC 平台的报价表拆成三张表，客户A中心负责对接。"
        "陈明负责确认边界值，报价系统依赖汇率服务。"
        "这份《CAC周报》引用旧版字段口径。客户A中心由陈明负责确认边界值。")

PAYLOAD = {
    "entities": [
        {"name": "CAC 平台", "kind": "项目", "quote": "我把 CAC 平台的报价表拆成三张表"},
        {"name": "客户A中心", "kind": "系统", "quote": "客户A中心负责对接"},
        {"name": "陈明", "kind": "人", "quote": "陈明负责确认边界值"},
        {"name": "报价系统", "kind": "系统", "quote": "报价系统依赖汇率服务"},
        {"name": "汇率服务", "kind": "系统", "quote": "报价系统依赖汇率服务"},
        {"name": "《CAC周报》", "kind": "文档", "quote": "这份《CAC周报》引用旧版字段口径"},
        # 丢掉：name 不在自己的引句里（不做缩写补全/后缀裁剪）
        {"name": "CAC", "kind": "项目", "quote": "客户A中心负责对接"},
        # 丢掉：本体外类型
        {"name": "汇率服务", "kind": "服务", "quote": "报价系统依赖汇率服务"},
        # 丢掉：引句不是原文
        {"name": "客户A中心", "kind": "系统", "quote": "客户A中心对接了报价表"},
    ],
    "relations": [
        {"src": "陈明", "rel": "负责", "dst": "客户A中心", "quote": "客户A中心由陈明负责确认边界值"},
        {"src": "报价系统", "rel": "依赖", "dst": "汇率服务", "quote": "报价系统依赖汇率服务"},
        # 丢掉：关系清单外
        {"src": "报价系统", "rel": "喜欢", "dst": "汇率服务", "quote": "报价系统依赖汇率服务"},
        # 丢掉：dst 不在已接受实体里
        {"src": "陈明", "rel": "参与", "dst": "不存在的系统", "quote": "陈明负责确认边界值"},
        # 丢掉：引句不是原文
        {"src": "陈明", "rel": "引用", "dst": "《CAC周报》", "quote": "陈明引用了周报"},
    ],
}


def make_cfg(tmp):
    cfg = Config(home=Path(tmp))
    cfg.llm = {"enabled": True, "provider": "fake", "model": "fake-kg",
               "api_key": "k", "allowed_sources": ["dsh"], "extract": {"enabled": True},
               "extract_kg": {"enabled": True, "provider": "", "model": ""}}
    return cfg


class KGExtractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = make_cfg(self.tmp)
        self.conn = connect(self.cfg.db_path)
        init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.store = MemoryStore(self.conn)

    def ingest(self, payload=None, h="h1"):
        return kg_extract.ingest(
            self.cfg, self.store, body=BODY,
            raw_out=json.dumps(payload or PAYLOAD, ensure_ascii=False),
            model_tag="fake-kg", h=h, key="session-1")

    def test_anchors_quotes_and_rejects_untyped(self):
        got = self.ingest()
        self.assertEqual(got, {"entities": 6, "relations": 2})
        row = self.conn.execute(
            "SELECT model, payload FROM kg_extract_state WHERE content_hash='h1'"
        ).fetchone()
        self.assertEqual(row["model"], "fake-kg")
        saved = json.loads(row["payload"])
        self.assertEqual([e["name"] for e in saved["entities"]],
                         ["CAC 平台", "客户A中心", "陈明", "报价系统", "汇率服务", "《CAC周报》"])
        # 每条实体/关系都挂了自己的逐字证据
        for item in saved["entities"] + saved["relations"]:
            self.assertTrue(self.conn.execute(
                "SELECT 1 FROM evidence WHERE evidence_id=? AND excerpt<>''",
                (item["evidence_id"],)).fetchone())

    def test_graph_projects_only_evidence_backed_edges(self):
        self.ingest()
        stats = graph.rebuild(self.conn)
        self.assertEqual(stats["relation_edges"], 2)
        edges = [dict(r) for r in self.conn.execute(
            "SELECT rel, evidence_id FROM graph_edge WHERE evidence_id IS NOT NULL"
            " ORDER BY rel")]
        self.assertEqual([e["rel"] for e in edges], ["依赖", "负责"])
        dead = edges[0]["evidence_id"]
        with self.conn:
            self.conn.execute("DELETE FROM evidence WHERE evidence_id=?", (dead,))
        self.assertEqual(graph.rebuild(self.conn)["relation_edges"], 1)

    def test_rerun_same_text_and_model_is_cached(self):
        calls = []

        def fake_chat(cfg, messages, **kwargs):
            calls.append(messages)
            return json.dumps(PAYLOAD, ensure_ascii=False)

        with patch("aimem.llm.chat", fake_chat), \
                patch("aimem.llm.resolve", lambda cfg, **kw: {"model": "fake-kg"}):
            first = kg_extract.run_for_text(
                self.cfg, self.store, text=BODY, source="dsh", key="session-1")
            second = kg_extract.run_for_text(
                self.cfg, self.store, text=BODY, source="dsh", key="session-1")
        self.assertEqual(first, {"entities": 6, "relations": 2})
        self.assertEqual(second["skipped"], "cached")
        self.assertEqual(len(calls), 1)

    def test_switching_model_is_a_new_batch(self):
        with patch("aimem.llm.model_tag", return_value="deepseek-account/deepseek-flash"):
            base = kg_extract.state_hash(self.cfg, BODY)
        with patch("aimem.llm.model_tag", return_value="zai-coding-cn/glm-5.3"):
            other = kg_extract.state_hash(self.cfg, BODY)
        self.assertNotEqual(base, other)

    def test_disabled_extractor_does_not_run(self):
        self.cfg.llm["extract_kg"] = {"enabled": False}
        self.assertEqual(kg_extract.eligible(self.cfg, BODY, "dsh"), "")
        self.assertEqual(kg_extract.run_for_text(
            self.cfg, self.store, text=BODY, source="dsh", key="k")["entities"], 0)

    def test_llm_enabled_is_required(self):
        self.cfg.llm["enabled"] = False
        self.assertEqual(kg_extract.eligible(self.cfg, BODY, "dsh"), "")

    def test_outbound_default_deny_applies_to_both_extractors(self):
        from aimem import llm_extract
        self.cfg.llm.pop("allowed_sources")
        for extractor in (kg_extract, llm_extract):
            self.assertEqual(extractor.eligible(self.cfg, BODY, "dsh"), "")
        self.cfg.llm["allowed_sources"] = ["dsh", "email_outlook", "generic_xlsx"]
        for extractor in (kg_extract, llm_extract):
            self.assertTrue(extractor.eligible(self.cfg, BODY, "dsh"))
            for forbidden in ("email_outlook", "generic_xlsx", "codex"):
                self.assertEqual(extractor.eligible(self.cfg, BODY, forbidden), "")


if __name__ == "__main__":
    unittest.main()
