"""语义召回（可选层，逐级降级到纯 FTS）：

- 向量：OpenAI 兼容 /embeddings，存 SQLite BLOB，暴力余弦（个人规模足够，
  不引向量库/扩展）；端点不支持（405 等）自动判为不可用；
- 查询扩展：可选用 chat LLM 生成同义改写喂 FTS（结果缓存），独立于向量层；
- RRF 融合多路排序；任何一层失败都静默退回纯 FTS。
"""
from __future__ import annotations

import json
import math
import struct
import urllib.parse
import urllib.request

from .util import now_iso

LOCAL_BGE_BASE_URL = "http://127.0.0.1:8951/v1"
LOCAL_BGE_MODEL = "bge-small-zh-v1.5-q8_0.gguf"
LOCAL_BGE_DIM = 512
# SQLite 复用 model 列存空间标识；不要把该前缀发给服务。
LOCAL_BGE_SPACE = "local-bge:cls-v1:"
LOCAL_BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

EXPAND_PROMPT = ("把下面的记忆检索查询改写成 3 个中文同义/近义查询"
                 "（换词、换说法，不改意思）。只输出一个 JSON 字符串数组，"
                 "不要任何其他文字。")


def rrf_fuse(*lists, k: int = 60) -> list:
    """多路 [(id, score)] 融合成 [(id, rrf_score)]，按分排序。"""
    agg: dict = {}
    for lst in lists:
        for rank, item in enumerate(lst or []):
            mid = item[0] if isinstance(item, (tuple, list)) else item
            agg[mid] = agg.get(mid, 0.0) + 1.0 / (k + rank + 1)
    return sorted(agg.items(), key=lambda x: -x[1])


def _local_endpoint(ecfg: dict) -> dict | None:
    base = (ecfg.get("base_url") or LOCAL_BGE_BASE_URL).strip().rstrip("/")
    try:
        url = urllib.parse.urlsplit(base)
        if (url.scheme not in ("http", "https") or
                url.hostname not in ("127.0.0.1", "localhost", "::1") or
                url.username is not None or url.query or url.fragment):
            return None
        _ = url.port  # 验证显式端口格式和范围
    except ValueError:
        return None
    model = ecfg.get("model") or LOCAL_BGE_MODEL
    return {
        "base_url": base, "api_key": ecfg.get("api_key") or "", "model": model,
        "space": LOCAL_BGE_SPACE + model, "dim": LOCAL_BGE_DIM, "local": True,
    }


