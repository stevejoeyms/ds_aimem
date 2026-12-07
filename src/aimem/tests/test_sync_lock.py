"""Sync entry points do not overlap maintenance on a shared database."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from aimem.sync_lock import sync_lock


class SyncLockTest(unittest.TestCase):
    def test_cli_busy_is_not_a_write_and_failed_holder_releases_lock(self):
        with tempfile.TemporaryDirectory() as scratch:
            db = Path(scratch) / "memory.db"
            src = Path(__file__).resolve().parents[2]
            env = {**os.environ, "AIMEM_HOME": scratch, "PYTHONPATH": str(src)}
            cli = [sys.executable, "-B", "-c",
                   "from aimem.cli import main; raise SystemExit(main(['sync']))"]
            with self.assertRaisesRegex(ValueError, "test failure"):
                with sync_lock(db):
                    result = subprocess.run(cli, env=env, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 75, result.stderr)
                    self.assertFalse(db.exists())
                    raise ValueError("test failure")
            result = subprocess.run([sys.executable, "-B", "-c",
                "import sys; from aimem.sync_lock import sync_lock; "
                "exec('with sync_lock(sys.argv[1]): pass')", str(db)],
                env=env, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
