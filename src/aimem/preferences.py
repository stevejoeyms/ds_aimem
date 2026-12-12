"""偏好快照：把台账里稳定的偏好字段化，交给 DSH 宿主注入会话。

- 只读 status='active' 的“偏好”事实，按关键词归到三个字段：语言 / 详略 / 顺序；
- 只输出这三个字段的短指令：不拼原句、不写进 DSH 指令文件、不改全局 prompt；
- 快照写到 <aimem home>/prompt-preferences.json，宿主每次组装前重读；
- preferences.enabled=false 时写 enabled=false 且 text 为空 —— 关闭即不注入；
- 临时指令（“这次用英文”）不进台账，所以不会进快照。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .util import now_iso

SNAPSHOT_NAME = "prompt-preferences.json"

# (关键词, 该字段的指令)。同一字段取最新一条命中。
_FIELDS = (
    ("language", (("中文", "汉语", "chinese"), "用中文回答"),
                 (("英文", "english"), "用英文回答")),
    ("verbosity", (("简洁", "简短", "精简", "别太长", "不要太长", "concise", "brief"),
                   "回答保持简洁"),
                  (("详细", "具体", "多说点", "detailed"), "回答尽量详细")),
    ("answer_order", (("先给结论", "先说结论", "先讲结论", "结论先行", "结论在前"),
                      "先给结论再展开")),
)
FIELD_LABEL = {"language": "语言", "verbosity": "详略", "answer_order": "顺序"}


def snapshot_path(cfg) -> Path:
    return Path(cfg.home) / SNAPSHOT_NAME


def _match(field_rules, value: str) -> str:
    low = str(value or "").casefold()
    for words, directive in field_rules:
        if any(w.casefold() in low for w in words):
            return directive
    return ""


_UNIVERSAL = re.compile(
    r"全局|所有(?:的)?(?:项目|对话|会话)|跨项目|无论(?:哪个|什么)项目|任何项目|"
    r"all (?:projects|conversations)|globally", re.I)
_LIMITED = re.compile(
    r"项目|这次|此次|这轮|这回|本次|本轮|当前|临时|暂时|仅限|这份|今天|这条|"
    r"客户说|他说|她说|例如|举例|不要用|不喜欢|不想|别用|不偏好|不要再|禁止|"
    r"this (?:time|chat|project)|for now|only|never|do not|don't|[「『“\x22]|[?？]", re.I)
_STYLE = re.compile(
    r"回答|回复|答复|交流|沟通|输出|先[给讲说]结论|结论[在先]|"
    r"^(?:我偏好|以后都用|默认用|请始终用)(?:中文|英文|简洁|简短|详细)$|"
    r"\b(?:respond|reply|answers?|responses?|replies|brief|concise)\b", re.I)


def _global_style(row):
    value = row["value"].strip()
    if _LIMITED.search(_UNIVERSAL.sub("", value)) or not _STYLE.search(value):
        return False
    return bool(_UNIVERSAL.search(value) or
                (row["scope"] == "global" and not row["project"]))


def build(conn) -> dict:
    """从台账取最新命中的偏好指令；没有命中就是空 dict（不注入）。"""
    fields: dict = {}
    rows = conn.execute(
        "SELECT memory_id, value, recorded_at, scope, project FROM memory"
        " WHERE predicate='偏好' AND status='active' AND source_type NOT LIKE 'llm:%'"
        " ORDER BY recorded_at DESC, memory_id")
    for row in rows:
        if not _global_style(row):
            continue
        for name, *rules in _FIELDS:
            if name in fields:
                continue
            directive = _match(rules, row["value"])
            if directive:
                fields[name] = {"directive": directive,
                                "memory_id": row["memory_id"],
                                "recorded_at": row["recorded_at"]}
        if len(fields) == len(_FIELDS):
            break
    return fields


def render(fields: dict) -> str:
    lines = ["【本机记忆里的长期偏好（快照，不是本轮指令）】"]
    for name, *_rest in _FIELDS:
        item = fields.get(name)
        if item:
            lines.append("- %s：%s" % (FIELD_LABEL[name], item["directive"]))
    return "\n".join(lines) if len(lines) > 1 else ""


def write(cfg, conn=None) -> dict:
    """生成/清除快照文件；返回可放进同步回执的摘要（不含正文）。"""
    from .db import connect
    own = conn is None
    if own:
        conn = connect(cfg.db_path)
    try:
        enabled = (cfg.preferences or {}).get("enabled", True) is True
        fields = build(conn) if enabled else {}
    finally:
        if own:
            conn.close()
    text = render(fields) if enabled else ""
    payload = {"schema": 3, "enabled": enabled, "text": text,
               "fields": {name: fields[name]["directive"] for name in fields},
               "updated_at": now_iso(),
               "source": "aimem ledger (active non-LLM preferences)"}
    path = snapshot_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return {"enabled": enabled, "injected": bool(text),
            "fields": sorted(fields), "file": path.name}


def load(cfg) -> dict:
    """读快照（宿主侧行为用 Python 复现时使用）。缺失或损坏一律视为不注入。"""
    try:
        data = json.loads(snapshot_path(cfg).read_text(encoding="utf-8"))
    except Exception:
        return {"enabled": False, "text": ""}
    if not isinstance(data, dict) or data.get("schema") != 3 or data.get("enabled") is not True:
        return {"enabled": False, "text": ""}
    return data
