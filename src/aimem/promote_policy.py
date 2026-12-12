"""自动裁决（无人工评审）：确定性质量分 -> promote / weak / reject / expire。

设计前提：
- 模型自报 confidence 未经校准、且在 0.85 处堆叠，单独用作阈值没有分辨力；
  因此质量分同时纳入谓词权重、证据锚定、重复复述、来源权重与噪音惩罚。
- 低分记忆不直接删除：删除后同一事实会因确定性 ID 复活，且 llm_extract_state
  已记账导致不可恢复。改为 weak（复用 candidate 状态 + decay_at TTL）与 rejected 墓碑。
- 全部为纯函数 + 单条 UPDATE，可重放、可在同一事务内回滚。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from .util import now_iso

POLICY_VERSION = "q1"

# 谓词的稳定度权重：身份 > 偏好 > 决策 > 事实 > 事件
PREDICATE_WEIGHT = {
    "身份": 0.90, "偏好": 0.85, "决策": 0.80, "事实": 0.70,
    "事件": 0.50, "文档": 0.45,
}

# 来源权重：用户显式 remember > 会话规则/模型抽取 > 邮件（高敏感、无外发）
SOURCE_WEIGHT = {
    "remember": 1.00, "manual": 1.00, "dsh": 0.80,
    "email_outlook": 0.60, "generic_xlsx": 0.60,
}

# 一次性任务噪音：批次号 / 临时产出文件 / 任务动作 / 具体时间区间 —— 不是稳定事实。
# 注意不要匹配泛化的 ".json/.md"，那会把真实的工具偏好误伤。
_NOISE = re.compile(
    r"(batch[_ -]?\d+|_batch/|_label\d*/|"
    r"\S+\.(json|md|py|xlsx|txt|csv)\b|"
    r"(写入|读取|写到|存放|输出到)\s*\S+|"
    r"pday\s*在|时间范围限定|\d{8}\s*至\s*\d{8})",
    re.I)
# 瞬时情绪/试探性表述
_TRANSIENT = re.compile(r"(觉得|有点|一下|随便|试试|临时|暂时|待定|再看看)")

# 阈值由 dry-run 分布标定：候选落在 0.435–0.735（步长 0.05）。
# 0.68 以上为稳定偏好/决策；0.50–0.68 为可召回但不主导的弱记忆（带 TTL）；
# 0.50 以下是被噪音惩罚压过头的一次性任务细节。
DEFAULT_POLICY = {
    "promote_at": 0.68,
    "weak_at": 0.50,
    "weak_ttl_days": 30,
    "reject_noise": True,
}


def settings(cfg) -> dict:
    """读取 quality 策略；缺失时回落默认值，非法值不污染运行。"""
    raw = getattr(cfg, "quality", None)
    if not isinstance(raw, dict):
        return dict(DEFAULT_POLICY)
    out = dict(DEFAULT_POLICY)
    for k, default in DEFAULT_POLICY.items():
        v = raw.get(k, default)
        if isinstance(default, bool):
            out[k] = v if isinstance(v, bool) else default
        elif isinstance(default, (int, float)) and type(v) in (int, float):
            out[k] = float(v)
    if not 0.0 <= out["weak_at"] <= out["promote_at"] <= 1.0:
        out.update(DEFAULT_POLICY)
    if not 0 <= out["weak_ttl_days"] <= 3650:
        out["weak_ttl_days"] = DEFAULT_POLICY["weak_ttl_days"]
    return out


def _conf_norm(conf) -> float:
    try:
        v = float(conf)
    except (TypeError, ValueError):
        return 0.5
    return min(1.0, max(0.0, (v - 0.5) / 0.45))


def _source_weight(source_type: str) -> float:
    s = (source_type or "").strip()
    if s.startswith("llm:"):
        return 0.75
    return SOURCE_WEIGHT.get(s, 0.70)


def score(row, *, repeats: int = 0, anchored: bool = False, policy: dict | None = None) -> tuple:
    """返回 (quality, reasons)。row 需含 predicate/value/confidence/source_type。"""
    p = policy or DEFAULT_POLICY
    value = str(row["value"] or "")
    reasons: dict = {}

    q = 0.45 * _conf_norm(row["confidence"])
    q += 0.20 * PREDICATE_WEIGHT.get(str(row["predicate"] or ""), 0.60)
    q += 0.15 * (1.0 if anchored else 0.0)
    q += 0.10 * (1.0 if repeats >= 2 else 0.0)
    q += 0.10 * _source_weight(row["source_type"])

    if policy is None or p.get("reject_noise", True):
        if _NOISE.search(value):
            q -= 0.25
            reasons["noise"] = True
        if _TRANSIENT.search(value) and len(value) < 25:
            q -= 0.15
            reasons["transient"] = True
    if len(value) < 8:
        q = 0.0
        reasons["too_short"] = True
    reasons["repeats"] = repeats
    return round(min(1.0, max(0.0, q)), 4), reasons


def decide(conn, cfg, *, now: str | None = None, dry_run: bool = False) -> dict:
    """对一个候选批次自动裁决。幂等：已裁决且内容未变的候选不会重复处理。"""
    from .redact import contains_secret

    p = settings(cfg)
    now = now or now_iso()
    stats = {"promote": 0, "weak": 0, "reject": 0, "expire": 0, "skipped": 0,
             "policy": POLICY_VERSION}

    from .backup import journaler
    from .redact import REDACTED
    instant = datetime.fromisoformat(now).astimezone(timezone.utc)
    rows = conn.execute(
        "SELECT * FROM memory WHERE status='candidate' AND source_type LIKE 'llm:%'"
    ).fetchall()
    for r in rows:
        mid = r["memory_id"]
        decay = r["decay_at"]
        if decay:
            if datetime.fromisoformat(decay) > instant:
                stats["skipped"] += 1
                continue
            action, q, why = "expire", r["quality"], {"ttl": True}
        else:
            repeats, anchored = conn.execute(
                "SELECT COUNT(DISTINCT e.source_id), MAX(length(trim(e.excerpt)) >= 8)"
                " FROM memory_evidence me JOIN evidence e USING(evidence_id) WHERE me.memory_id=?",
                (mid,)).fetchone()
            q, why = score(r, repeats=repeats, anchored=bool(anchored), policy=p)
            if contains_secret(r["value"]) or REDACTED.search(r["value"]):
                action, why["secret"] = "reject", True
            elif q >= p["promote_at"]:
                action = "promote"
            elif q < p["weak_at"]:
                action = "reject"
            else:
                action = "weak"
                decay = (instant + timedelta(days=p["weak_ttl_days"])).isoformat()
        if not dry_run:
            status = {"reject":"rejected", "expire":"retracted", "promote":"active",
                      "weak":"candidate"}[action]
            with conn:
                changed = conn.execute(
                    "UPDATE memory SET status=?,quality=?,quality_at=?,decay_at=?,updated_at=?,"
                    " valid_from=CASE WHEN ?='active' THEN coalesce(valid_from,?) ELSE valid_from END,"
                    " valid_to=CASE WHEN ?='retracted' THEN ? ELSE valid_to END"
                    " WHERE memory_id=? AND status='candidate' AND decay_at IS ?",
                    (status,q,now,decay,now,status,now,status,now,mid,r["decay_at"]))
                if not changed.rowcount:
                    continue
                conn.execute("INSERT OR REPLACE INTO review_decision"
                             "(memory_id,action,quality,reason,policy_ver,decided_at) VALUES(?,?,?,?,?,?)",
                             (mid,action,q,json.dumps(why),POLICY_VERSION,now))
                if action in ("reject","expire"):
                    journaler(cfg)("reject" if action == "reject" else "retract", mid, "auto:q1")
        stats[action] += 1
    return stats
