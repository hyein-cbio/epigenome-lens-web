"""Offline regressions for v3 JSON hits and GRCh38 miss previews (no VPS data)."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

@unittest.skipUnless(find_spec("numpy"), "NumPy is required for backend tests")
class CacheReaderTests(unittest.TestCase):
    def setUp(self):
        from epigenome_lens.query import QueryEngine

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        fasta = root / "ref.fa"
        fasta.write_bytes(b">chr1\n" + b"ACGTACGTACGT\n" * 3)
        (root / "ref.fa.fai").write_text("chr1\t36\t6\t12\t13\n")
        self.cache_dir = root / "cache"
        self.engine = QueryEngine(cohort_path=root / "absent.tsv", scores_path=root / "scores.tsv",
                                  cache_dir=self.cache_dir, fasta_path=fasta)

    def test_preview_uses_indexed_reference_without_writes(self):
        locus = self.engine.suggest("chr1:13")["locus"]
        self.assertEqual((locus["left_flank"], locus["ref"], locus["right_flank"]),
                         ("GTACGTACGT", "A", "CGTACGTACG"))
        self.assertEqual(self.engine.query_variant(query="chr1:13 C>T")["status"], "ref_mismatch")
        miss = self.engine.query_variant(query="chr1:13 A>T")
        self.assertEqual(miss["status"], "cache_miss")
        self.assertIs(miss["live_available"], False)
        self.assertEqual(miss["api_calls"], 0)
        self.assertFalse(self.cache_dir.exists())

    def test_expired_result_is_a_miss_and_is_not_deleted_by_api(self):
        from epigenome_lens.cache_lifecycle import RETENTION_NS

        key = "chr1_13_A_T"
        path = self.cache_dir / "variants" / key / "result.v3.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "status": "ok", "cache": {"cache_schema_version": 3},
            "variant": {"key": key, "chrom": "chr1", "pos": 13, "ref": "A", "alt": "T"},
            "cross_check": {"has_discrepancy": False},
        }), encoding="utf-8")
        self.assertEqual(self.engine.query_variant(query="chr1:13 A>T")["status"], "ok")
        old = time.time_ns() - RETENTION_NS - 1_000_000_000
        os.utime(path, ns=(old, old))
        self.assertEqual(self.engine.query_variant(query="chr1:13 A>T")["status"], "cache_miss")
        self.assertEqual(self.engine.status_summary()["server_cached_count"], 0)
        self.assertEqual(self.engine.suggest("chr1:13")["locus"]["cached_variants"], [])
        self.assertEqual(path.stat().st_mtime_ns, old)

    def test_cache_hit_is_condition_scoped_version_checked_and_read_only(self):
        key = "EFO_0001187__chr1_13_A_T"
        path = self.cache_dir / "variants" / key / "result.v3.json"
        path.parent.mkdir(parents=True)
        payload = {"status": "ok", "variant": {"key": key, "chrom": "chr1", "pos": 13,
                   "ref": "A", "alt": "T", "condition": "EFO:0001187"},
                   "cross_check": {"has_discrepancy": False},
                   "cache": {"cache_schema_version": 3, "rpc": {"attempts": 4}}}
        original = json.dumps(payload)
        path.write_text(original)
        hit = self.engine.query_variant(query="chr1:13 A>T", condition="HepG2")
        self.assertEqual(hit["cache"]["tier"], "server_cache")
        self.assertEqual(hit["cache"]["rpc"]["attempts"], 0)
        self.assertEqual(hit["cache"]["origin_rpc"]["attempts"], 4)
        self.assertEqual(path.read_text(), original)
        self.assertEqual(self.engine.status_summary()["server_cached_count"], 1)
        self.assertEqual(self.engine.query_variant(query="chr1:13 A>T")["status"], "cache_miss")
        payload["cache"]["cache_schema_version"] = 2
        path.write_text(json.dumps(payload))
        self.assertEqual(self.engine.query_variant(query="chr1:13 A>T", condition="HepG2")["status"], "cache_miss")
        self.assertEqual(self.engine.status_summary()["server_cached_count"], 0)

    def test_corrupt_json_and_symlink_cache_fail_closed_as_miss(self):
        key = "chr1_13_A_T"
        path = self.cache_dir / "variants" / key / "result.v3.json"
        path.parent.mkdir(parents=True)
        for bad_content in ("{truncated", "[]", json.dumps({"status": "ok", "cache": "not-a-dict"})):
            with self.subTest(bad_content=bad_content):
                path.write_text(bad_content, encoding="utf-8")
                self.assertEqual(self.engine.query_variant(query="chr1:13 A>T")["status"], "cache_miss")
                self.assertEqual(self.engine.status_summary()["server_cached_count"], 0)

        # Symlinked cache root is refused cleanly
        real_root = self.cache_dir.parent / "real_cache"
        real_file = real_root / "variants" / key / "result.v3.json"
        real_file.parent.mkdir(parents=True)
        real_file.write_text(json.dumps({
            "status": "ok", "cache": {"cache_schema_version": 3},
            "variant": {"key": key, "chrom": "chr1", "pos": 13, "ref": "A", "alt": "T"},
            "cross_check": {"has_discrepancy": False},
        }), encoding="utf-8")
        sym_cache = self.cache_dir.parent / "sym_cache"
        sym_cache.symlink_to(real_root, target_is_directory=True)
        from epigenome_lens.query import QueryEngine
        sym_engine = QueryEngine(cohort_path=self.engine.cohort_path, scores_path=self.engine.scores_path,
                                 cache_dir=sym_cache, fasta_path=self.engine.fasta_path)
        self.assertEqual(sym_engine.query_variant(query="chr1:13 A>T")["status"], "cache_miss")
        self.assertEqual(sym_engine.list_server_cache(), [])


class ReferenceReaderTests(unittest.TestCase):
    def test_reference_reader_handles_invalid_fai_truncation_and_cache_refresh(self):
        from epigenome_lens.reference import read_sequence

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        fasta = root / "custom.fa"
        fai = root / "custom.fa.fai"
        fasta.write_bytes(b">chr1\nACGTACGT\n")
        fai.write_text("chr1\t8\t6\t8\t9\n", encoding="utf-8")
        self.assertEqual(read_sequence(fasta, "chr1", 0, 4), "ACGT")

        # An in-place rewrite can change the offset without changing size or mtime.
        before = fai.stat()
        fasta.write_bytes(b">chr1 x\nTTTTAAAA\n")
        fai.write_text("chr1\t8\t8\t8\t9\n", encoding="utf-8")
        os.utime(fai, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = fai.stat()
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertEqual(read_sequence(fasta, "chr1", 0, 4), "TTTT")

        # Malformed .fai geometry (bases=0) raises ValueError instead of ZeroDivisionError
        fai.write_text("chr1\t8\t8\t0\t0\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid FASTA index geometry"):
            read_sequence(fasta, "chr1", 0, 4)

        # Truncated FASTA raises ValueError
        fai.write_text("chr1\t20\t8\t20\t21\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Truncated FASTA read"):
            read_sequence(fasta, "chr1", 0, 20)
