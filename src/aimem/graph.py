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
              "project": "#d5e8f0", "tool": "#f5e8c8", "other": "#eeeeee"}


def _node(conn, kind, name, attrs=None, updated_at=None):
    nid = stable_id("node", kind, name)
    conn.execute(
        "INSERT OR IGNORE INTO graph_node(node_id, kind, name, attrs, updated_at)"
        " VALUES(?,?,?,?,?)",
        (nid, kind, name, json.dumps(attrs or {}, ensure_ascii=False),
         updated_at or now_iso()))
    return nid


def _edge(conn, src, dst, rel, *, valid_from=None, valid_to=None, status="active",
          memory_id=None, updated_at=None):
    conn.execute(
        "INSERT OR IGNORE INTO graph_edge(edge_id, src, dst, rel, valid_from, valid_to,"
        " status, memory_id, evidence_id, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (stable_id("edge", src, dst, rel), src, dst, rel, valid_from, valid_to,
         status, memory_id, "", updated_at or now_iso()))


def rebuild(conn: sqlite3.Connection) -> dict:
    """从台账 + 工具使用统计重建整张图（幂等，可随时重跑）。别名归一到 canonical。"""
    from .entity import canonical_map
    amap = canonical_map(conn)
    now = now_iso()
    conn.execute("DELETE FROM graph_edge")
    conn.execute("DELETE FROM graph_node")
    conn.execute(
        "INSERT OR IGNORE INTO graph_node(node_id, kind, name, attrs, updated_at)"
        " VALUES('user', 'person', 'user', '{}', ?)", (now,))
    for r in conn.execute(
            "SELECT * FROM memory WHERE status IN ('active','superseded')").fetchall():
        kind = PRED_KIND.get(r["predicate"], "fact")
        name = amap.get(r["value"], r["value"])
        nid = _node(conn, kind, clip(name, 80),
                    {"scope": r["scope"], "predicate": r["predicate"]}, now)
        _edge(conn, "user", nid, r["predicate"], valid_from=r["valid_from"],
              valid_to=r["valid_to"], status=r["status"],
              memory_id=r["memory_id"], updated_at=now)
        if r["scope"] and r["scope"] != "global":
            pname = amap.get(r["scope"], r["scope"])
            pid = _node(conn, "project", pname, {}, now)
            _edge(conn, "user", pid, "参与", valid_from=r["valid_from"],
                  valid_to=r["valid_to"], status=r["status"],
                  memory_id=r["memory_id"], updated_at=now)
    for t in conn.execute(
            "SELECT project, tool, SUM(uses) AS uses FROM tool_use_stat"
            " GROUP BY project, tool").fetchall():
        tid = _node(conn, "tool", t["tool"], {"projects": t["project"]}, now)
        _edge(conn, "user", tid, "使用", updated_at=now)
    conn.commit()
    return {"nodes": conn.execute("SELECT COUNT(*) FROM graph_node").fetchone()[0],
            "edges": conn.execute("SELECT COUNT(*) FROM graph_edge").fetchone()[0]}


def query(conn: sqlite3.Connection, *, node=None, rel=None, depth=1, limit=80) -> dict:
    sql = "SELECT * FROM graph_edge WHERE 1=1"
    params: list = []
    if rel:
        sql += " AND rel = ?"
        params.append(rel)
    if node:
        sql += (" AND (src IN (SELECT node_id FROM graph_node WHERE name=? OR node_id=?)"
                " OR dst IN (SELECT node_id FROM graph_node WHERE name=? OR node_id=?))")
        params += [node, node, node, node]
    sql += " LIMIT ?"
    params.append(limit)
    edges = [dict(r) for r in conn.execute(sql, params)]
    if not edges:
        return {"nodes": [], "edges": []}
    ids = {e["src"] for e in edges} | {e["dst"] for e in edges}
    frontier = set(ids)
    for _ in range(max(0, int(depth) - 1)):
        qmarks = ",".join("?" * len(frontier))
        more = [dict(r) for r in conn.execute(
            "SELECT * FROM graph_edge WHERE src IN (%s) OR dst IN (%s) LIMIT ?"
            % (qmarks, qmarks),
            list(frontier) + list(frontier) + [limit])]
        newly = ({e["src"] for e in more} | {e["dst"] for e in more}) - frontier
        if not newly:
            break
        frontier |= newly
        ids |= newly
    qmarks = ",".join("?" * len(ids))
    nodes = [dict(r) for r in conn.execute(
        "SELECT * FROM graph_node WHERE node_id IN (%s)" % qmarks, list(ids))]
    return {"nodes": nodes, "edges": edges}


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


def _to_drawio(nodes: list, edges: list) -> str:
    kinds: list = []
    for n in nodes:
        if n["kind"] not in kinds:
            kinds.append(n["kind"])
    col = {k: 40 + i * 240 for i, k in enumerate(kinds)}
    y: dict = {}
    cells = []
    for n in nodes:
        i = y.get(n["kind"], 0)
        y[n["kind"]] = i + 1
        fill = KIND_COLOR.get(n["kind"], "#eeeeee")
        if n["kind"] == "person":
            style = "ellipse;whiteSpace=wrap;html=1;fillColor=%s;" % fill
        else:
            style = "rounded=1;whiteSpace=wrap;html=1;fillColor=%s;" % fill
        cells.append(
            '<mxCell id="%s" value="%s" style="%s" vertex="1" parent="1">'
            '<mxGeometry x="%d" y="%d" width="200" height="60" as="geometry"/>'
            '</mxCell>'
            % (n["node_id"], xml_escape(clip(n["name"], 60)), style,
               col.get(n["kind"], 40), 40 + i * 80))
    for e in edges:
        cells.append(
            '<mxCell id="%s" value="%s" style="edgeStyle=orthogonalEdgeStyle;'
            'rounded=1;html=1;" edge="1" parent="1" source="%s" target="%s">'
            '<mxGeometry relative="1" as="geometry"/></mxCell>'
            % (e["edge_id"], xml_escape(e["rel"]), e["src"], e["dst"]))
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
