"""Local JSON bridge for a dedicated synthetic owner-recall fixture, not an MCP tool.

The caller owns peer and turn authorization. This module never opens the fixture
for a prompt without recognized historical intent and never uses default config.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys
from contextlib import closing

from .retrieval import MAX_QUERY, recall_evidence

FIXTURE_NAME = "owner-recall-synthetic.sqlite3"
FIXTURE_SOURCE = "aimem-owner-lab:synthetic"
_HISTORY = re.compile(r"上次|之前.{0,12}(?:定|说|确认)|当时.{0,12}(?:定|说|确认)|what did we (?:decide|agree)", re.I)
_ANCHOR = re.compile(r"(?<![A-Za-z0-9_-])[A-Z][A-Z0-9_-]{1,31}(?![A-Za-z0-9_-])")


def lookup(fixture: Path, prompt: str) -> dict:
    """Look up an explicitly named lab topic after detecting historical intent."""
    if len(prompt) > MAX_QUERY or not _HISTORY.search(prompt):
        return {"queried": False, "citations": []}
    anchors = list(dict.fromkeys(_ANCHOR.findall(prompt)))
    if not anchors:
        return {"queried": False, "citations": []}
    path = fixture.resolve(strict=True)
    if path.name != FIXTURE_NAME:
        raise ValueError("Expected a dedicated synthetic recall fixture")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        report = recall_evidence(conn, " ".join(anchors), historical_intent=True,
                                 source_type="dsh", source_id=FIXTURE_SOURCE, limit=3,
                                 session_messages_only=True)
    citations = [{"locator": row["locator"][:140], "excerpt": row["excerpt"][:600]}
                 for row in report["results"] if row["locator"] and row["excerpt"]]
    return {"queried": True, "citations": citations}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        prompt = json.loads(sys.stdin.buffer.read(4097))
        if not isinstance(prompt, str):
            raise ValueError("Expected a JSON string prompt")
        result = lookup(args.fixture, prompt)
    except (OSError, ValueError, sqlite3.Error):
        # Do not surface data, query or workstation paths in process diagnostics.
        print("Synthetic owner recall lookup failed", file=sys.stderr)
        return 1
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
