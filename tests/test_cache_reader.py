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
    def write_reference(self, data, index):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fasta = root / "custom.fa"
        fasta.write_bytes(data)
        fasta.with_suffix(".fa.fai").write_text(index, encoding="utf-8")
        return fasta

    def test_reference_reader_preserves_iupac_bases_and_lf_crlf_wrapping(self):
        from epigenome_lens.reference import read_sequence

        for newline in (b"\n", b"\r\n"):
            with self.subTest(newline=newline):
                header = b">chr1 description" + newline
                data = header + newline.join((b"acgtrys", b"wkmbdhv", b"n"))
                fasta = self.write_reference(data, f"chr1\t15\t{len(header)}\t7\t{7 + len(newline)}\n")
                self.assertEqual(read_sequence(fasta, "chr1", 0, 15), "ACGTRYSWKMBDHVN")
                self.assertEqual(read_sequence(fasta, "chr1", 5, 10), "YSWKM")
                self.assertEqual(read_sequence(fasta, "chr1", 14, 15), "N")

        fasta = self.write_reference(b">chr1\nACGT", "chr1\t4\t6\t4\t4\n")
        self.assertEqual(read_sequence(fasta, "chr1", 1, 4), "CGT")

        data = b">chr1\nACGT\n>chr2 description\nTGCA\n"
        index = f"chr1\t4\t6\t4\t5\nchr2\t4\t{data.index(b'TGCA')}\t4\t5\n"
        fasta = self.write_reference(data, index)
        self.assertEqual(read_sequence(fasta, "chr1", 0, 4), "ACGT")
        self.assertEqual(read_sequence(fasta, "chr2", 0, 4), "TGCA")

    def test_reference_reader_rejects_duplicates_and_offsets_outside_named_record_start(self):
        from epigenome_lens.reference import read_sequence

        data = b">chr1 ACGT\nACGT\nTGCA\n>chr2\nGGGG\nCCCC\n"
        good = "chr1\t8\t11\t4\t5\n"
        for index, error in (
                (good + good, "Duplicate FASTA index entry"),
                (good + "chr1\t8\t0\t4\t5\n", "Duplicate FASTA index entry"),
                ("chr1\t8\t0\t4\t5\n", "Invalid FASTA offset"),
                (f"chr1\t8\t{data.index(b'ACGT')}\t4\t5\n", "Invalid FASTA offset"),
                (f"chr1\t8\t{data.index(b'TGCA')}\t4\t5\n", "Invalid FASTA offset"),
                (f"chr1\t8\t{data.index(b'GGGG')}\t4\t5\n", "Invalid FASTA offset"),
        ):
            with self.subTest(index=index):
                fasta = self.write_reference(data, index)
                with self.assertRaisesRegex(ValueError, error):
                    read_sequence(fasta, "chr1", 0, 4)

        fasta = self.write_reference(b">chr1\n>chr2\nACGTA\n", "chr1\t10\t6\t5\t6\n")
        with self.assertRaisesRegex(ValueError, "Invalid FASTA offset"):
            read_sequence(fasta, "chr1", 5, 9)

    def test_reference_reader_rejects_overlapping_indexed_records(self):
        from epigenome_lens.reference import read_sequence

        data = b">chr1\nACGT\n>chr2 aaa\nTGCA\nCCCC\n"
        chr2_entry = f"chr2\t8\t{data.index(b'TGCA')}\t4\t5\n"
        fasta = self.write_reference(data, chr2_entry + "chr1\t4\t6\t4\t5\n")
        self.assertEqual(read_sequence(fasta, "chr1", 0, 4), "ACGT")
        self.assertEqual(read_sequence(fasta, "chr2", 0, 4), "TGCA")

        # The overlong chr1 span aligns with valid bases in chr2.
        fasta.with_suffix(".fa.fai").write_text(chr2_entry + "chr1\t20\t6\t4\t5\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Overlapping FASTA index entries"):
            read_sequence(fasta, "chr1", 12, 16)

    def test_reference_reader_rejects_bad_geometry_and_same_length_invalid_bases(self):
        from epigenome_lens.reference import read_sequence

        for length, bases, width, body, end, error in (
                (8, 4, 7, b"ACGT\nTGCA\n", 2, "Invalid FASTA index geometry"),
                (8, 4, 4, b"ACGT\nTGCA\n", 2, "Invalid FASTA index geometry"),
                (8, 4, 5, b"ACGT\r\nTGCA\r\n", 2, "Invalid FASTA line geometry"),
                (10, 5, 6, b"ACGT\r\nTGCA\r\n", 2, "Invalid FASTA line geometry"),
                (16, 4, 5, b"ACGT\nTGC\nAACGT\nTGCA\n", 16, "Invalid FASTA line geometry"),
                (8, 4, 5, b"ACGT\nTGCA\nACGT\n", 2, "Invalid FASTA line geometry"),
                (4, 4, 5, b"AC?T\n", 4, "Invalid FASTA sequence"),
                (4, 4, 5, b"AC T\n", 4, "Invalid FASTA sequence"),
                (4, 4, 5, b"AC\xffT\n", 4, "Invalid FASTA sequence"),
        ):
            with self.subTest(body=body, width=width):
                fasta = self.write_reference(b">chr1\n" + body, f"chr1\t{length}\t6\t{bases}\t{width}\n")
                with self.assertRaisesRegex(ValueError, error):
                    read_sequence(fasta, "chr1", 0, end)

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

        fai.write_text("chr1\t8\t0\t8\t9\n", encoding="utf-8")
        os.utime(fai, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, "Invalid FASTA offset"):
            read_sequence(fasta, "chr1", 0, 4)
        fai.write_text("chr1\t8\t8\t8\t9\n", encoding="utf-8")
        os.utime(fai, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(read_sequence(fasta, "chr1", 0, 4), "TTTT")

        # Malformed .fai geometry (bases=0) raises ValueError instead of ZeroDivisionError
        fai.write_text("chr1\t8\t8\t0\t0\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid FASTA index geometry"):
            read_sequence(fasta, "chr1", 0, 4)

        # Truncated FASTA raises ValueError
        fai.write_text("chr1\t20\t8\t20\t21\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Truncated FASTA read"):
            read_sequence(fasta, "chr1", 0, 20)
