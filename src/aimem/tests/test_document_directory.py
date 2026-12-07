"""Local directory planning stays separate from the project memory database."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from aimem.document_directory import MANIFEST_NAME, apply, preview, worker


class DocumentDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "selected"
        self.root.mkdir()

    def write(self, name: str, body: str) -> None:
        (self.root / name).write_text(body, encoding="utf-8")

    def test_preview_apply_increment_and_removed_are_non_destructive(self):
        self.write("a.md", "First evidence line.\n")
        self.write("b.txt", "Another evidence line.\n")
        with patch("aimem.document_directory.parse_document", side_effect=AssertionError("preview must not parse")):
            first = preview(self.root)
        self.assertEqual([n for n, _ in first.additions], ["a.md", "b.txt"])
        self.assertFalse((self.root / MANIFEST_NAME).exists())
        applied = apply(first, self.root)
        self.assertTrue(applied["applied"])
        unchanged = preview(self.root)
        self.assertEqual(unchanged.unchanged, ("a.md", "b.txt"))
        with patch("aimem.document_directory.parse_document", side_effect=AssertionError("unchanged files must not parse")):
            self.assertEqual(preview(self.root).unchanged, ("a.md", "b.txt"))
            self.assertEqual(apply(unchanged, self.root)["processed"], [])
        self.write("a.md", "Revised evidence line.\n")
        (self.root / "b.txt").unlink()
        self.write("c.md", "New evidence line.\n")
        plan = preview(self.root)
        self.assertEqual([n for n, _ in plan.changed], ["a.md"])
        self.assertEqual([n for n, _ in plan.additions], ["c.md"])
        self.assertEqual(plan.removed, ("b.txt",))
        result = apply(plan, self.root)
        self.assertEqual(result["removed"], ["b.txt"])
        manifest = json.loads((self.root / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["files"]), {"a.md", "c.md"})
        self.assertFalse((self.root / "b.txt").exists())

    def test_failed_changed_file_keeps_old_hash_and_reports_retry(self):
        self.write("a.md", "Old valid text.\n")
        apply(preview(self.root), self.root)
        old = json.loads((self.root / MANIFEST_NAME).read_text(encoding="utf-8"))["files"]["a.md"]
        (self.root / "a.md").write_bytes(b"\xff")
        plan = preview(self.root)
        result = apply(plan, self.root)
        self.assertEqual(result["failures"][0]["name"], "a.md")
        current = json.loads((self.root / MANIFEST_NAME).read_text(encoding="utf-8"))["files"]["a.md"]
        self.assertEqual(current, old)

    def test_chat_worker_rejects_stale_confirmation(self):
        def invoke(value):
            stdout = io.BytesIO()
            with patch('sys.stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(value).encode()))),                     patch('sys.stdout', SimpleNamespace(buffer=stdout)), patch('sys.stderr', io.StringIO()):
                rc = worker(self.root)
            return rc, json.loads(stdout.getvalue()) if stdout.getvalue() else None

        self.write('a.md', 'Initial text')
        rc, proposed = invoke('preview')
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / MANIFEST_NAME).exists())
        self.write('a.md', 'Changed text')
        self.assertEqual(invoke('confirm ' + proposed['token']), (1, None))
        self.assertFalse((self.root / MANIFEST_NAME).exists())
        _, proposed = invoke('preview')
        rc, applied = invoke('confirm ' + proposed['token'])
        self.assertEqual(rc, 0)
        self.assertEqual(applied['processed'][0]['excerpts'][0], {'locator': 'line:1', 'quote': 'Changed text'})
        self.assertEqual(invoke('preview')[1]['unchanged'], ['a.md'])

    def test_stale_plan_is_rejected(self):
        self.write("a.md", "Initial.\n")
        plan = preview(self.root)
        self.write("a.md", "Changed after preview.\n")
        with self.assertRaisesRegex(ValueError, "changed after preview"):
            apply(plan, self.root)
        self.assertFalse((self.root / MANIFEST_NAME).exists())

    def test_linked_child_is_not_followed_and_bad_root_rejected(self):
        self.write("real.md", "Safe text.\n")
        link = self.root / "link.md"
        try:
            link.symlink_to(self.root / "real.md")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        # The enumerator ignores links; explicit analysis is never attempted on them.
        self.assertEqual([n for n, _ in preview(self.root).additions], ["real.md"])
        elsewhere = Path(self.temp.name) / "alias"
        try:
            elsewhere.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks unavailable")
        with self.assertRaises(ValueError):
            preview(elsewhere)