def _ep(cfg) -> dict | None:
    """显式配置本地 BGE 时独立于 LLM 配置；保留原 OpenAI 兼容路径。"""
    ecfg = cfg.embedding or {}
    if not ecfg.get("enabled", True):
        return None
    if ecfg.get("provider") == "local-bge":
        return _local_endpoint(ecfg)
    base = (ecfg.get("base_url") or "").rstrip("/")
    key = ecfg.get("api_key") or ""
    model = ecfg.get("model") or ""
    if not base or not key:
        try:
            from . import llm
            r = llm.resolve(cfg.llm or {})
            base, key, model = base or r["base_url"], key or r["api_key"], model or r["model"]
        except Exception:
            return None
    if not base or not key:
        return None
    model = model or "default"
    # 保留旧远端索引标识，但不允许远端模型名占用本地命名空间。
    if model.startswith(LOCAL_BGE_SPACE):
        return None
    return {"base_url": base, "api_key": key, "model": model, "space": model}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _embed_texts(ep: dict, texts: list, *, query: bool = False) -> list:
    local = ep.get("local", False)
    if not local:
        from .model_privacy import protected_texts
        texts = protected_texts(texts)
    if local and query:
        texts = [LOCAL_BGE_QUERY_PREFIX + text for text in texts]
    body = json.dumps({"model": ep["model"], "input": texts},
                      ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if ep["api_key"]:
        headers["Authorization"] = "Bearer " + ep["api_key"]
    req = urllib.request.Request(ep["base_url"] + "/embeddings", data=body,
                                 headers=headers, method="POST")
    if local:
        # Windows 系统代理以及 HTTP_PROXY 等环境变量均不参与本地连接。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        response = opener.open(req, timeout=3 if query else 60)
    else:
        response = urllib.request.urlopen(req, timeout=60)
    with response as resp:
        data = json.load(resp)
    arr = sorted(data.get("data") or [], key=lambda x: x.get("index", 0))
    if len(arr) != len(texts):
        raise RuntimeError("embeddings count mismatch")
    if local and any(type(d.get("index")) is not int or d["index"] != i
                     for i, d in enumerate(arr)):
        raise RuntimeError("embeddings index mismatch")
    out = []
    for item in arr:
        vec = item.get("embedding")
        if not isinstance(vec, list) or not vec or (local and len(vec) != ep["dim"]):
            raise RuntimeError(f"embeddings dim mismatch (expected {ep['dim']})" if local
                               else "embeddings dim mismatch")
        if local and any(type(x) not in (int, float) for x in vec):
            raise RuntimeError("embeddings contain non-numeric values")
        vec = [float(x) for x in vec]
        if not all(math.isfinite(x) for x in vec):
            raise RuntimeError("embeddings contain non-finite values")
        out.append(vec)
    return out


def embed_memory(cfg, conn, memory_id: str, text: str) -> bool:
    """Embed a single active memory row into memory_embedding; returns True on write."""
    ep = _ep(cfg)
    if not ep or not memory_id or not (text or "").strip():
        return False
    vec = _embed_texts(ep, [text.strip()])[0]
    dim = ep.get("dim") or len(vec)
    if len(vec) != dim:
        raise RuntimeError("embeddings dim mismatch")
    blob = struct.pack("<%df" % dim, *vec)
    with conn:
        conn.execute(
            "INSERT INTO memory_embedding(memory_id, model, dim, vec, updated_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(memory_id) DO UPDATE SET model=excluded.model, dim=excluded.dim,"
            " vec=excluded.vec, updated_at=excluded.updated_at",
            (memory_id, ep["space"], dim, blob, now_iso()),
        )
    return True


def build(cfg, conn) -> dict:
    """为 active 记忆建向量；本地 BGE 仅补齐未索引或向量无效的行。"""
    ep = _ep(cfg)
    if not ep:
        return {"status": "disabled"}
    local = ep.get("local", False)
    dim = ep.get("dim")
    if local:
        # memory_id 由 subject/predicate/value/scope 派生，内容变更走新 ID。
        rows = conn.execute(
            "SELECT m.memory_id, m.subject, m.predicate, m.value, e.memory_id AS cached"
            " FROM memory m LEFT JOIN memory_embedding e ON e.memory_id=m.memory_id"
            " AND e.model=? AND e.dim=? AND typeof(e.vec)='blob' AND length(e.vec)=?"
            " WHERE m.status='active' ORDER BY m.memory_id",
            (ep["space"], dim, 4 * dim)).fetchall()
        count = len(rows)
        rows = [r for r in rows if r["cached"] is None]
    else:
        rows = conn.execute(
            "SELECT memory_id, subject, predicate, value FROM memory"
            " WHERE status='active' ORDER BY memory_id").fetchall()
        count = len(rows)
    result = {"status": "ok", "count": count, "model": ep["space"]}
    if local:
        result.update(indexed=count, new=len(rows), dim=dim)
    texts = [" ".join([r["subject"], r["predicate"], r["value"]]) for r in rows]
    if not texts:
        return result
    try:
        packed = []
        for i in range(0, len(texts), 64):
            for vec in _embed_texts(ep, texts[i:i + 64]):
                dim = dim or len(vec)
                if len(vec) != dim:
                    raise RuntimeError("embeddings dim mismatch")
                packed.append(struct.pack("<%df" % dim, *vec))
    except Exception as e:
        msg = str(e)
        if local:
            hint = "本地 BGE 端点不可用（请检查服务和 512 维模型）；保留原索引，检索降级到 FTS"
        elif "429" in msg or "1113" in msg:
            hint = "embedding 模型无可用额度/渠道（如智谱 1113 需单独充值）；已自动降级 FTS + 查询扩展"
        elif "404" in msg or "405" in msg:
            hint = "端点不支持 /embeddings；已自动降级 FTS + 查询扩展"
        else:
            hint = "embedding 端点异常；已自动降级 FTS + 查询扩展"
        return {"status": "unavailable", "error": msg[:160], "hint": hint}
    now = now_iso()
    with conn:
        if not local:
            conn.execute("DELETE FROM memory_embedding")
        conn.executemany(
            "INSERT INTO memory_embedding(memory_id, model, dim, vec, updated_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(memory_id) DO UPDATE SET model=excluded.model, dim=excluded.dim,"
            " vec=excluded.vec, updated_at=excluded.updated_at",
            ((r["memory_id"], ep["space"], dim, blob, now) for r, blob in zip(rows, packed)))
    return {**result, "dim": dim}


def vector_search(cfg, conn, query: str, top_k: int = 20, *, scope=None, visible_only=False, dsh_only=False) -> list:
    ep = _ep(cfg)
    if not ep or not (query or "").strip():
        return []
    sql = ("SELECT m.memory_id, e.dim, e.vec FROM memory_embedding e"
           " JOIN memory m ON m.memory_id = e.memory_id"
           " WHERE m.status='active' AND e.model=?")
    params = [ep["space"]]
    sql += " AND (m.valid_to IS NULL OR m.valid_to > ?)"
    params.append(now_iso())
    if scope:
        sql += " AND (m.scope=? OR m.scope='global')"
        params.append(scope)
    if ep.get("dim"):
        sql += " AND e.dim=?"
        params.append(ep["dim"])
    if visible_only or dsh_only:
        from .chat_recall import _eligible
        sql += " AND " + _eligible(dsh_only=dsh_only)
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return []
    try:
        qv = _embed_texts(ep, [query], query=True)[0]
    except Exception:
        return []
    out = []
    dim = len(qv)
    na = math.sqrt(sum(a * a for a in qv)) or 1.0
    for r in rows:
        blob = r["vec"]
        if r["dim"] != dim or not isinstance(blob, bytes) or len(blob) != 4 * dim:
            continue
        v = struct.unpack("<%df" % dim, blob)
        dot = sum(a * b for a, b in zip(qv, v))
        nb = math.sqrt(sum(b * b for b in v))
        if math.isfinite(nb) and nb > 0 and dot > 0:
            out.append((r["memory_id"], dot / (na * nb)))
    out.sort(key=lambda x: -x[1])
    return out[:top_k]


def expand_query(cfg, conn, query: str) -> list:
    """LLM 查询扩展（缓存到 query_cache）；LLM 不可用返回 []。"""
    ecfg = cfg.embedding or {}
    if (ecfg.get("provider") == "local-bge" and
            ecfg.get("allow_remote_query_expansion") is not True):
        return []
    llm_cfg = cfg.llm or {}
    if not llm_cfg.get("enabled", False) or not (query or "").strip():
        return []
    row = conn.execute("SELECT expansion FROM query_cache WHERE query=?",
                       (query,)).fetchone()
    if row and row["expansion"]:
        try:
            return json.loads(row["expansion"])
        except Exception:
            pass
    from . import llm
    try:
        out = llm.chat(llm_cfg, [
            {"role": "system", "content": EXPAND_PROMPT},
            {"role": "user", "content": query}],
            max_tokens=300, temperature=0.3, timeout_s=20)
        data = llm.parse_json_block(out)
        if not isinstance(data, list):
            return []
        exp = [str(x).strip() for x in data
               if isinstance(x, str) and 1 < len(str(x).strip()) < 60][:5]
    except Exception:
        return []
    if exp:
        conn.execute(
            "INSERT OR REPLACE INTO query_cache(query, expansion, created_at)"
            " VALUES(?,?,?)", (query, json.dumps(exp, ensure_ascii=False), now_iso()))
        conn.commit()
    return exp


def _fetch_visible(store, ids, *, scope=None) -> list:
    """按 store.search 同样的可见性条件补查指定 id 的记忆行。"""
    if not ids:
        return []
    from .util import now_iso
    qmarks = ",".join("?" * len(ids))
    sql = "SELECT * FROM memory m WHERE m.memory_id IN (%s)" % qmarks
    params: list = list(ids)
    sql += " AND m.status = 'active' AND (m.valid_to IS NULL OR m.valid_to > ?)"
    params.append(now_iso())
    if scope:
        sql += " AND (m.scope = ? OR m.scope = 'global')"
        params.append(scope)
    return [dict(r) for r in store.conn.execute(sql, params)]


def fused_search(cfg, store, query, *, scope=None, as_of=None,
                 limit=10, status="active") -> list:
    """FTS（+可选向量 +可选查询扩展）RRF 融合检索。全降级：任何一层失败都不影响。"""
    lists = []
    base = store.search(query, scope=scope, as_of=as_of, status=status, limit=limit)
    lists.append([(r["memory_id"], 0.0) for r in base])
    all_rows = {r["memory_id"]: r for r in base}

    vec = []
    try:
        # This index contains only current active memory. Never use it to answer
        # candidate/retracted or historical requests (which need their own corpus).
        if not as_of and status == "active":
            vec = vector_search(cfg, store.conn, query, top_k=max(limit, 20), scope=scope)
            for r in _fetch_visible(store, [mid for mid, _ in vec if mid not in all_rows], scope=scope):
                all_rows[r["memory_id"]] = r
    except Exception:
        vec = []

    try:
        for alt in expand_query(cfg, store.conn, query)[:3]:
            r2 = store.search(alt, scope=scope, as_of=as_of, status=status, limit=limit)
            lists.append([(r["memory_id"], 0.0) for r in r2])
            for r in r2:
                all_rows.setdefault(r["memory_id"], r)
    except Exception:
        pass

    ranked = rrf_fuse(*lists, vec)
    out = []
    for mid, _score in ranked:
        if mid in all_rows:
            out.append(all_rows[mid])
        if len(out) >= limit:
            break
    return out
