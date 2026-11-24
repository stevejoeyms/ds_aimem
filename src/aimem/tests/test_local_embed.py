import io
import json
import os
import sqlite3
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from aimem import embed
from aimem.config import Config
from aimem.db import init_db
from aimem.ledger import MemoryStore


MODEL = "bge-small-zh-v1.5-q8_0.gguf"
SPACE = "local-bge:cls-v1:" + MODEL
PREFIX = "为这个句子生成表示以用于检索相关文章："
VEC = [1.0] + [0.0] * 511


def reply(items):
    return io.BytesIO(json.dumps({"data": items}).encode())


class LocalEmbeddingTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(embedding={"provider": "local-bge"})
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        init_db(self.conn)
        self.store = MemoryStore(self.conn)

    def memory(self, text, status="active"):
        return self.store.add_memory(predicate="偏好", value=text, status=status,
                                     source_type="claude_code")[0]

    def put_vector(self, mid, model=SPACE, dim=512, blob=None):
        if blob is None:
            blob = struct.pack("<%df" % dim, *VEC[:dim])
        self.conn.execute("INSERT INTO memory_embedding(memory_id,model,dim,vec) VALUES(?,?,?,?)",
                          (mid, model, dim, blob))
        self.conn.commit()

    def test_local_defaults_loopback_only_and_independent_of_llm(self):
        with patch("aimem.llm.resolve") as resolve:
            ep = embed._ep(self.cfg)
            self.assertEqual(ep["base_url"], "http://127.0.0.1:8951/v1")
            self.assertEqual((ep["model"], ep["space"], ep["api_key"], ep["dim"]),
                             (MODEL, SPACE, "", 512))
            for url in ("https://example.com/v1", "http://127.0.0.1:bad/v1",
                        "http://user@127.0.0.1/v1", "http://localhost/v1?q=1"):
                with self.subTest(url=url):
                    self.cfg.embedding["base_url"] = url
                    self.assertIsNone(embed._ep(self.cfg))
            self.cfg.embedding.update(enabled=False)
            self.assertEqual(embed.build(self.cfg, self.conn), {"status": "disabled"})
            resolve.assert_not_called()

    def test_http_build_and_search_bypass_proxy_and_distinguish_query(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), payload))
                if self.path == "/redirect/embeddings":
                    self.send_response(307)
                    self.send_header("Location", "/v1/embeddings")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                items = [{"index": i, "embedding": VEC}
                         for i in reversed(range(len(payload["input"])))]
                self.wfile.write(reply(items).getvalue())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                host = f"http://127.0.0.1:{server.server_port}"
                self.cfg.embedding["base_url"] = host + "/v1/"
                first = self.memory("自行车")
                self.memory("公交")
                mem = self.conn.execute("SELECT subject,predicate,value FROM memory ORDER BY memory_id")
                expected = [" ".join(tuple(row)) for row in mem]
                with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}), \
                        patch("urllib.request.getproxies", side_effect=AssertionError("proxy lookup")):
                    self.assertEqual(embed.build(self.cfg, self.conn),
                                     {"status": "ok", "count": 2, "indexed": 2, "new": 2,
                                      "dim": 512, "model": SPACE})
                    self.assertIn((first, 1.0), embed.vector_search(self.cfg, self.conn, "骑行"))
                    self.cfg.embedding["base_url"] = host + "/redirect"
                    with self.assertRaises(HTTPError):
                        embed._embed_texts(embed._ep(self.cfg), ["secret"])
                self.assertEqual(requests, [
                    ("/v1/embeddings", None, {"model": MODEL, "input": expected}),
                    ("/v1/embeddings", None, {"model": MODEL, "input": [PREFIX + "骑行"]}),
                    ("/redirect/embeddings", None, {"model": MODEL, "input": ["secret"]}),
                ])
                self.assertEqual([tuple(r) for r in self.conn.execute(
                    "SELECT DISTINCT model,dim,length(vec) FROM memory_embedding")],
                    [(SPACE, 512, 2048)])
            finally:
                server.shutdown()
                thread.join()

    def test_vector_search_ignores_other_spaces_dimensions_and_bad_blobs(self):
        match = self.memory("match")
        self.put_vector(match)
        self.put_vector(self.memory("old remote"), model=MODEL)
        self.put_vector(self.memory("other local model"), model=SPACE + "-different")
        self.put_vector(self.memory("wrong dimension"), dim=511)
        self.put_vector(self.memory("truncated"), blob=b"bad")
        self.put_vector(self.memory("inactive", status="candidate"))
        with patch("urllib.request.OpenerDirector.open", return_value=reply([
                {"index": 0, "embedding": VEC}])):
            self.assertEqual(embed.vector_search(self.cfg, self.conn, "q"), [(match, 1.0)])
        self.cfg.embedding["model"] = "new-model"
        with patch("urllib.request.OpenerDirector.open") as request:
            self.assertEqual(embed.vector_search(self.cfg, self.conn, "q"), [])
            request.assert_not_called()

    def test_bad_responses_do_not_replace_index_or_produce_search_hits(self):
        mid = self.memory("existing")
        self.put_vector(mid)
        self.memory("new uncached document")
        bad_cases = {
            "bad dimension": [{"index": 0, "embedding": VEC[:-1]}],
            "missing item": [],
            "bad index": [{"index": 1, "embedding": VEC}],
            "non-finite": [{"index": 0, "embedding": [float("nan")] + VEC[1:]}],
            "non-number": [{"index": 0, "embedding": ["1.0"] + VEC[1:]}],
        }
        sql = "SELECT * FROM memory_embedding"
        before = [tuple(r) for r in self.conn.execute(sql)]
        for label, items in bad_cases.items():
            with self.subTest(case=label), patch("urllib.request.OpenerDirector.open",
                                                 side_effect=lambda *a, **kw: reply(items)):
                self.assertEqual(embed.build(self.cfg, self.conn)["status"], "unavailable")
                self.assertEqual(embed.vector_search(self.cfg, self.conn, "q"), [])
                self.assertEqual([tuple(r) for r in self.conn.execute(sql)], before)

    def test_incremental_build_only_embeds_missing_or_incompatible_rows(self):
        cached = self.memory("current")
        self.put_vector(cached)
        self.conn.execute("UPDATE memory_embedding SET updated_at='unchanged' WHERE memory_id=?",
                          (cached,))
        self.conn.commit()
        self.put_vector(self.memory("old model"), model=MODEL)
        self.put_vector(self.memory("bad blob"), blob=b"bad")
        self.memory("uncached")
        inactive = self.memory("inactive", status="candidate")
        self.put_vector(inactive, model="inactive-old")
        with patch("urllib.request.OpenerDirector.open", return_value=reply([
                {"index": i, "embedding": VEC} for i in range(3)])) as request:
            self.assertEqual(embed.build(self.cfg, self.conn),
                             {"status": "ok", "count": 4, "indexed": 4, "new": 3,
                              "dim": 512, "model": SPACE})
            request.assert_called_once()
            payload = json.loads(request.call_args.args[0].data)
            self.assertEqual(set(payload["input"]),
                             {"user 偏好 old model", "user 偏好 bad blob", "user 偏好 uncached"})
            request.reset_mock()
            self.assertEqual(embed.build(self.cfg, self.conn)["new"], 0)
            request.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT updated_at FROM memory_embedding WHERE memory_id=?",
                                           (cached,)).fetchone()[0], "unchanged")
        self.assertEqual(self.conn.execute("SELECT model FROM memory_embedding WHERE memory_id=?",
                                           (inactive,)).fetchone()[0], "inactive-old")

    def test_failed_second_batch_keeps_existing_index(self):
        mid = self.memory("existing")
        self.put_vector(mid, model="old-index")
        for i in range(64):
            self.memory(f"document {i}")
        first_batch = reply([{"index": i, "embedding": VEC} for i in range(64)])
        with patch("urllib.request.OpenerDirector.open", side_effect=[first_batch, URLError("offline")]):
            self.assertEqual(embed.build(self.cfg, self.conn)["status"], "unavailable")
        self.assertEqual([tuple(r) for r in self.conn.execute(
            "SELECT memory_id,model FROM memory_embedding")], [(mid, "old-index")])

    def test_service_failure_does_not_use_remote_embedding_and_retains_fts(self):
        mid = self.memory("自行车")
        self.put_vector(mid)
        explicit_llm = {"api_key": "never-send", "base_url": "https://example.com/v1"}
        self.cfg.llm.update(explicit_llm, enabled=True)
        self.memory("new uncached document")
        with patch("urllib.request.OpenerDirector.open", side_effect=URLError("offline")) as local, \
                patch("urllib.request.urlopen") as remote, patch("aimem.llm.resolve") as resolve, \
                patch("aimem.llm.chat", return_value='["自行车通勤"]') as chat:
            self.assertEqual(embed.build(self.cfg, self.conn)["status"], "unavailable")
            self.assertEqual([r["memory_id"] for r in embed.fused_search(
                self.cfg, self.store, "自行车")], [mid])
            self.assertEqual([call.kwargs["timeout"] for call in local.call_args_list], [60, 3])
            remote.assert_not_called()
            resolve.assert_not_called()
            chat.assert_not_called()
            self.cfg.embedding["allow_remote_query_expansion"] = True
            self.assertEqual([r["memory_id"] for r in embed.fused_search(
                self.cfg, self.store, "自行车")], [mid])
            chat.assert_called_once()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0], 1)

    def test_remote_retains_model_key_raw_query_and_non_512_dimensions(self):
        self.cfg.embedding = {"base_url": "https://example.com/v1", "api_key": "key",
                              "model": MODEL}
        self.memory("remote")
        with patch("urllib.request.urlopen", side_effect=lambda *a, **kw: reply([
                {"index": 0, "embedding": [1.0, 0.0]}])) as remote:
            self.assertEqual(embed.build(self.cfg, self.conn)["model"], MODEL)
            self.assertEqual(len(embed.vector_search(self.cfg, self.conn, "raw")), 1)
            req = remote.call_args.args[0]
            self.assertEqual(json.loads(req.data), {"model": MODEL, "input": ["raw"]})
            self.assertEqual(req.get_header("Authorization"), "Bearer key")
            self.assertEqual(tuple(self.conn.execute(
                "SELECT model,dim FROM memory_embedding").fetchone()), (MODEL, 2))
        self.cfg.embedding["model"] = SPACE
        self.assertIsNone(embed._ep(self.cfg))
