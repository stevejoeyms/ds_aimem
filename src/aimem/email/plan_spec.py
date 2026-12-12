"""邮件历史范围解析：把配置解析成每个文件夹一份确定的 FolderPlan。

设计要点（详见 openspec change `mail-history-backfill`）：
- 只做纯解析：不碰数据库、不碰 COM，因此可以完整单测。
- 四种意图显式表达：recent_days / absolute / interval / all。
- 优先级：folder_plans > email.history > plugin_outlook_history_from
  > plugin_outlook_recent_days。旧键只做兼容映射，不改语义。
- 冲突即拒绝："不猜默认值"——非法组合直接抛 InvalidHistoryPlan，
  绝不静默回退（静默回退正是历史上阈值被绕过、水位从未启用的根因）。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MODES = ("recent_days", "absolute", "interval", "all")

# 单窗口跨度硬上限：与 outlook_com.scan_window 的 max_span 保持一致
MAX_SPAN_HOURS = 792          # 33 天
MIN_SPAN_MINUTES = 1


class InvalidHistoryPlan(ValueError):
    """配置自相矛盾；调用方必须让整次 Outlook 同步失败，而不是猜一个默认值。"""


@dataclass(frozen=True)
class FolderPlan:
    folder: str
    mode: str
    floor: datetime            # 分钟对齐、UTC、含
    ceiling: datetime          # 分钟对齐、UTC；interval 为静态上界
    fingerprint: str           # floor/静态上界变化即变化，用于检测进度迁移
    source: str                # 该 plan 来自哪一层配置，便于排障

    @property
    def span_days(self):
        return (self.ceiling - self.floor).total_seconds() / 86400.0


def _minute(value, field_name):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise InvalidHistoryPlan('%s must be an offset-aware datetime' % field_name)
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _parse_iso(text, field_name):
    if not isinstance(text, str) or not text.strip():
        raise InvalidHistoryPlan('%s must be an ISO-8601 string with an offset' % field_name)
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        raise InvalidHistoryPlan('%s is not a valid ISO-8601 timestamp' % field_name)
    if parsed.second or parsed.microsecond:
        raise InvalidHistoryPlan("Window must align to a minute")
    return _minute(parsed, field_name)


def _fingerprint(mode, floor, ceiling):
    raw = '\0'.join((mode, floor.isoformat(), ceiling.isoformat()))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def normalize_spec(spec, *, now, source):
    """把一个 {mode,...} 规格解析成 (mode, floor, ceiling)。纯函数，可单测。"""
    if not isinstance(spec, dict):
        raise InvalidHistoryPlan('%s must be an object' % source)
    mode = spec.get('mode')
    if mode not in MODES:
        raise InvalidHistoryPlan('%s.mode must be one of %s' % (source, ', '.join(MODES)))
    now = _minute(now, 'now')

    if mode != "recent_days" and 'days' in spec:
        raise InvalidHistoryPlan("days requires recent_days")
    if mode == "recent_days":
        days = spec.get('days')
        if not isinstance(days, int) or isinstance(days, bool) or not 0 < days <= now.toordinal() - 1:
            raise InvalidHistoryPlan('%s.days must be a positive integer' % source)
        if spec.get('from') or spec.get('to'):
            raise InvalidHistoryPlan('%s.days must not be combined with from/to' % source)
        floor = now - timedelta(days=days)
        return mode, _minute(floor, source), now

    if mode == "absolute":
        floor = _parse_iso(spec.get('from'), source + '.from')
        if spec.get('to'):
            raise InvalidHistoryPlan('%s.to is only valid with mode=interval' % source)
        if floor > now:
            raise InvalidHistoryPlan('%s.from must not be in the future' % source)
        return mode, floor, now

    if mode == "interval":
        floor = _parse_iso(spec.get('from'), source + '.from')
        ceiling = _parse_iso(spec.get('to'), source + '.to')
        if floor >= ceiling:
            raise InvalidHistoryPlan('%s requires from < to' % source)
        return mode, floor, ceiling

    # mode == 'all'：不探测最老邮件（代价高且不可靠），由调用方显式给出 floor。
    floor = _parse_iso(spec.get('from'), source + '.from')
    if spec.get('to') or floor > now:
        raise InvalidHistoryPlan('Invalid all-history range')
    return mode, floor, now


def _legacy_spec(email_cfg, *, now, legacy_days_default):
    """把旧键映射成新规格；优先级与旧代码保持一致。"""
    if 'plugin_outlook_history_from' in email_cfg:
        return ({'mode': 'absolute', 'from': email_cfg['plugin_outlook_history_from']},
                'legacy:plugin_outlook_history_from')
    if 'plugin_outlook_recent_days' in email_cfg:
        return ({'mode': 'recent_days', 'days': email_cfg['plugin_outlook_recent_days']},
                'legacy:plugin_outlook_recent_days')
    return None, None


def resolve_folder(email_cfg, folder, *, now, legacy_days_default=3):
    """按既定优先级解析单个文件夹的历史范围。非法配置抛 InvalidHistoryPlan。"""
    overrides = email_cfg.get('folder_plans', {})
    if not isinstance(overrides, dict):
        raise InvalidHistoryPlan('email.folder_plans must be an object')
    if folder in overrides:
        mode, floor, ceiling = normalize_spec(overrides[folder], now=now,
                                             source='email.folder_plans[%s]' % folder)
        return FolderPlan(folder, mode, floor, ceiling,
                          _fingerprint(mode, floor, ceiling), 'folder_plans')

    history = email_cfg.get('history')
    if 'history' in email_cfg:
        mode, floor, ceiling = normalize_spec(history, now=now, source='email.history')
        return FolderPlan(folder, mode, floor, ceiling,
                          _fingerprint(mode, floor, ceiling), 'history')

    spec, source = _legacy_spec(email_cfg, now=now, legacy_days_default=legacy_days_default)
    if spec is None:
        # 没有任何历史意图：沿用旧的“只见近期、不建水位”路径。
        spec = {'mode': 'recent_days', 'days': legacy_days_default}
        source = 'default'
    mode, floor, ceiling = normalize_spec(spec, now=now, source=source)
    return FolderPlan(folder, mode, floor, ceiling,
                      _fingerprint(mode, floor, ceiling), source)


def resolve_all(email_cfg, folders, *, now, legacy_days_default=3):
    """解析所有授权文件夹。任一非法即整体失败，不返回部分结果。"""
    if not isinstance(folders, (list, tuple)) or not folders:
        raise InvalidHistoryPlan('no Outlook folder is authorized')
    plans, seen = [], set()
    for folder in folders:
        if folder in seen:
            continue
        seen.add(folder)
        plans.append(resolve_folder(email_cfg, folder, now=now,
                                    legacy_days_default=legacy_days_default))
    return tuple(plans)
