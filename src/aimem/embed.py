"""语义召回（可选层，逐级降级到纯 FTS）：

- 向量：OpenAI 兼容 /embeddings，存 SQLite BLOB，暴力余弦（个人规模足够，
  不引向量库/扩展）；端点不支持（405 等）自动判为不可用；
- 查询扩展：embedding 不可用时，用 chat LLM 生成同义改写喂 FTS（结果缓存）；
- RRF 融合多路排序；任何一层失败都静默退回纯 FTS。
"""
from __future__ import annotations

import json
import math
import struct
import urllib.request

from .util import now_iso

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


def _ep(cfg) -> dict:
    """embedding 端点：显式配置优先，否则复用 llm 端点；不可用返回 None。"""
    ecfg = cfg.embedding or {}
    if not ecfg.get("enabled", True):
        return None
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
    return {"base_url": base, "api_key": key, "model": model or "default"}


def _embed_texts(ep: dict, texts: list) -> list:
    body = json.dumps({"model": ep["model"], "input": list(texts)},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        ep["base_url"] + "/embeddings", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + ep["api_key"]},
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    arr = sorted(data.get("data") or [], key=lambda x: x.get("index", 0))
    out = [[float(x) for x in d.get("embedding") or []] for d in arr]
    if len(out) != len(texts) or not all(out):
        raise RuntimeError("embeddings count/dim mismatch")
    return out


def build(cfg, conn) -> dict:
    """为全部 active 记忆建向量（可重建派生层）。"""
    ep = _ep(cfg)
    if not ep:
        return {"status": "disabled"}
    rows = conn.execute(
        "SELECT memory_id, subject, predicate, value FROM memory"
        " WHERE status='active' ORDER BY memory_id").fetchall()
    texts = [" ".join([r["subject"], r["predicate"], r["value"]]) for r in rows]
    if not texts:
        return {"status": "ok", "count": 0, "model": ep["model"]}
    try:
        vecs: list = []
        for i in range(0, len(texts), 64):
            vecs += _embed_texts(ep, texts[i:i + 64])
    except Exception as e:
        msg = str(e)
        if "429" in msg or "1113" in msg:
            hint = "embedding 模型无可用额度/渠道（如智谱 1113 需单独充值）；已自动降级 FTS + 查询扩展"
        elif "404" in msg or "405" in msg:
            hint = "端点不支持 /embeddings；已自动降级 FTS + 查询扩展"
        else:
            hint = "embedding 端点异常；已自动降级 FTS + 查询扩展"
        return {"status": "unavailable", "error": msg[:160], "hint": hint}
    conn.execute("DELETE FROM memory_embedding")
    now = now_iso()
    for r, v in zip(rows, vecs):
        conn.execute(
            "INSERT INTO memory_embedding(memory_id, model, dim, vec, updated_at)"
            " VALUES(?,?,?,?,?)",
            (r["memory_id"], ep["model"], len(v),
             struct.pack("<%df" % len(v), *v), now))
    conn.commit()
    return {"status": "ok", "count": len(vecs), "dim": len(vecs[0]), "model": ep["model"]}


def vector_search(cfg, conn, query: str, top_k: int = 20) -> list:
    ep = _ep(cfg)
    if not ep:
        return []
    try:
        qv = _embed_texts(ep, [query])[0]
    except Exception:
        return []
    rows = conn.execute(
        "SELECT m.memory_id, e.vec FROM memory_embedding e"
        " JOIN memory m ON m.memory_id = e.memory_id"
        " WHERE m.status='active'").fetchall()
    out = []
    for r in rows:
        v = struct.unpack("<%df" % (len(r["vec"]) // 4), r["vec"])
        dot = sum(a * b for a, b in zip(qv, v))
        na = math.sqrt(sum(a * a for a in qv)) or 1.0
        nb = math.sqrt(sum(b * b for b in v)) or 1.0
        if nb > 0 and dot > 0:
            out.append((r["memory_id"], dot / (na * nb)))
    out.sort(key=lambda x: -x[1])
    return out[:top_k]


def expand_query(cfg, conn, query: str) -> list:
    """LLM 查询扩展（缓存到 query_cache）；LLM 不可用返回 []。"""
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


def _fetch_visible(store, ids, *, scope=None, as_of=None) -> list:
    """按 store.search 同样的可见性条件补查指定 id 的记忆行。"""
    if not ids:
        return []
    from .util import now_iso
    qmarks = ",".join("?" * len(ids))
    sql = "SELECT * FROM memory m WHERE m.memory_id IN (%s)" % qmarks
    params: list = list(ids)
    if as_of:
        sql += (" AND COALESCE(m.valid_from, m.recorded_at) <= ?"
                " AND (m.valid_to IS NULL OR m.valid_to > ?)"
                " AND m.status != 'rejected'")
        params += [as_of, as_of]
    else:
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
        if store.conn.execute("SELECT COUNT(*) FROM memory_embedding").fetchone()[0]:
            vec = vector_search(cfg, store.conn, query, top_k=max(limit, 20))
            for mid, _s in vec:
                if mid not in all_rows:
                    for r in _fetch_visible(store, [mid], scope=scope, as_of=as_of):
                        all_rows[mid] = r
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
