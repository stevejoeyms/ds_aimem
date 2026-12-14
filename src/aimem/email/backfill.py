"""Plan bounded Outlook history batches and advance only completed intervals."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .progress import Window, _minute
from .plan_spec import MAX_SPAN_HOURS

class _DenseWindow(RuntimeError):
    """扫描窗口被截断：本窗口邮件数超过 limit，必须细化后重试。"""


# 细化最多 8 级：33 天 / 2^8 ≈ 3 小时。再密的文件夹应调大 scan limit 而不是无限细分。
DENSE_MAX_DEPTH = 8


DEFAULT_BUDGET = {
    "max_windows_per_folder": 40,   # 每文件夹每轮窗口上限（40 x 33d ≈ 3.6 年）
    "wall_ms": 240000,              # 单轮墙钟预算，防异常文件夹拖垮整轮
    "stop_on_errors": 3,            # 累计错误数超过即收尾
}


@dataclass
class Task:
    folder: str
    scope_key: str
    window: Window
    kind: str          # "forward" | "gap"
    priority: int
    recheck_stop: datetime | None = None


@dataclass
class PlanOutcome:
    tasks: list = field(default_factory=list)
    caught_up: list = field(default_factory=list)
    remaining_days: dict = field(default_factory=dict)
    truncated: dict = field(default_factory=dict)
    migrations: dict = field(default_factory=dict)
    dense: dict = field(default_factory=dict)
    ceilings: dict = field(default_factory=dict)


def budget_settings(email_cfg):
    """读取 email.budget，非法值回落默认（预算不是安全边界，宽容即可）。"""
    raw = (email_cfg or {}).get('budget') or {}
    if not isinstance(raw, dict):
        return dict(DEFAULT_BUDGET)
    out = dict(DEFAULT_BUDGET)
    for key, default in DEFAULT_BUDGET.items():
        value = raw.get(key, default)
        if type(value) is not int or value < 1:
            continue
        out[key] = int(value)
    if out['max_windows_per_folder'] < 1:
        out['max_windows_per_folder'] = 1
    return out


def plan_windows(conn, plans, identities, *, now, budget=None, gaps_of=None):
    """为每个文件夹规划本轮窗口。初始化检查点，不扫描邮件。

    now 必须由调用方统一传入并冻结，否则各文件夹的 ceiling 不一致，
    窗口拼接会出现 1 分钟缝隙或重叠。
    """
    from . import migrate as M

    budget = budget or DEFAULT_BUDGET
    now = _minute(now)
    outcome = PlanOutcome()
    per_folder = max(1, int(budget.get('max_windows_per_folder', 40)))
    span = timedelta(hours=MAX_SPAN_HOURS)

    for plan in plans:
        identity = identities.get(plan.folder)
        if identity is None:
            continue
        key = _scope_key(plan, identity)
        merged = M.migrate(conn, new_key=key, folder=plan.folder,
                           store_id=identity[0], folder_id=identity[1],
                           floor=plan.floor, ceiling=plan.ceiling)

        # 缺口优先：起点改早后遗留的空洞必须先补，否则历史永远缺失。
        # 缺口可能长达数百天，必须按同一跨度上限切片——单个扫描窗口永远不超过
        # MAX_SPAN_HOURS，否则后端会直接拒绝。
        depth = dense_depth(conn, key)
        folder_span = timedelta(minutes=max(1, int(span.total_seconds() / 60) // 2**depth))
        gap_used = 0
        for gap_start, gap_end in M.pending_gaps(conn, key):
            gap_end = min(gap_end, plan.ceiling, now)
            cursor = gap_start
            while cursor < gap_end and gap_used < per_folder:
                end = min(cursor + folder_span, gap_end)
                outcome.tasks.append(Task(plan.folder, key, Window(cursor, end),
                                          "gap", 0))
                cursor = end
                gap_used += 1
            if gap_used >= per_folder:
                break

        cursor = _covered_to(conn, key)
        ceiling = min(plan.ceiling, now)
        remaining = max(0, (ceiling - cursor).total_seconds() / 86400.0)
        outcome.remaining_days[plan.folder] = round(remaining, 1)
        outcome.ceilings[plan.folder] = ceiling

        # 密集退化：上一轮被截断的窗口，本轮把跨度缩小一半再试。
        depth = dense_depth(conn, key)

        outcome.dense[plan.folder] = depth

        # 前向窗口与缺口共享同一个窗口预算，避免缺口挤爆一轮。
        # 旧实现 count = per_folder - gap_budget：无缺口时 gap_budget=per_folder
        # → count=per_folder → 循环条件恒假，前向窗口一个都不排（真机靠缺口路径
        # 才碰巧跑通）。改为显式累计已用窗口数。
        count = gap_used
        while cursor < ceiling and count < per_folder:
            end = min(cursor + folder_span, ceiling)
            outcome.tasks.append(Task(plan.folder, key, Window(cursor, end),
                                      "forward", 10))
            cursor = end
            count += 1
        if count < per_folder and plan.mode != "interval":
            from .progress import plan_recheck
            recent, stop = plan_recheck(conn, key, history_from=plan.floor, now=ceiling)
            if recent:
                recent = Window(recent.start, min(recent.end, recent.start + folder_span))
                outcome.tasks.append(Task(plan.folder, key, recent, "recheck", 20, stop))
        if cursor >= ceiling:
            outcome.caught_up.append(plan.folder)
        else:
            outcome.truncated[plan.folder] = round(
                (ceiling - cursor).total_seconds() / 86400.0, 1)
        outcome.migrations[plan.folder] = merged

    # Round-robin across folders so a large folder cannot consume every batch.
    by_folder = {folder: [] for folder in identities}
    for task in outcome.tasks:
        by_folder[task.folder].append(task)
    from itertools import zip_longest
    outcome.tasks = [task for group in zip_longest(*by_folder.values()) for task in group if task]
    # 迁移结果必须落盘：run_batch 中途回滚时不能把水位的建立一起撤掉，
    # 否则下一次规划又会重复建表、重复登记，且进度永远无法累积。
    conn.commit()
    return outcome


def _scope_key(plan, identity):
    from .progress import _key
    return _key(plan.folder, identity[0], identity[1], plan.floor)


DENSE_TABLE = 'outlook_dense_state'


def dense_depth(conn, key):
    """该文件夹当前需要细化的深度（0 = 正常跨度）。"""
    conn.execute('CREATE TABLE IF NOT EXISTS ' + DENSE_TABLE +
                 ' (scope_key TEXT PRIMARY KEY, depth INTEGER NOT NULL DEFAULT 0)')
    row = conn.execute('SELECT depth FROM ' + DENSE_TABLE +
                       ' WHERE scope_key=?', (key,)).fetchone()
    return int(row[0]) if row else 0


def bump_dense(conn, key, *, maximum=None):
    """窗口被截断后加深一级，使下一轮用更细的窗口重试。"""
    depth = dense_depth(conn, key) + 1
    if maximum is not None:
        depth = min(depth, maximum)
    conn.execute('INSERT INTO ' + DENSE_TABLE + ' (scope_key, depth) VALUES(?,?) '
                 'ON CONFLICT(scope_key) DO UPDATE SET depth=excluded.depth',
                 (key, depth))
    return depth


def clear_dense(conn, key):
    """该文件夹恢复正常跨度。"""
    dense_depth(conn, key)          # 确保表存在
    conn.execute('UPDATE ' + DENSE_TABLE + ' SET depth=0 WHERE scope_key=?', (key,))


def _covered_to(conn, key):
    row = conn.execute('SELECT covered_to FROM outlook_progress WHERE scope_key=?',
                       (key,)).fetchone()
    if row is None:
        return None
    return _minute(datetime.fromisoformat(row[0]))


def _ceiling_of(outcome, task, now):
    """该文件夹本轮允许推进到的上界（已统一冻结，不会随时间漂移）。"""
    return min(outcome.ceilings.get(task.folder, now), now)


def run_batch(conn, outcome, backend, identities, *, scan, ingest, now,
              budget=None, on_error=None, stop=None):
    """按任务顺序执行；每个窗口成功后立刻推进水位并提交。

    scan(folder, identity, window) -> (window, RecentEmailScan)
    ingest(folder, identity, window, hits, counters) -> None（逐封入库并自行提交）

    水位只在窗口被完整扫描且入库无错时推进——这是唯一的不变量。
    """
    from time import monotonic

    from . import migrate as M
    from .progress import advance

    budget = budget or DEFAULT_BUDGET
    started = monotonic()
    stats = {
        "windows_total": len(outcome.tasks), "windows_done": 0,
        "windows_failed": 0, "deferred": 0, "dense": 0,
        "new": 0, "seen": 0, "scanned": 0, "errors": 0, "wall_ms": 0,
        "skipped_non_mail": 0, "rechecks": 0, "ingest_errors": 0, "ingested_new": 0, "ingested_seen": 0,
        "failures": [],
    }
    limit_ms = int(budget.get('wall_ms', 240000))
    error_cap = int(budget.get('stop_on_errors', 3))
    dense_bumped = set()

    for index, task in enumerate(outcome.tasks):
        if stop and stop():
            stats["deferred"] += len(outcome.tasks) - index
            stats["aborted"] = "stop_requested"
            break
        if stats['errors'] >= error_cap:
            stats['deferred'] += len(outcome.tasks) - index
            stats["aborted"] = "error_budget"
            break
        if (monotonic() - started) * 1000 > limit_ms:
            stats['deferred'] += len(outcome.tasks) - index
            stats["aborted"] = "wall_budget"
            break

        if task.scope_key in dense_bumped:
            # 本轮该文件夹已判定为过于密集，剩余窗口留到下一轮用更细跨度处理。
            stats['deferred'] += 1
            continue
        identity = identities.get(task.folder)
        if identity is None:
            stats['windows_failed'] += 1
            stats['errors'] += 1
            continue
        counters = {'new': 0, 'seen': 0, 'errors': 0}
        ingested = {'new': 0, 'seen': 0}
        try:
            window, recent = scan(task.folder, identity, task.window)
            stats['scanned'] += 1
            stats["skipped_non_mail"] += recent.skipped_non_mail
            if window != task.window or recent.errors:
                raise RuntimeError("Incomplete Outlook scan")
            if getattr(recent, 'truncated', False):
                # 窗口内邮件数超过 limit，说明这个窗口没扫全。此时绝不能推进
                # 水位——否则被截掉的邮件会被永久跳过。交给下一轮用更细的
                # 窗口重试（dense_depth 由 plan_windows 逐轮细化）。
                stats['dense'] = stats.get('dense', 0) + 1
                raise _DenseWindow(window)
            ingest(task.folder, identity, window, recent.hits, counters)
            # ingest 内部逐封提交：即使后面判定窗口失败，这些邮件也已经落库。
            # 所以 new/seen 必须立刻累加，否则统计会漏报已经生效的入库
            # （真机上出现过 idx +1 而 new=0 的矛盾）。
            stats['excluded'] = stats.get('excluded', 0) + counters.get('excluded', 0)
            stats['skipped_non_mail'] += counters.get('skipped_non_mail', 0)
            ingested['new'] += counters['new']
            ingested['seen'] += counters['seen']
            if counters['errors']:
                stats['ingest_errors'] += counters['errors']
                raise RuntimeError("Incomplete Outlook ingestion")
            if task.kind == 'gap':
                M.close_gap(conn, task.scope_key, window)
            elif task.kind == "recheck":
                from .progress import advance_recheck
                if not advance_recheck(conn, task.scope_key, window, stop=task.recheck_stop, now=now):
                    raise RuntimeError("Outlook recheck changed")
                stats["rechecks"] += 1
            elif not advance(conn, task.scope_key, window, complete=True):
                raise RuntimeError("Outlook checkpoint changed")
            conn.commit()
            stats['windows_done'] += 1
            if task.kind == 'forward':
                # 前向窗口成功说明该跨度已能扫全，恢复正常跨度。
                clear_dense(conn, task.scope_key)
            conn.commit()
        except _DenseWindow as exc:
            # 密集窗口是可恢复状态，不是硬错误：加深一级后下一轮重试，
            # 且不计入 stop_on_errors，避免一个密集文件夹拖垮整轮。
            conn.rollback()
            stats['windows_failed'] += 1
            # 每轮每个文件夹最多加深一级：同一轮里 22 个窗口都被截断，
            # 说明的是"这个跨度太粗"，而不是"要连降 22 级"。
            if task.scope_key not in dense_bumped:
                dense_bumped.add(task.scope_key)
                bump_dense(conn, task.scope_key, maximum=DENSE_MAX_DEPTH)
                conn.commit()
            if on_error is not None:
                on_error(task, exc)
        except Exception as exc:
            dense_bumped.add(task.scope_key)
            conn.rollback()
            stats['windows_failed'] += 1
            stats['errors'] += 1
            # 失败必须能自解释：只报 errors=1 而不写清哪个文件夹、什么异常，
            # 增量卡住时无从排查（真机上 CAC - SYS 曾失败一次却无任何线索）。
            failures = stats.setdefault('failures', [])
            if len(failures) < 20:
                failures.append({'kind': task.kind,
                                 'window': [task.window.start.isoformat(),
                                            task.window.end.isoformat()],
                                 'error': type(exc).__name__})
            if on_error is not None:
                on_error(task, exc)
        # ingest 内部逐封提交，落库量与窗口成败无关：无论走哪条分支，
        # 已入库的邮件都必须计入统计（真机上曾出现 idx +1 而 new=0）。
        stats['ingested_new'] += ingested['new']
        stats['ingested_seen'] += ingested['seen']

    stats['wall_ms'] = int((monotonic() - started) * 1000)
    return stats
