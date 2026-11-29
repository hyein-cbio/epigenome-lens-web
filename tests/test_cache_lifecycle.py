"""Seven-day retention safeguards (temporary cache only; no NumPy needed)."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


@unittest.skipUnless(importlib.util.find_spec("epigenome_lens"), "backend package is required")
class CacheLifecycleTest(unittest.TestCase):
    def setUp(self):
        from epigenome_lens import cache_lifecycle

        self.policy = cache_lifecycle
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "cache"
        self.now = time.time_ns()
        self.cutoff = self.now - self.policy.RETENTION_NS

    def write(self, path, timestamp=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture", encoding="utf-8")
        modified = self.cutoff if timestamp is None else timestamp
        os.utime(path, ns=(modified, modified))
        return path

    def result(self, key, timestamp=None):
        return self.write(self.cache / "variants" / key / self.policy.RESULT_FILENAME, timestamp)

    def test_dry_run_exact_boundary_and_apply_are_idempotent(self):
        boundary = self.result("chr1_13_A_T")
        old = self.result("EFO_0001187_UBERON_0002107__chrX_9_G_A", self.cutoff - 1_000_000_000)
        fresh = self.result("chr1_14_C_G", self.cutoff + 1_000_000_000)
        expected = sorted(p.relative_to(self.cache) for p in (boundary, old))
        self.assertEqual(self.policy.prune_cache(self.cache, now_ns=self.now), expected)
        self.assertTrue(all(p.exists() for p in (boundary, old, fresh)))
        # Reading an expired result doesn't refresh the lifecycle clock.
        boundary.read_text(encoding="utf-8")
        self.assertEqual(self.policy.prune_cache(self.cache, now_ns=self.now, apply=True), expected)
        self.assertFalse(boundary.exists())
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(self.policy.prune_cache(self.cache, now_ns=self.now, apply=True), [])

    def test_never_follows_links_or_removes_unmanaged_artifacts(self):
        expired = self.result("chr1_13_A_T")
        preserved = [self.write(expired.parent / "result.v2.json"),
                     self.write(expired.parent / "ag2_raw" / "pair.json"),
                     self.result(".staging_chr1_13_A_T"),
                     self.write(self.cache / "rpc_memo/ag2/item/response.json"),
                     self.write(self.root / "data/cohort/scores.tsv"),
                     self.write(self.root / "outside" / self.policy.RESULT_FILENAME)]
        outside = preserved[-1]
        folder_link = self.cache / "variants" / "chr2_13_A_T"
        folder_link.symlink_to(outside.parent, target_is_directory=True)
        file_link = self.cache / "variants" / "chr3_13_A_T" / self.policy.RESULT_FILENAME
        file_link.parent.mkdir()
        file_link.symlink_to(outside)
        self.assertEqual(self.policy.prune_cache(self.cache, now_ns=self.now, apply=True),
                         [expired.relative_to(self.cache)])
        self.assertTrue(all(p.is_file() for p in preserved))
        self.assertTrue(folder_link.is_symlink())
        self.assertTrue(file_link.is_symlink())

    def test_a_missing_cache_is_empty_and_a_symlink_root_is_refused(self):
        self.assertEqual(self.policy.prune_cache(self.cache, now_ns=self.now, apply=True), [])
        target = self.root / "outside"
        path = self.write(target / "variants" / "chr1_13_A_T" / self.policy.RESULT_FILENAME)
        self.cache.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            self.policy.prune_cache(self.cache, now_ns=self.now, apply=True)
        self.assertTrue(path.is_file())

    def test_cli_requires_apply_to_delete(self):
        old = self.result("chr1_13_A_T", self.cutoff - 30_000_000_000)
        command = [sys.executable, "-B", "-m", "epigenome_lens.cache_lifecycle", "--cache-dir", str(self.cache)]
        preview = subprocess.run(command, capture_output=True, text=True, check=True)
        self.assertIn("would delete: 1 expired", preview.stdout)
        self.assertTrue(old.exists())
        applied = subprocess.run([*command, "--apply"], capture_output=True, text=True, check=True)
        self.assertIn("deleted: 1 expired", applied.stdout)
        self.assertFalse(old.exists())
