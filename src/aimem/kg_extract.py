"""LLM 实体/关系抽取：封闭本体 + 逐字原句锚定，只喂派生图谱。

与 llm_extract 的分工：那边产“用户中心事实”（偏好/决策/身份…），这边产
“实体 + 有向关系边”，供 graph.rebuild 投影成图。

红线（与 NEXT-STATE-0.1.18 一致）：
- 本体封闭（KINDS），关系封闭（RELS），不做开放域抽取；
- 每条实体/关系必须带逐字原句：原句在原文里找不到整条丢弃（证据锚定，防幻觉）；
- 实体名必须逐字出现在它自己的引句里（不做缩写补全、翻译、后缀裁剪）；
- 关系两端必须同时是本次抽到并被接受的实体，未出现在 entities 里的关系丢弃；
- 结果只是派生数据：按 content_hash + 模型记账，重建图谱时读它；证据被删则边消失；
- 抽取失败由调用方降级到规则关系，不中断同步。
"""
from __future__ import annotations

import json

from .util import clip, content_hash, now_iso

# 封闭本体：模型只能填这些中文 kind，落库时映射成图谱 kind。
KINDS = {"项目": "project", "人": "person", "系统": "system",
         "表": "table", "字段": "field", "文档": "document"}

# 封闭关系清单：参与/负责/依赖/确认/改期/引用。
RELS = ("参与", "负责", "依赖", "确认", "改期", "引用")

PROMPT_VERSION = 2
MAX_ENTITIES = 12
MAX_RELATIONS = 12

PROMPT = """你是个人记忆的实体与关系抽取器。只从“用户本人在 AI 对话/笔记里说的话”中抽取实体和有向关系。

只输出一个 JSON 对象（不要任何其他文字），形如：
{"entities":[{"name":"实体名，逐字来自引句，不超过40字","kind":"项目|人|系统|表|字段|文档","quote":"摘录中支持该实体的原句，逐字复制"}],
 "relations":[{"src":"实体名","rel":"参与|负责|依赖|确认|改期|引用","dst":"实体名","quote":"摘录中支持这条关系的原句，逐字复制"}]}

规则：
1. name 必须逐字出现在它自己的 quote 里；不要改写、不要补全缩写、不要翻译、不要去掉后缀；
2. kind 只能是：项目、人、系统、表、字段、文档；
3. rel 只能是：参与、负责、依赖、确认、改期、引用；方向按原句语义（src 去做 rel 到 dst）；
4. 关系两端必须同时出现在 entities 里；
5. quote 必须逐字来自摘录，找不到就整条不要输出；
6. 只抽原文明确写出的内容；“可能/也许/如果/别人说/助手建议”都不算；
7. 没有可抽取内容就输出 {"entities":[],"relations":[]}；最多 12 个实体、12 条关系。"""


def _norm(s) -> str:
    return "".join(str(s or "").split()).lower()


def _kg_cfg(cfg) -> dict:
    return ((cfg.llm or {}).get("extract_kg") or {})


def eligible(cfg, text, source) -> str:
    """门控 + 截断；返回待抽取正文（不合格返回空串）。"""
    from .extraction_policy import allows
    llm_cfg = cfg.llm or {}
    if not allows(cfg, source):
        return ""
    if not _kg_cfg(cfg).get("enabled", True):
        return ""
    body = clip(text, int(llm_cfg.get("max_batch_chars") or 6000))
    return body if len(body.strip()) >= 40 else ""


def state_hash(cfg, body: str, *, provider: str = "", model: str = "") -> str:
    llm_cfg = cfg.llm or {}
    kg = _kg_cfg(cfg)
    tag = "|".join([kg.get("provider") or provider or llm_cfg.get("provider")
                    or llm_cfg.get("base_url") or "",
                    kg.get("model") or model or llm_cfg.get("model") or "",
                    llm_cfg.get("api_key") or "", "kg-v%s" % PROMPT_VERSION])
    return content_hash(tag + "\n" + body)


def call(cfg, body: str, *, provider: str = "", model: str = ""):
    """HTTP 调用（并发段）。返回 (model_tag, raw_output)；失败抛 LLMError。"""
    from . import llm
    kg = _kg_cfg(cfg)
    llm_cfg = cfg.llm or {}
    want_provider = kg.get("provider") or provider or ""
    want_model = kg.get("model") or model or ""
    opts = ({"provider": want_provider, "model": want_model}
            if (want_provider or want_model) else {})
    out = llm.chat(llm_cfg, [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": body},
    ], max_tokens=int(llm_cfg.get("max_tokens") or 2000),
       timeout_s=int(llm_cfg.get("timeout_s") or 90), **opts)
    return llm.resolve(llm_cfg, **opts)["model"], out


