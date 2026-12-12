"""派生图谱：全部可由台账重建，绝不作为第二事实源。

- rebuild 时应用 entity_alias 归一（同名变体指向 canonical 节点）；
- export：确定性导出 .gv（Graphviz）/ .drawio（mxGraph XML），同快照同输出。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .util import clip, now_iso, stable_id

PRED_KIND = {"偏好": "preference", "决策": "decision", "身份": "identity",
             "事实": "fact", "事件": "event"}

KIND_COLOR = {"person": "#cfe8ff", "preference": "#d5f0d5", "decision": "#ffe3b3",
              "identity": "#f0d5ff", "fact": "#e8e8e8", "event": "#ffd5d5",
              "project": "#d5e8f0", "tool": "#f5e8c8", "other": "#eeeeee",
              "system": "#e0d5f5", "table": "#d5ecec", "field": "#eae4cf",
              "document": "#f0e2d5"}


def _node(conn, kind, name, attrs=None, updated_at=None):
    nid = stable_id("node", kind, name)
    conn.execute(
        "INSERT OR IGNORE INTO graph_node(node_id, kind, name, attrs, updated_at)"
        " VALUES(?,?,?,?,?)",
        (nid, kind, name, json.dumps(attrs or {}, ensure_ascii=False),
         updated_at or now_iso()))
    return nid


def _edge(conn, src, dst, rel, *, valid_from=None, valid_to=None, status="active",
          memory_id=None, evidence_id=None, updated_at=None):
    if src == dst:
        return
    # 同一关系的多条断言/来源各自保有时间和出处，不用首条覆盖后续证据。
    conn.execute(
        "INSERT OR IGNORE INTO graph_edge(edge_id, src, dst, rel, valid_from, valid_to,"
        " status, memory_id, evidence_id, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (stable_id("edge", src, dst, rel, memory_id or "", evidence_id or ""),
         src, dst, rel, valid_from, valid_to, status, memory_id, evidence_id,
         updated_at or now_iso()))


def rebuild(conn: sqlite3.Connection, *, business_relations: bool = True, relations=None,
            kg_relations=None) -> dict:
    """原子替换派生表；台账事实、原文陈述、工具统计、LLM 实体关系是四类不同的边。"""
    from .entity import canonical_map, is_valid_entity_name
    from .relations import iter_evidence_relations
    with conn:
        conn.execute("DELETE FROM graph_edge")
        conn.execute("DELETE FROM graph_node")
        amap = canonical_map(conn)
        now = now_iso()
        conn.execute("INSERT INTO graph_node VALUES('user','person','user','{}',?)", (now,))
        for r in conn.execute(
                "SELECT * FROM memory WHERE status IN ('active','superseded') ORDER BY memory_id"):
            val_name = amap.get(r["value"], r["value"])
            if not is_valid_entity_name(val_name, max_len=None):
                continue
            kind = PRED_KIND.get(r["predicate"], "fact")
            # 字符截断只用于显示，不能用于实体身份。
            attrs = {"scope": r["scope"], "predicate": r["predicate"],
                     "src": "llm" if str(r["source_type"]).startswith("llm:") else "rules"}
            nid = _node(conn, kind, val_name, attrs, now)
            sid = "user" if r["subject"] == "user" else _node(conn, "other", r["subject"], {}, now)
            support = dict(valid_from=r["valid_from"], valid_to=r["valid_to"],
                           status=r["status"], memory_id=r["memory_id"], updated_at=now)
            _edge(conn, sid, nid, r["predicate"], **support)
            if sid == "user" and r["scope"] not in (None, "", "global"):
                pid = _entity_node(conn, "project", r["scope"], now)
                _edge(conn, sid, pid, "参与", **support)
        for t in conn.execute("SELECT DISTINCT tool FROM tool_use_stat ORDER BY tool"):
            tid = _entity_node(conn, "tool", t["tool"], now)
            _edge(conn, "user", tid, "使用", updated_at=now)
        if relations is None:
            relations = iter_evidence_relations(conn, business_relations=business_relations)
        for r in relations:
            if not (is_valid_entity_name(r["src"]) and is_valid_entity_name(r["dst"])):
                continue
            sid = _entity_node(conn, r["src_kind"], r["src"], now)
            tid = _entity_node(conn, r["dst_kind"], r["dst"], now)
            _edge(conn, sid, tid, r["rel"], evidence_id=r["evidence_id"], updated_at=now)
        # LLM 实体/关系：只认还挂在现存证据上的边；没证据的抽取结果不图上呈现。
        if kg_relations is None:
            from .kg_extract import iter_edges
            kg_relations = iter_edges(conn)
        for r in kg_relations:
            if not (is_valid_entity_name(r["src"]) and is_valid_entity_name(r["dst"])):
                continue
            sid = _entity_node(conn, r["src_kind"], r["src"], now)
            tid = _entity_node(conn, r["dst_kind"], r["dst"], now)
            _edge(conn, sid, tid, r["rel"], evidence_id=r["evidence_id"], updated_at=now)
    return {"nodes": conn.execute("SELECT COUNT(*) FROM graph_node").fetchone()[0],
            "edges": conn.execute("SELECT COUNT(*) FROM graph_edge").fetchone()[0],
            "relation_edges": conn.execute(
                "SELECT COUNT(*) FROM graph_edge WHERE evidence_id IS NOT NULL").fetchone()[0]}


def _entity_node(conn, kind, name, now):
    from .entity import typed_name
    canonical, key = typed_name(conn, kind, name)
    nid = stable_id("entity", kind, key)
    conn.execute("INSERT OR IGNORE INTO graph_node VALUES(?,?,?,'{}',?)",
                 (nid, kind, canonical, now))
    return nid


def query(conn: sqlite3.Connection, *, node=None, rel=None, depth=1, limit=80,
          evidence_only=False, include_user=False, history=False, exclude_outlook=False) -> dict:
    """限宽 BFS（可双向走，但输出保留真实有向边）。返回实际遍历的边及证据。"""
    from .entity import typed_name
    limit = max(1, min(int(limit), 200))
    depth = max(1, min(int(depth), 4))
    seed = set()
    if node:
        from .entity import entity_key
        for n in conn.execute("SELECT * FROM graph_node ORDER BY node_id"):
            if node in (n["node_id"], n["name"]) or (
                    n["node_id"] == stable_id("entity", n["kind"], entity_key(n["name"]))
                    and typed_name(conn, n["kind"], node)[1] == entity_key(n["name"])):
                seed.add(n["node_id"])
        if not seed and node and "." not in node:
            # A bare column can seed multiple tables; never merge those identities.
            seed.update(n["node_id"] for n in conn.execute(
                "SELECT node_id,name FROM graph_node WHERE kind='sql_column'")
                if entity_key(n["name"].rsplit(".", 1)[-1]) == entity_key(node))
        if not seed:
            return {"nodes": [], "edges": []}
    from .retrieval import revocation_filter
    base = """ FROM graph_edge g LEFT JOIN memory m ON m.memory_id=g.memory_id
        WHERE (COALESCE(g.memory_id,'')='' OR m.status IN ('active'"""
    base += ",'superseded'" if history else ""
    base += (")) AND (COALESCE(g.evidence_id,'')='' OR EXISTS "
             "(SELECT 1 FROM evidence e WHERE e.evidence_id=g.evidence_id" + revocation_filter() + "))")
    if exclude_outlook:
        from .retrieval import no_outlook_memory_sql, no_outlook_sql
        base += (" AND (COALESCE(g.memory_id,'')='' OR (" + no_outlook_memory_sql() + "))"
                 " AND NOT EXISTS (SELECT 1 FROM evidence xe WHERE xe.evidence_id=g.evidence_id"
                 " AND NOT (" + no_outlook_sql("xe.source_type") + "))")
    params = []
    if evidence_only or (node and depth > 1):
        base += (" AND (COALESCE(g.evidence_id,'')<>'' OR EXISTS "
                 "(SELECT 1 FROM memory_evidence me JOIN evidence ev USING(evidence_id) "
                 "WHERE me.memory_id=g.memory_id))")
    if rel:
        base += " AND g.rel=?"
        params.append(rel)
    select = "SELECT g.*, m.scope, COALESCE(m.status,g.status) AS live_status" + base
    order = (" ORDER BY (g.src='user' OR g.dst='user'), g.rel, g.src, g.dst, g.edge_id LIMIT ?"
             if node else " ORDER BY COALESCE(g.updated_at, '') DESC, g.edge_id LIMIT ?")
    edges = {}
    hops = {n: 0 for n in seed}
    parents = {}
    frontier = seed
    for hop in range(1, (depth if node else 1) + 1):
        if node and not frontier:
            break
        sql, args = select, list(params)
        if node:
            ids = sorted(frontier)
            marks = ",".join("?" for _ in ids)
            sql += f" AND (g.src IN ({marks}) OR g.dst IN ({marks}))"
            args += ids + ids
        if edges:
            sql += " AND g.edge_id NOT IN (" + ",".join("?" for _ in edges) + ")"
            args += list(edges)
        new = set()
        for row in conn.execute(sql + order, args + [limit - len(edges)]):
            e = dict(row)
            e["status"] = e.pop("live_status")
            e["hop"] = hop
            e["basis"] = "observation" if e["evidence_id"] else ("ledger" if e["memory_id"] else "telemetry")
            e["evidence"] = _evidence(conn, e)
            edges[e["edge_id"]] = e
            for nid in (e["src"], e["dst"]):
                if nid not in hops:
                    new.add(nid)
                    hops[nid] = hop if node else 0
                    parents[nid] = (e["dst"] if nid == e["src"] else e["src"], e["edge_id"])
        # user 可以作为起点/端点，但默认不作为任意两个实体间的桥。
        frontier = new if include_user else new - {"user"}
        if len(edges) >= limit:
            break
    if exclude_outlook:
        # An Outlook-only isolated seed must not reveal its node name/attrs.
        visible = {e[key] for e in edges.values() for key in ("src", "dst")}
        hops = {nid: distance for nid, distance in hops.items() if nid in visible}
        seed &= visible
    if not hops:
        return {"nodes": [], "edges": [], "mode": "recent" if not node else "neighborhood"}
    marks = ",".join("?" for _ in hops)
    nodes = [dict(r, hop=hops[r["node_id"]]) for r in conn.execute(
        f"SELECT * FROM graph_node WHERE node_id IN ({marks}) ORDER BY kind,name,node_id", list(hops))]
    # Representative shortest navigation path for each multi-hop destination.
    paths = []
    for n in nodes:
        if n["hop"] < 2:
            continue
        ids, steps = [n["node_id"]], []
        while ids[-1] in parents:
            parent, edge_id = parents[ids[-1]]
            ids.append(parent)
            steps.append(edge_id)
        paths.append({"nodes": ids[::-1], "edges": steps[::-1]})
    return {"nodes": nodes, "edges": list(edges.values()), "paths": paths,
            "mode": "recent" if not node else "neighborhood",
            "limit_reached": len(edges) == limit, "seed_ids": sorted(seed),
            "note": "邻接探索，不作传递推理；observation 是原文陈述，不等于当前已验证事实。"}


def _evidence(conn, edge):
    return [dict(row, untrusted_source=True) for row in conn.execute(
        "SELECT evidence_id,source_type,source_id,locator,speaker,ts,excerpt,content_hash FROM evidence"
        " WHERE evidence_id=? OR evidence_id IN"
        " (SELECT evidence_id FROM memory_evidence WHERE memory_id=?)"
        " ORDER BY ts DESC,evidence_id LIMIT 3", (edge["evidence_id"], edge["memory_id"]))]


# ---------------- 导出（确定性） ----------------

def _gv_esc(s) -> str:
    BS = chr(92)
    return (str(s).replace(BS, BS + BS).replace('"', BS + '"')
            .replace("\r", " ").replace("\n", " "))


def _to_gv(nodes: list, edges: list) -> str:
    lines = ["digraph aimem {", "  rankdir=LR;",
             '  node [shape=box, style="rounded,filled", fontname="Microsoft YaHei"];']
    for n in nodes:
        lines.append('  "%s" [label="%s", fillcolor="%s"];'
                     % (n["node_id"], _gv_esc(clip(n["name"], 60)),
                        KIND_COLOR.get(n["kind"], "#eeeeee")))
    for e in edges:
        lines.append('  "%s" -> "%s" [label="%s"];'
                     % (e["src"], e["dst"], _gv_esc(e["rel"])))
    lines.append("}")
    return "\n".join(lines)


KIND_ORDER = ["person", "identity", "preference", "decision", "fact", "event",
              "project", "system", "document", "table", "field", "tool", "other"]
KIND_LABEL = {"person": "人", "identity": "身份", "preference": "偏好",
              "decision": "决策", "fact": "事实", "event": "事件",
              "project": "项目", "system": "系统", "document": "文档",
              "table": "表", "field": "字段", "tool": "工具", "other": "其他"}
LLM_STROKE = "#e65100"


def _xml_attr(s) -> str:
    """XML 属性值转义。saxutils.escape 默认不转义引号，value 含 " 会产生非法 XML。"""
    return xml_escape(str(s), {'"': "&quot;", ">": "&gt;"})


def _node_src(n) -> str:
    try:
        a = n["attrs"]
        a = json.loads(a) if isinstance(a, str) else (a or {})
        return a.get("src", "") if isinstance(a, dict) else ""
    except Exception:
        return ""


def _to_drawio(nodes: list, edges: list) -> str:
    """分带网格布局：user 枢纽居顶；其余节点按 kind 分带、带内每行 12 个自动换行。
    带标题即谓词分组（故边不重复打标签，.gv 里保留边标签）；LLM 提取节点橙色粗边。"""
    by_kind: dict = {}
    for n in nodes:
        by_kind.setdefault(n["kind"], []).append(n)
    persons = by_kind.pop("person", [])
    order = [k for k in KIND_ORDER if k in by_kind] + \
            sorted(k for k in by_kind if k not in KIND_ORDER)
    per_row, box_w, box_h = 12, 200, 60
    pitch_x, pitch_y, margin = 230, 90, 40
    width = margin * 2 + per_row * pitch_x - (pitch_x - box_w)
    cells = []
    y = margin
    if persons:
        p = persons[0]
        cells.append(
            '<mxCell id="%s" value="%s" style="ellipse;whiteSpace=wrap;html=1;'
            'fillColor=%s;strokeWidth=3;fontSize=14;fontStyle=1;" vertex="1" parent="1">'
            '<mxGeometry x="%d" y="%d" width="180" height="70" as="geometry"/></mxCell>'
            % (p["node_id"], _xml_attr(p["name"]),
               KIND_COLOR.get("person", "#cfe8ff"), (width - 180) // 2, y))
        y += 110
    cells.append(
        '<mxCell id="legend" value="橙色粗边 = LLM 提取节点 · 普通边框 = 规则提取节点"'
        ' style="text;html=1;fontSize=13;fontColor=#666666;align=left;" vertex="1" parent="1">'
        '<mxGeometry x="%d" y="%d" width="480" height="26" as="geometry"/></mxCell>'
        % (margin, y))
    y += 40
    for kind in order:
        ns = sorted(by_kind[kind], key=lambda n: n["name"])
        cells.append(
            '<mxCell id="band-%s" value="%s（%d）" style="text;html=1;fontSize=16;'
            'fontStyle=1;align=left;" vertex="1" parent="1">'
            '<mxGeometry x="%d" y="%d" width="%d" height="30" as="geometry"/></mxCell>'
            % (kind, _xml_attr(KIND_LABEL.get(kind, kind)), len(ns),
               margin, y, width - 2 * margin))
        y += 42
        for i, n in enumerate(ns):
            stroke = ("strokeColor=%s;strokeWidth=2;" % LLM_STROKE
                      if _node_src(n) == "llm" else "")
            style = ("rounded=1;whiteSpace=wrap;html=1;fillColor=%s;%sfontSize=11;"
                     % (KIND_COLOR.get(kind, "#eeeeee"), stroke))
            cells.append(
                '<mxCell id="%s" value="%s" style="%s" vertex="1" parent="1">'
                '<mxGeometry x="%d" y="%d" width="%d" height="%d" as="geometry"/>'
                '</mxCell>'
                % (n["node_id"], _xml_attr(clip(n["name"], 56)), style,
                   margin + (i % per_row) * pitch_x,
                   y + (i // per_row) * pitch_y, box_w, box_h))
        y += ((len(ns) + per_row - 1) // per_row) * pitch_y + 30
    for e in edges:
        cells.append(
            '<mxCell id="%s" style="edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;'
            'strokeColor=#999999;endArrow=blockThin;" edge="1" parent="1"'
            ' source="%s" target="%s">'
            '<mxGeometry relative="1" as="geometry"/></mxCell>'
            % (e["edge_id"], e["src"], e["dst"]))
    return ('<mxfile><diagram name="aimem"><mxGraphModel><root>'
            '<mxCell id="0"/><mxCell id="1" parent="0"/>'
            + "".join(cells) +
            '</root></mxGraphModel></diagram></mxfile>')


def export(conn: sqlite3.Connection, out_path, fmt: str = "gv",
           limit: int = 2000) -> str:
    """导出当前图谱：.gv（Graphviz）或 .drawio（可编辑图）。确定性输出。"""
    fmt = (fmt or "gv").lower()
    if fmt not in ("gv", "drawio"):
        raise ValueError("format 必须是 gv 或 drawio")
    nodes = [dict(r) for r in conn.execute(
        "SELECT * FROM graph_node ORDER BY kind, name LIMIT ?", (limit,))]
    edges = [dict(r) for r in conn.execute(
        "SELECT * FROM graph_edge ORDER BY rel, src, dst LIMIT ?", (limit * 4,))]
    text = _to_gv(nodes, edges) if fmt == "gv" else _to_drawio(nodes, edges)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)
