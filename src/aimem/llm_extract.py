"""LLM 补充提取：规则跑完后，LLM 读用户消息，产候选走同一台账通道。

- LLM 只产候选（Proposal），经既有 add_memory 通道入库，绝不直接改历史；
- 每条必须带原文引句，本地核对引句真实存在（证据锚定，防幻觉）；
- llm_extract_state 按 content_hash 记账：同一批文本不重复花钱；
- 端点/解析失败抛 LLMError，由调度方记录并降级，规则管道不受影响。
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


def run_for_text(cfg, store, *, text, source, key, project, scope,
                 batch_id=None) -> int:
    """对一个文本块跑 LLM 提取，返回入库条数（0 = 无新内容/被门控）。"""
    llm_cfg = cfg.llm or {}
    if not llm_cfg.get("enabled", False):
        return 0
    ex = llm_cfg.get("extract") or {}
    if not ex.get("enabled", True):
        return 0
    excludes = set(ex.get("exclude_sources") or []) | {"email_outlook", "generic_xlsx"}
    if source in excludes:
        return 0
    body = clip(text, int(llm_cfg.get("max_batch_chars") or 6000))
    if len(body.strip()) < 40:
        return 0
    tag = "%s|%s|%s" % (llm_cfg.get("provider") or llm_cfg.get("base_url") or "",
                        llm_cfg.get("model") or "", llm_cfg.get("api_key") or "")
    h = content_hash(tag + "\n" + body)
    conn = store.conn
    if conn.execute("SELECT 1 FROM llm_extract_state WHERE content_hash=?",
                    (h,)).fetchone():
        return 0

    from . import llm
    model_tag = llm.resolve(llm_cfg)["model"]
    out = llm.chat(llm_cfg, [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": body},
    ], max_tokens=int(llm_cfg.get("max_tokens") or 2000),
       timeout_s=int(llm_cfg.get("timeout_s") or 90))

    data = llm.parse_json_block(out)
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
        if not quote or _norm(quote) not in norm_body:   # 证据锚定：无引句/引句不在原文 -> 丢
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