def _evidence(store, key, quote, model_tag) -> str:
    return store.add_evidence(
        kind="session_message", source_type="llm:" + model_tag, source_id=key,
        locator="kg:" + content_hash(quote), speaker="user", ts="",
        excerpt=clip(quote, 400), content_hash=content_hash(quote))


def ingest(cfg, store, *, body, raw_out, model_tag, h, key) -> dict:
    """解析 + 锚定校验 + 记账（串行段，调用方持锁）。返回接受条数。"""
    from . import llm
    conn = store.conn
    data = llm.parse_json_block(raw_out)
    if isinstance(data, list):
        data = {"entities": data, "relations": []}
    if not isinstance(data, dict):
        data = {}

    from .entity import is_valid_entity_name

    entities, by_key = [], {}
    for it in [x for x in (data.get("entities") or []) if isinstance(x, dict)][:MAX_ENTITIES]:
        name = str(it.get("name") or "").strip()
        kind = KINDS.get(str(it.get("kind") or "").strip())
        quote = str(it.get("quote") or "").strip()
        nk = _norm(name)
        if not (kind and is_valid_entity_name(name) and quote and quote in body and name in quote):
            continue
        if nk in by_key:
            continue
        item = {"name": name, "kind": kind,
                "evidence_id": _evidence(store, key, quote, model_tag)}
        by_key[nk] = item
        entities.append(item)

    relations = []
    for it in [x for x in (data.get("relations") or []) if isinstance(x, dict)][:MAX_RELATIONS]:
        src = str(it.get("src") or "").strip()
        dst = str(it.get("dst") or "").strip()
        rel = str(it.get("rel") or "").strip()
        quote = str(it.get("quote") or "").strip()
        ns, nd = _norm(src), _norm(dst)
        if rel not in RELS or ns not in by_key or nd not in by_key or ns == nd:
            continue
        if not quote or quote not in body or not all(
                by_key[k]["name"] in quote for k in (ns, nd)):
            continue
        relations.append({"src": by_key[ns]["name"], "dst": by_key[nd]["name"],
                          "rel": rel,
                          "evidence_id": _evidence(store, key, quote, model_tag)})

    payload = {"entities": entities, "relations": relations}
    conn.execute(
        "INSERT OR REPLACE INTO kg_extract_state(content_hash, source_id, model,"
        " payload, done_at) VALUES(?,?,?,?,?)",
        (h, key, model_tag, json.dumps(payload, ensure_ascii=False), now_iso()))
    conn.commit()
    return {"entities": len(entities), "relations": len(relations)}


def iter_edges(conn):
    """把已记账的抽取结果还原成图谱边；证据不在了的边直接消失。"""
    live = {r[0] for r in conn.execute("SELECT evidence_id FROM evidence")}
    for (encoded,) in conn.execute(
            "SELECT payload FROM kg_extract_state ORDER BY content_hash"):
        try:
            data = json.loads(encoded)
        except Exception:
            continue
        kinds = {}
        for ent in data.get("entities") or []:
            if isinstance(ent, dict) and _norm(ent.get("name")):
                kinds[_norm(ent["name"])] = ent.get("kind")
        for rel in data.get("relations") or []:
            if not isinstance(rel, dict):
                continue
            src_kind = kinds.get(_norm(rel.get("src")))
            dst_kind = kinds.get(_norm(rel.get("dst")))
            if rel.get("evidence_id") not in live or not src_kind or not dst_kind:
                continue
            yield {"src_kind": src_kind, "src": rel.get("src"),
                   "dst_kind": dst_kind, "dst": rel.get("dst"),
                   "rel": rel.get("rel"), "evidence_id": rel["evidence_id"]}


def counts(conn) -> dict:
    states = conn.execute("SELECT COUNT(*) FROM kg_extract_state").fetchone()[0]
    entities = relations = 0
    for (encoded,) in conn.execute("SELECT payload FROM kg_extract_state"):
        try:
            data = json.loads(encoded)
        except Exception:
            continue
        entities += len(data.get("entities") or [])
        relations += len(data.get("relations") or [])
    return {"batches": states, "entities": entities, "relations": relations}


def run_for_text(cfg, store, *, text, source, key) -> dict:
    """串行兼容入口（单线程场景 / 测试）。"""
    body = eligible(cfg, text, source)
    if not body:
        return {"entities": 0, "relations": 0, "skipped": "ineligible"}
    h = state_hash(cfg, body)
    if store.conn.execute("SELECT 1 FROM kg_extract_state WHERE content_hash=?",
                          (h,)).fetchone():
        return {"entities": 0, "relations": 0, "skipped": "cached"}
    model_tag, out = call(cfg, body)
    return ingest(cfg, store, body=body, raw_out=out, model_tag=model_tag, h=h, key=key)
