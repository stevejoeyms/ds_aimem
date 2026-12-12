"""水位迁移：历史起点被改早时，保住已有进度，并把缺口登记为待补扫区间。

背景：progress._key() = sha256(folder, store_id, folder_id, floor)。
起点变了 scope_key 就变，旧水位不被继承——过去扫过的进度看起来归零。

这里不反算旧 key（那需要穷举 floor，不可靠），而是显式记一张索引表：
每次建立水位时登记 (folder, store_id, folder_id, floor, scope_key)，
迁移时按身份查最接近的历史水位。

迁移规则：
- 新 key 已存在      → 不动。
- 起点变早（本需求） → 继承旧 covered_to；[新floor, 旧floor) 登记为缺口。
- 起点变晚           → 旧进度仍有效，以新 floor 起步。
- 无历史水位          → 从新 floor 起步。
"""
from __future__ import annotations

from datetime import datetime, timezone

PROGRESS = 'outlook_progress'
INDEX = 'outlook_progress_index'
GAP = 'outlook_backfill_gap'


def ensure_tables(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS ' + PROGRESS +
                 ' (scope_key TEXT PRIMARY KEY, covered_to TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS ' + INDEX + ' ('
                 ' scope_key TEXT PRIMARY KEY, folder TEXT NOT NULL,'
                 ' store_id TEXT NOT NULL, folder_id TEXT NOT NULL, floor TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS ' + GAP + ' ('
                 ' scope_key TEXT NOT NULL, gap_start TEXT NOT NULL, gap_end TEXT NOT NULL,'
                 ' done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope_key, gap_start))')


def _minute(value):
    if value.utcoffset() is None:
        raise ValueError("Ambiguous Outlook timestamp")
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0)


def register(conn, *, scope_key, folder, store_id, folder_id, floor):
    """登记水位的身份与起点，供后续迁移查找。"""
    ensure_tables(conn)
    conn.execute('INSERT INTO ' + INDEX +
                 ' (scope_key, folder, store_id, folder_id, floor) VALUES(?,?,?,?,?) '
                 'ON CONFLICT(scope_key) DO UPDATE SET floor=excluded.floor',
                 (scope_key, folder, store_id, folder_id, _minute(floor).isoformat()))


def migrate(conn, *, new_key, folder, store_id, folder_id, floor, ceiling):
    """确保 new_key 存在并尽量继承旧进度。返回迁移报告（由调用方写审计）。"""
    ensure_tables(conn)
    floor, ceiling = _minute(floor), _minute(ceiling)

    row = conn.execute('SELECT covered_to FROM ' + PROGRESS +
                       ' WHERE scope_key=?', (new_key,)).fetchone()
    if row is not None:
        register(conn, scope_key=new_key, folder=folder, store_id=store_id,
                 folder_id=folder_id, floor=floor)
        return {'status': 'already_present', 'covered_to': row[0], 'gap_days': 0.0}

    # 必须在使用新起点去查历史之前完成继承，否则会把刚登记的自己当成"历史"。
    prior = _prior_checkpoint(conn, folder, store_id, folder_id, floor, new_key)
    register(conn, scope_key=new_key, folder=folder, store_id=store_id,
             folder_id=folder_id, floor=floor)
    if prior is None:
        conn.execute('INSERT INTO ' + PROGRESS + ' (scope_key, covered_to) VALUES(?,?)',
                     (new_key, floor.isoformat()))
        return {'status': 'fresh', 'covered_to': floor.isoformat(), 'gap_days': 0.0}

    old_floor, old_covered = prior
    # 旧覆盖已伸到新起点之后：直接继承，不需要补扫。
    if old_covered <= floor:
        conn.execute('INSERT INTO ' + PROGRESS + ' (scope_key, covered_to) VALUES(?,?)',
                     (new_key, floor.isoformat()))
        return {'status': 'inherited', 'covered_to': floor.isoformat(), 'gap_days': 0.0}

    # 新起点早于旧起点：旧进度仍然有效，但 [floor, old_floor) 从没扫过，
    # 必须登记为缺口，否则这段历史会永远静默地缺失。
    if old_floor >= ceiling:
        old_covered = old_floor = floor
    if old_floor > floor:
        inherit = min(old_covered, ceiling)
        conn.execute('INSERT INTO ' + PROGRESS + ' (scope_key, covered_to) VALUES(?,?)',
                     (new_key, inherit.isoformat()))
        conn.execute('INSERT INTO ' + GAP + ' (scope_key, gap_start, gap_end, done)'
                     ' VALUES(?,?,?,0) ON CONFLICT(scope_key, gap_start) DO NOTHING',
                     (new_key, floor.isoformat(), _minute(old_floor).isoformat()))
        return {'status': 'inherited_with_gap', 'covered_to': inherit.isoformat(),
                'gap_days': round((_minute(old_floor) - floor).total_seconds() / 86400.0, 2),
                'prior_floor': _minute(old_floor).isoformat()}

    # 旧起点不晚于新起点：旧覆盖已经包含新起点之后的全部已扫内容，直接继承。
    conn.execute('INSERT INTO ' + PROGRESS + ' (scope_key, covered_to) VALUES(?,?)',
                 (new_key, min(old_covered, ceiling).isoformat()))
    return {'status': 'inherited', 'covered_to': min(old_covered, ceiling).isoformat(),
            'gap_days': 0.0}



