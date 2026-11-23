"""规则式候选记忆提取（v1 不依赖 LLM）。

原则：
- 只从真人消息提取（is_human=True），assistant 说的不算；
- 注入内容（<system-reminder> 等）天然不会出现在 human_messages；
- 每句只命中一个谓词，取最强；置信度决定 auto-promote 还是进待审；
- 邮件等高敏感源走 confidence_cap 封顶 + 一律待审。
"""
from __future__ import annotations

import re

from .util import clip

CODE_FENCE = re.compile(r"```.*?```", re.S)
SENT_SPLIT = re.compile(r"[。！？!?；;\n]+")

# (predicate, pattern, confidence) —— 顺序即优先级
PATTERNS = [
    ("偏好", re.compile(
        r"(我喜欢|我偏好|我倾向|我更喜欢|我讨厌|我不喜欢|我不想要|别再|"
        r"以后(?:请|都|就)?(?:用|走|按|换)|请(?:总是|始终|一律)|不要(?:再)?用|"
        r"统一(?:用|走)|please always|always use|never use|stop using|"
        r"do not use|don'?t use|from now on|i like|i prefer|i hate)", re.I), 0.85),
    ("身份", re.compile(
        r"(\A(?:我是(?!这么|那|觉得|想|要|做|在|有点|打算|认为|准备|个|不|就|还|也|真)|"
        r"我叫|我负责|我属于|我的(?:名字|职位|角色)|i am |my name is)|"
        r"我在[^。！？!?;；]{0,16}(?:团队|部门|组|公司))", re.I), 0.9),
    ("决策", re.compile(
        r"(决定|拍板|最终确定|确定(?:用|采用)|选定|就用|改用|切换到|迁移到|定下来|"
        r"we decided|decided to|we'?re going with|chose to|let'?s use|"
        r"switch(?:ing)? to|migrate to)", re.I), 0.8),
    ("事实", re.compile(
        r"(记住|记一下|请记住|记录一下|note that|remember that|keep in mind|fyi[:：]?)",
        re.I), 0.75),
]


def drafts_from_text(text, *, scope="global", project=None, source_type,
                     source_id, locator="", ts="", excerpt=None,
                     confidence_cap=1.0, max_drafts=50) -> list:
    """从任意文本产出候选草稿（会话消息 / 邮件正文共用）。"""
    drafts = []
    body = CODE_FENCE.sub(" ", text or "")
    for sent in SENT_SPLIT.split(body):
        s = sent.strip()
        if len(s) < 4 or s.endswith(("?", "？")) or s.startswith("<"):
            continue
        for pred, pat, conf in PATTERNS:
            if pat.search(s):
                drafts.append({
                    "predicate": pred,
                    "value": clip(s, 300),
                    "confidence": min(conf, confidence_cap),
                    "scope": scope,
                    "project": project,
                    "source_type": source_type,
                    "source_id": source_id,
                    "locator": locator,
                    "ts": ts,
                    "excerpt": excerpt if excerpt is not None else s,
                })
                break
        if len(drafts) >= max_drafts:
            break
    return drafts


def extract_candidates(session) -> list:
    """从真人消息产出候选记忆草稿列表。"""
    out: list = []
    for m in session.human_messages:
        out += drafts_from_text(
            m.text, scope=session.scope or "global", project=session.project,
            source_type=session.source, source_id=session.session_id or session.path,
            locator=m.locator, ts=m.ts, excerpt=m.text)
        if len(out) >= 200:
            break
    return out
