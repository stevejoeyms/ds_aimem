"""Explicit plugin mail intake. Never changes the local folder grant."""
from datetime import datetime, timezone
import re

from .plan_spec import normalize_spec

CATEGORIES = ("codes", "marketing", "system", "workflow", "approval", "reports")


def validate(scope, granted):
    fields = {"folders", "history", "exclude", "senders", "keywords"}
    if not isinstance(scope, dict) or set(scope) != fields:
        raise ValueError("invalid_mail_scope")
    for key in fields - {"history"}:
        values = scope[key]
        if not isinstance(values, list) or len(values) > 100 or not all(
                isinstance(v, str) and v.strip() == v and v and len(v) <= 1024 for v in values):
            raise ValueError("invalid_mail_filter")
    if not scope["folders"] or not set(scope["folders"]) <= set(granted):
        raise ValueError("folder_not_granted")
    if not set(scope["exclude"]) <= set(CATEGORIES):
        raise ValueError("unknown_exclusion")
    plan = scope["history"]
    if not isinstance(plan, dict) or not isinstance(plan.get("mode"), str):
        raise ValueError("invalid_mail_history")
    keys = {"recent_days": {"days"}, "absolute": {"from"}, "interval": {"from", "to"},
            "all": {"from"}}
    if set(plan) - {"mode"} != keys.get(plan["mode"]):
        raise ValueError("invalid_mail_history")
    normalize_spec(plan, now=datetime.now(timezone.utc), source="memory_setup")


def apply(email):
    scope = email["memory_scope"]
    validate(scope, email["scoped_folders"])
    email.update(scoped_folders=scope["folders"], history=scope["history"], folder_plans={})


def excluded(mail, scope):
    title = mail.subject.casefold()
    names = {value.casefold() for value in
             (mail.sender, mail.directory_sender, getattr(mail, "smtp_sender", "")) if value}
    if any(s.casefold() in names for s in scope["senders"]) or any(
            k.casefold() in title for k in scope["keywords"]):
        return True
    rules = scope["exclude"]
    if re.search(r"^\s*(?:re|fw|fwd|回复|答复|转发)\s*[:：]|评论|批注|留言|决策|讨论|comment|replied|mentioned you", title):
        return False
    if "codes" in rules and re.search(r"验证码|动态口令|verification code|one.time (?:code|password)|\botp\b", title):
        return True
    origin = " ".join(names)
    auto = re.search(r"no[._ -]?reply|do[._ -]?not[._ -]?reply|mailer.daemon|自动通知|系统通知|机器人|notifications?@", origin)
    platform = re.search(r"\b(?:jira|confluence|atlassian|conf)\b", title + " " + origin)
    if "workflow" in rules and platform and re.search(
            r"分配|状态变更|工作流|订阅|摘要|页面更新|已更新|assigned|transition|status changed|subscription|digest|updated (?:a |the )?page|resolved|closed", title):
        return True
    if "approval" in rules and re.search(r"审批提醒|待审批|approval reminder|pending approval", title):
        return True
    if "reports" in rules and (auto or "自动" in title or "scheduled" in title) and re.search(
            r"日报|周报|月报|报表|(?:daily|weekly|monthly|scheduled) report", title):
        return True
    if "marketing" in rules and re.search(r"限时优惠|促销活动|营销快讯|newsletter|special offer|unsubscribe", title):
        return True
    return bool("system" in rules and (re.search(r"系统提醒|系统通知|system (?:notification|reminder)", title)
                or auto and re.search(r"提醒|通知|reminder|notification|alert", title)))
