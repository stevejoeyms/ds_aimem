"""LLM 补充提取：规则跑完后，LLM 读用户消息，产候选走同一台账通道。

- LLM 只产候选（Proposal），经既有 add_memory 通道入库，绝不直接改历史；
- 每条必须带原文引句，本地核对引句真实存在（证据锚定，防幻觉）；
- llm_extract_state 按 content_hash 记账：同一批文本不重复花钱；
- 拆分为 eligible/state_hash/call/ingest 四段：call（HTTP）可放线程池并发，
  ingest（写库）由调用方持锁串行 —— 并发提速且 SQLite 写安全。
"""
from __future__ import annotations

from .util import clip, content_hash, now_iso

PROMPT = """你是个人记忆提取器。任务：从“用户本人在 AI 对话/笔记里说的话”中提取关于用户本人的稳定事实。

只输出一个 JSON 数组（不要任何其他文字），每个元素形如：
{"predicate": "身份|偏好|决策|事实|事件", "value": "简明事实，中文，主语是用户，不超过80字", "confidence": 0.0到1.0的小数, "quote": "摘录中支持该事实的原句，逐字复制"}

规则：
1. 只提取用户明确陈述的事实（我是/我叫/我用/我负责/我决定/我喜欢/我计划…）；不提取助手的建议、提问、寒暄、代码、报错信息；
2. quote 必须逐字来自摘录，否则该条会被程序丢弃；
3. 短期情绪、一次性操作细节不算稳定事实；
4. 没有可提取内容就输出 []；
5. 最多 8 条，按重要性排序。"""

VALID_PRED = ("身份", "偏好", "决策", "事实", "事件")


def _norm(s) -> str:
    return "".join(str(s or "").split()).lower()


def eligible(cfg, text, source) -> str:
    """门控 + 截断；返回待提取正文（不合格返回空串）。"""
    llm_cfg = cfg.llm or {}
    if not llm_cfg.get("enabled", False):
        return ""
    ex = llm_cfg.get("extract") or {}
    if not ex.get("enabled", True):
        return ""
    excludes = set(ex.get("exclude_sources") or []) | {"email_outlook", "generic_xlsx"}
    if source in excludes:
        return ""
    body = clip(text, int(llm_cfg.get("max_batch_chars") or 6000))
    if len(body.strip()) < 40:
        return ""
    return body


def state_hash(cfg, body: str) -> str:
    llm_cfg = cfg.llm or {}
    tag = "%s|%s|%s" % (llm_cfg.get("provider") or llm_cfg.get("base_url") or "",
                        llm_cfg.get("model") or "", llm_cfg.get("api_key") or "")
    return content_hash(tag + "\n" + body)


def call(cfg, body: str):
    """HTTP 调用（并发段）。返回 (model_tag, raw_output)；失败抛 LLMError。"""
    from . import llm
    llm_cfg = cfg.llm or {}
    model_tag = llm.resolve(llm_cfg)["model"]
    out = llm.chat(llm_cfg, [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": body},
    ], max_tokens=int(llm_cfg.get("max_tokens") or 2000),
       timeout_s=int(llm_cfg.get("timeout_s") or 90))
    return model_tag, out


def ingest(cfg, store, *, body, raw_out, model_tag, h, key, project, scope,
           batch_id=None) -> int:
    """解析 + 锚定校验 + 入库 + 记账（串行段，调用方持锁）。返回入库条数。"""
    from . import llm
    llm_cfg = cfg.llm or {}
    ex = llm_cfg.get("extract") or {}
    conn = store.conn

    data = llm.parse_json_block(raw_out)
    if isinstance(data, dict):
        data = data.get("items") or data.get("facts") or []
    items = [x for x in (data or []) if isinstance(x, dict)][:8]

    accepted = 0
    threshold = float(ex.get("auto_threshold", 0.75))
    norm_body = _norm(body)
    for it in items:
        pred = str(it.get("predicate") or "").strip()
        if pred not in VALID_PRED:
            continue
        value = str(it.get("value") or "").strip()
        quote = str(it.get("quote") or "").strip()
        try:
            conf = float(it.get("confidence"))
        except (TypeError, ValueError):
            continue
        if not value or len(value) > 200 or not (0.0 <= conf <= 1.0):
            continue
        if not quote or _norm(quote) not in norm_body:   # 证据锚定：防幻觉
            continue
        excerpt = clip(quote, 400)
        eid = store.add_evidence(
            kind="session_message", source_type="llm:" + model_tag, source_id=key,
            locator="llm:" + content_hash(quote), speaker="user", ts="",
            excerpt=excerpt, content_hash=content_hash(excerpt))
        store.add_memory(
            subject="user", predicate=pred, value=value,
            scope=scope or "global", project=project,
            status="active" if conf >= threshold else "candidate",
            confidence=min(conf, 0.95), source_type="llm:" + model_tag,
            source_id=key, evidence_id=eid, note="llm-extract",
            batch_id=batch_id, extractor_version=model_tag)
        accepted += 1

    conn.execute(
        "INSERT OR REPLACE INTO llm_extract_state(content_hash, source_id, model,"
        " drafts, done_at) VALUES(?,?,?,?,?)",
        (h, key, model_tag, accepted, now_iso()))
    conn.commit()
    return accepted


def run_for_text(cfg, store, *, text, source, key, project, scope,
                 batch_id=None) -> int:
    """串行兼容入口（单线程场景 / 测试）。"""
    body = eligible(cfg, text, source)
    if not body:
        return 0
    h = state_hash(cfg, body)
    if store.conn.execute("SELECT 1 FROM llm_extract_state WHERE content_hash=?",
                          (h,)).fetchone():
        return 0
    model_tag, out = call(cfg, body)
    return ingest(cfg, store, body=body, raw_out=out, model_tag=model_tag,
                  h=h, key=key, project=project, scope=scope, batch_id=batch_id)
