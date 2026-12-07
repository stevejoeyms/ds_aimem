"""Read-only extraction of explicit technical relations from the user archive.

These are corpus-specific, precision-first rules, not a general language parser.
An edge records what archived evidence asserts, not a separately verified fact.
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator


# Native chat adapters only. Generic imports may label unclassified documents
# as user speech; llm:* rows are derived evidence.
_CHAT_SOURCES = (
    "claude_code", "codex", "dsh", "kiro", "qoder", "qoder_cn", "vscode_copilot",
)

# The archive flattens line breaks. Abstain rather than trying to recover quote
# or transcript boundaries from text with signs of attribution or markup.
_UNSAFE_CONTEXT = re.compile(
    r"[?？\x22\x27“”‘’「」『』\x60<>]|\b(?:assistant|system|tool|user|ai|bot|chatgpt)\s*[:：]|"
    r"\b(?:according to|said|wrote|suggested|repl(?:y|ied)|quoted?|quotation|"
    r"examples?|hypothetical|mock(?:up)?|propos(?:al|ed)|would|could|might|if|not|never)\b|"
    r"助手|机器人|别人|他人|上面说|你[^。！？]{0,12}(?:说|写|回复)|转述|转发|引用|摘录|原文|方案|"
    r"假设|示例|如果|比如|例如|计划|提议|建议|打算|尚未|并非|不是|不包含|没有|未安装|未实现|不存在",
    re.IGNORECASE,
)

# All prose clauses must match affirmative patterns; don't silently drop
# adjacent conditional, negated, reported, or historical clauses.
_RULES = (
    (r"aimem\s*(?:当前|目前|现在)?\s*(?:用|使用|采用)\s*SQLite(?:\s*(?:存储|保存|作为)\s*(?:事实)?台账)?"
     r"|aimem\s+(?:(?:currently|now)\s+)?uses\s+SQLite(?:\s+(?:for|as)\s+(?:its|the)\s+ledger)?",
     ("project", "aimem", "database", "SQLite", "uses")),
    (r"aimem\s*(?:当前|目前|现在)?\s*(?:用|使用|采用)\s*FTS5\s*(?:(?:做|进行)?\s*(?:全文|关键词)?检索)?"
     r"|aimem\s+(?:(?:currently|now)\s+)?uses\s+FTS5(?:\s+for\s+(?:full-text|keyword)\s+search)?",
     ("project", "aimem", "technology", "FTS5", "uses")),
    (r"FTS5\s*是\s*SQLite\s*的\s*全文(?:搜索|检索)\s*(?:扩展|模块)"
     r"|FTS5\s+is\s+(?:an?\s+)?SQLite\s+full-text\s+search\s+(?:extension|module)",
     ("technology", "FTS5", "database", "SQLite", "extension_of")),
)
_RULES = tuple((re.compile(pattern, re.IGNORECASE), edge) for pattern, edge in _RULES)
_CLAUSE_END = re.compile(r"[。；;！]+|\.(?=\s|$)")

# Explicit annotated directory inventory. Require the whole tree through its
# last branch and remove parent directories rather than exposing a user path.
_TREE = re.compile(
    r"(?:^|(?<=[。！.!])\s+)"
    r"(?:[A-Z]:[\\/](?:[\w .@-]+[\\/])*|~[\\/])?"
    r"(?P<package>\.[a-z0-9_-]*embed[a-z0-9_-]*)[\\/]?\s*←\s*"
    r"(?:通用插件(?:[，,]\s*总共\s*~?\s*[0-9]+\s*MB)?|local embedding package)\s+"
    r"(?P<children>[├└]──\s+.*)\Z",
    re.IGNORECASE,
)
_BRANCH = re.compile(r"([├└])──\s+")
_EXECUTABLE = re.compile(
    r"bin[\\/]([a-z0-9_-]+\.exe)\s*←\s*"
    r"(llama\.cpp)\s*CPU\s*版(?:\s*[（(]\+\s*运行库[）)])?",
    re.IGNORECASE,
)
_MODEL = re.compile(
    r"models[\\/]([a-z0-9_.-]+\.gguf)\s*←\s*"
    r"(?:[0-9]+\s*MB\s*量化)?模型\s*[（(]\s*([1-9][0-9]{0,4})\s*维\s*[）)]",
    re.IGNORECASE,
)
_SCRIPT = re.compile(r"([a-z0-9_-]+\.ps1)\s*←\s*一键启动", re.IGNORECASE)

_Edge = tuple[str, str, str, str, str]


def _inventory_edges(text: str) -> list[_Edge]:
    tree = _TREE.search(text)
    if not tree:
        return []
    # Only allow a stand-alone inventory or one following the observed kind of
    # request to investigate/use the local service. Never turn the request
    # itself into an assertion about aimem.
    prefix = text[:tree.start()].rstrip()
    if prefix and not re.search(r"(?:然后|想|请)用本地的?\s*embedding\s*服务", prefix, re.I):
        return []
    _, *parts = _BRANCH.split(tree["children"])
    branches, items = parts[::2], parts[1::2]
    if not branches or branches != ["├"] * (len(items) - 1) + ["└"]:
        return []
    edges = []
    seen_files = set()
    for item in items:
        item = item.strip()
        if match := _MODEL.fullmatch(item):
            name, dims = match.groups()
            kind = "model"
            attribute = (kind, name, "dimension", dims, "has_dimension")
        elif match := _EXECUTABLE.fullmatch(item):
            name, upstream = match.groups()
            kind = "tool"
            attribute = (kind, name, "tool", upstream, "variant_of")
        elif match := _SCRIPT.fullmatch(item):
            name = match[1]
            kind = "tool"
            attribute = None
        else:
            return []
        if name.casefold() in seen_files:
            return []
        seen_files.add(name.casefold())
        edges.append(("package", tree["package"], kind, name, "contains"))
        if attribute:
            edges.append(attribute)
    return edges


def _edges(excerpt: str | None) -> list[_Edge]:
    if not excerpt or _UNSAFE_CONTEXT.search(excerpt) or excerpt.rstrip().endswith(("…", "...")):
        return []
    text = " ".join(excerpt.split())
    if edges := _inventory_edges(text):
        return edges
    edges = []
    for clause in filter(None, (part.strip() for part in _CLAUSE_END.split(text))):
        for pattern, edge in _RULES:
            if pattern.fullmatch(clause):
                edges.append(edge)
                break
        else:
            return []
    return edges


# Precision-first grammar for explicit requests, not arbitrary PRD mentions.
_PRD_FILE = (r'[A-Z]:[\\/][^"<>\x60]+?[\\/]智能体PRD模板_'
             r'(?P<version>v[0-9]+(?:\.[0-9]+){1,3})(?:_(?P<stage>DRAFT|FINAL))?\.md')
_PRD_DRAFT = re.compile(
    r'(?:请)?基于这个\s*prd\s*标准[:：]\s*' + _PRD_FILE
    + r'\s*(?:去|请)?帮我\s*draft\s*一份\s*(?P<topic>[\u4e00-\u9fff]{2,24})模型\s*prd(?:吧)?。'
      r'(?:以intj高维的角度，第一性原理，深度思考，执行，闭环。)?', re.I)
_PRD_BRIEF = re.compile(
    r'我现在要写一个prd，请你结合几个skill，分别对此内容进行浏览，综合下需要问我什么问题。\s*'
    r'1\.\s*最终我要输出类似这么一个模板下的PRD[:：]\s*"' + _PRD_FILE
    + r'"\s*2\.\s*可以以这个skill的方式，参考着来生成，对我进行提问题[:：]"[^"<>\x60]+"\s*'
      r'3\.\s*/create-prd\s*也可以用这个skill，来统一问我问题\s*'
      r'4\.\s*目前这个已经进入到开发了，其中你可以直接看下这部分里面的模型部分内容，本次只需要关注模型的内容。\s*'
      r'5\.\s*BRD是如下，整体要做的就是提供一个(?P<topic>[\u4e00-\u9fff]{2,24})的模型服务能力[:：]\s*\x60{3}\s',
    re.I,
)


def _prd_request_edges(excerpt: str | None) -> list[_Edge]:
    text = ' '.join((excerpt or '').split())
    match = _PRD_DRAFT.fullmatch(text) or _PRD_BRIEF.match(text)
    if not match or _UNSAFE_CONTEXT.search(match['topic']):
        return []
    # The second grammar binds the request before the fence, not from its body.
    family = '智能体 PRD 模板'
    version = f"{family} {match['version'].lower()}"
    if match['stage']:
        version += ' ' + match['stage'].upper()
    return [('prd', match['topic'] + '模型 PRD', 'prd_template_version', version, 'requested_template'),
            ('prd_template_version', version, 'prd_template', family, 'version_of')]


# A bounded grammar for an explicit one-table Spark SQL request. This records
# the requested usage, not physical schema, execution success or lineage.
_SQL_REQUEST = re.compile(
    r'帮我写一个\s*spark\s*sql\s*脚本[，,]\s*看某个字段是否包含如下关键词[:：]\s*'
    r'(?P<table>[a-z_][a-z_0-9]*(?:\.[a-z_][a-z_0-9]*){1,2})\s*'
    r'(?P<filters>[a-z_][a-z_0-9]*\s*(?:>=|<=|=|>|<)\s*\x27[a-z_0-9-]+\x27'
    r'(?:\s+and\s*[a-z_][a-z_0-9]*\s*(?:>=|<=|=|>|<)\s*\x27[a-z_0-9-]+\x27){0,7})\s*'
    r'字段是这两个\s*(?P<first>[a-z_][a-z_0-9]*)\s+(?P<second>[a-z_][a-z_0-9]*)\s*'
    r'任一匹配上就行(?:[，,][^。！？?<>\x60\x22]*)?。(?:\s*[一二三四五六七八九年月日号\s]+)?', re.I,
)


def _sql_request_edges(excerpt: str | None, evidence_id: str) -> list[_Edge]:
    match = _SQL_REQUEST.fullmatch(' '.join((excerpt or '').split()))
    if not match or match['first'].casefold() == match['second'].casefold():
        return []
    table = match['table'].lower()
    label = f'{table} · Spark SQL 关键词查询请求 [{evidence_id}]'
    return [('sql_case', label, 'sql_table', table, 'requested_query_target'),
            *[('sql_case', label, 'sql_column', f'{table}.{match[k].lower()}', 'requested_match_field')
              for k in ('first', 'second')]]


def iter_evidence_relations(conn: sqlite3.Connection, *, after_rowid: int = 0,
                            business_relations: bool = False) -> Iterator[dict[str, str]]:
    """Yield explicit typed edges in evidence-ID order, one ID per assertion.

    Business request grammars are controlled via business_relations. An append-only consumer may supply an
    exclusive rowid watermark from the same database; do not reuse it after a
    restore or table rewrite. No checkpoint, schema, ledger, model or external
    files are consulted or updated. Cross-evidence dedup and user-defined
    entity aliases are left to the graph caller.
    """
    slots = ",".join("?" for _ in _CHAT_SOURCES)
    for evidence_id, excerpt in conn.execute(
        "SELECT evidence_id, excerpt FROM evidence "
        "WHERE rowid > ? AND kind = 'session_message' AND speaker = 'user' "
        f"AND source_type IN ({slots}) ORDER BY evidence_id",
        (after_rowid, *_CHAT_SOURCES),
    ):
        yield from evidence_relations(evidence_id, excerpt, business_relations=business_relations)


def evidence_relations(evidence_id, excerpt, *, business_relations=False):
    edges = _edges(excerpt)
    if business_relations:
        edges += _prd_request_edges(excerpt) + _sql_request_edges(excerpt, evidence_id)
    for src_kind, src, dst_kind, dst, rel in dict.fromkeys(edges):
        yield {"src_kind": src_kind, "src": src, "dst_kind": dst_kind,
               "dst": dst, "rel": rel, "evidence_id": evidence_id}