def _prior_checkpoint(conn, folder, store_id, folder_id, floor, exclude_key):
    """同身份、已覆盖范围与新区间有交集的历史水位。

    不能用 SQL 的 `floor < ?` 比较：时间戳是带偏移的 ISO 文本，字典序与时间序
    不一致（"-05:00" / "+08:00" 等偏移会让 ORDER BY 彻底错乱）。这里取回候选后
    在 Python 里用 datetime 比较。

    选取规则：优先「起点 <= 新起点 且 覆盖到新起点之后」的那个（真正重叠），
    其次取覆盖得最远的那个——宁可少继承，也不能把不重叠的进度错认成已扫。
    """
    rows = conn.execute(
        'SELECT i.floor, p.covered_to FROM ' + INDEX + ' i JOIN ' + PROGRESS + ' p'
        ' ON p.scope_key = i.scope_key WHERE i.folder=? AND i.store_id=? AND i.folder_id=?'
        ' AND i.scope_key<>? AND NOT EXISTS (SELECT 1 FROM outlook_backfill_gap g '
        'WHERE g.scope_key=i.scope_key AND g.done=0)', (folder, store_id, folder_id, exclude_key)).fetchall()
    overlapping, later = [], []
    for raw_floor, covered in rows:
        try:
            old_floor = _minute(datetime.fromisoformat(raw_floor))
            old_covered = _minute(datetime.fromisoformat(covered))
        except (TypeError, ValueError):
            continue
        if old_floor <= floor and old_covered > floor:
            overlapping.append((old_floor, old_covered))
        elif old_covered > floor:
            later.append((old_floor, old_covered))
    if overlapping:
        return min(overlapping, key=lambda pair: pair[0])
    if later:
        return min(later, key=lambda pair: pair[0])
    return None


def pending_gaps(conn, scope_key):
    """尚未补扫的缺口区间（时间正序）。"""
    ensure_tables(conn)
    return [(datetime.fromisoformat(s), datetime.fromisoformat(e)) for s, e in
            conn.execute('SELECT gap_start, gap_end FROM ' + GAP +
                         ' WHERE scope_key=? AND done=0 ORDER BY gap_start', (scope_key,))]


def close_gap(conn, scope_key, window):
    """Consume only the completed prefix, keeping the unswept suffix durable."""
    start, end = window.start.isoformat(), window.end.isoformat()
    changed = conn.execute(
        "UPDATE outlook_backfill_gap SET gap_start=?, done=(gap_end=?) "
        "WHERE scope_key=? AND gap_start=? AND done=0 AND gap_end>=?",
        (end, end, scope_key, start, end))
    if changed.rowcount != 1:
        raise RuntimeError("Outlook gap changed")
