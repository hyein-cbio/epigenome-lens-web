"""Exercise the local HTTP API with generated data and no external services."""

from contextlib import redirect_stderr
import csv
import hashlib
import importlib.util
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from api_http import assert_json, post_json, request


# Synthetic records, not copies of deployed artifacts.
EXAMPLES = (("rs990000001", 8001, False), ("rs990000002", 8201, True))
K562 = "EFO:0002067"
CONTEXT_BP = 16_384
THRESHOLDS = {
    "screen_enhancer_overlap": 0.15,
    "screen_promoter_overlap": 0.39999999999999997,
    "rechip_bivalent_overlap": 0.35,
}


def write_tsv(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(header)
        writer.writerows(rows)


def write_pair(np, directory, *, pos, ag2, opposite):
    directory.mkdir(parents=True)
    manifest = {
        "schema": 2 if ag2 else 1,
        "api_version": "v2" if ag2 else "v1",
        "condition": K562, "track_policy": "observed", "sdk_version": "synthetic", "model_version": "synthetic",
        "source": "two_predict_sequence_calls",
        "request": {"chrom": "chr1", "start": 6000, "end": 12000, "pos": pos, "ref": "A", "alt": "C"},
        "context": {"chrom": "chr1", "start": 0, "end": CONTEXT_BP},
        "tiles": [{"start": 6000, "end": 12000, "requested_start": 6000, "requested_end": 12000, "weight_bp": 6000}],
        "alleles": {"ref": {}, "alt": {}}, "files": {},
    }
    for kind, resolution, assay in (("histone", 128, "Histone ChIP-seq"), ("atac", 1, "ATAC-seq")):
        fields = ("biosample_curie" if ag2 else "ontology_curie", "histone_mark", "Assay title",
                  "data_source", "endedness", "strand", "imputation_mode")
        meta = f"{kind}.tsv"
        write_tsv(directory / meta, fields, [(K562, "H3K27ac", assay, "fixture", "single-ended", ".", "observed")])
        for allele in ("ref", "alt"):
            signal = 1.0
            if allele == "alt" and kind == "histone":
                signal = 0.5 if opposite and not ag2 else 1.5
            values = f"{allele}_{kind}.npy"
            array = np.full((CONTEXT_BP // resolution, 1), signal, dtype=np.float32)
            np.save(directory / values, array, allow_pickle=False)
            manifest["alleles"][allele][kind] = {
                "values": values, "metadata": meta, "shape": list(array.shape), "resolution": resolution,
            }
    manifest["files"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in directory.iterdir()}
    (directory / "pair.json").write_text(json.dumps(manifest), encoding="utf-8")


def create_fixtures(np, root):
    fasta = root / "synthetic.fa"
    sequence = "ACGT" * (CONTEXT_BP // 4)
    fasta.write_bytes((">chr1\n" + "\n".join(sequence[i : i + 80] for i in range(0, len(sequence), 80)) + "\n").encode())
    fasta.with_suffix(".fa.fai").write_text(f"chr1\t{len(sequence)}\t6\t80\t81\n", encoding="utf-8")
    cohort, scores, ag2_campaign, ag1_run = (root / name for name in ("variants.tsv", "scores.tsv", "ag2", "ag1"))
    write_tsv(cohort, ("rsid", "chrom", "pos", "ref", "alt", "gene", "clinical_significance", "stars",
                       "review_status", "clinvar_variation_id", "last_evaluated", "phenotypes"),
              [(rsid, "chr1", pos, "A", "C", "EXAMPLE", "fixture", 0, "fixture", 1, "", "not provided")
               for rsid, pos, _ in EXAMPLES])
    calls = (0, 0, 0, "False", "False")
    write_tsv(scores, ("case", "label", "frozen_threshold", "v1_ref", "v1_alt", "ag1_delta", "v1_ref_positive",
                       "v1_alt_positive", "v2_ref", "v2_alt", "ag2_delta", "v2_ref_positive", "v2_alt_positive"),
              [(f"{rsid}_A_C", label, threshold, *calls, *calls)
               for rsid, _, _ in EXAMPLES for label, threshold in THRESHOLDS.items()])
    for rsid, pos, opposite in EXAMPLES:
        case = f"jobs/{rsid}_A_C"
        write_pair(np, ag2_campaign / case / "raw", pos=pos, ag2=True, opposite=opposite)
        (ag2_campaign / case / "complete.json").write_text(json.dumps({"raw": f"{case}/raw"}), encoding="utf-8")
        write_pair(np, ag1_run / case / "attempt_001/raw", pos=pos, ag2=False, opposite=opposite)
    return dict(cohort_path=cohort, scores_path=scores, ag2_campaign=ag2_campaign,
                ag1_run=ag1_run, fasta_path=fasta, cache_dir=root / "cache")


class QueryServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if importlib.util.find_spec("epigenome_lens") is None:
            raise unittest.SkipTest("local backend source is not present in this checkout")
        if importlib.util.find_spec("numpy") is None:
            raise unittest.SkipTest("NumPy is required for local backend tests; see tests/README.md")
        import numpy as np
        from epigenome_lens.query_server import QueryEngine, make_handler, make_http_server

        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        fixtures = create_fixtures(np, root)
        for pos, version in ((9001, 3), (9201, 2)):
            key = f"chr1_{pos}_A_C"
            path = fixtures["cache_dir"] / "variants" / key / "result.v3.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "status": "ok", "cache": {"cache_schema_version": version, "api_calls": 4},
                "variant": {"key": key, "chrom": "chr1", "pos": pos, "ref": "A", "alt": "C"},
                "cross_check": {"has_discrepancy": False},
            }), encoding="utf-8")

        cls.engine = QueryEngine(**fixtures)
        server = cls.enterClassContext(make_http_server("127.0.0.1", 0, make_handler(cls.engine)))
        cls.base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(server.shutdown)

    def query(self, query, **options):
        return post_json(self.base, "/api/query", {"query": query, "allow_live": False, "async_mode": False, **options})

    def test_status_and_suggest(self):
        status = assert_json(self, request(self.base, "GET", "/api/status"))
        self.assertIs(status["live_available"], False)
        self.assertIs(status["fasta_available"], True)
        self.assertEqual(status["cohort_variants"], 2)
        self.assertEqual(status["server_cached_count"], 1)
        suggestions = assert_json(self, request(self.base, "GET", "/api/suggest?q=rs99000000"))
        self.assertCountEqual([entry["rsid"] for entry in suggestions["variants"]], [rsid for rsid, _, _ in EXAMPLES])

    def test_raw_cohort_graphs_include_ag1_only_on_discrepancy(self):
        for rsid, pos, opposite in EXAMPLES:
            with self.subTest(rsid=rsid):
                result = assert_json(self, self.query(rsid))
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["variant"]["rsid"], rsid)
                self.assertEqual(result["sequence_context"]["pos"], pos)
                self.assertEqual(result["cache"]["tier"], "cohort_cache")
                self.assertEqual(result["cache"]["api_calls"], 0)
                tracks = result["ag2"]["tracks_bundle"]["tracks"]
                self.assertEqual({track["mark"] for track in tracks}, {"ATAC", "H3K27ac"})
                self.assertTrue(all(track["ref"] and len(track["ref"]) == len(track["alt"]) for track in tracks))
                self.assertIs(result["cross_check"]["has_discrepancy"], opposite)
                if opposite:
                    track = next(t for t in result["ag1"]["comparison_tracks"] if t["mark"] == "H3K27ac")
                    self.assertIs(track["opposite_ge1pct"], True)
                    self.assertLess(track["ag1_rel_pct"], 0)
                    self.assertGreater(track["ag2_rel_pct"], 0)
                else:
                    self.assertIsNone(result["ag1"])

    def test_current_cache_is_served_without_rpc_but_wrong_schema_is_ignored(self):
        endpoint = "/api/query?" + urlencode({"chrom": "chr1", "pos": 9001, "ref": "A", "alt": "C"})
        hit = assert_json(self, request(self.base, "GET", endpoint))
        self.assertEqual(hit["cache"]["tier"], "server_cache")
        self.assertIs(hit["cache"]["cache_hit"], True)
        self.assertEqual(hit["cache"]["api_calls"], 0)
        miss = assert_json(self, self.query("chr1:9201 A>C"))
        self.assertEqual(miss["status"], "cache_miss")
        self.assertIs(miss["live_available"], False)

    def test_fasta_lookup_and_ref_mismatch(self):
        locus = assert_json(self, self.query("chr1:80"))["locus"]
        self.assertEqual((locus["ref"], locus["right_flank"]), ("T", "ACGTACGTAC"))
        mismatch = assert_json(self, self.query("chr1:80 A>C"))
        self.assertEqual(mismatch["status"], "ref_mismatch")
        self.assertEqual(mismatch["api_calls"], 0)

    def test_missing_reference_path_is_logged_but_not_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            fasta = Path(directory) / "reference.fa"
            index = fasta.with_suffix(".fa.fai")
            for missing in (fasta, index):
                if missing == index:
                    fasta.write_text(">chr1\nACGT\n", encoding="utf-8")
                with self.subTest(missing=missing.name), patch.object(self.engine, "fasta_path", fasta):
                    for method, path in (("GET", "/api/query?q=chr1%3A1"),
                                         ("GET", "/api/suggest?q=chr1%3A1"),
                                         ("POST", "/api/query")):
                        with self.subTest(method=method, path=path), redirect_stderr(StringIO()) as log:
                            response = self.query("chr1:1") if method == "POST" else request(self.base, method, path)
                            data = assert_json(self, response, expected=503)
                            self.assertEqual(data, {"status": "error", "message": "Reference data is unavailable."})
                            self.assertIn(str(missing), log.getvalue())

    def test_live_cache_miss_is_refused(self):
        # Isolated server only. No key, network access or real variant is used.
        refused = assert_json(self, self.query("chr1:9201 A>C", allow_live=True), expected=503)
        self.assertEqual(refused["status"], "error")

    def test_invalid_requests_and_non_api_routes_are_rejected(self):
        for headers in ({"Host": "external.invalid"}, {"Origin": "https://external.invalid"}):
            with self.subTest(headers=headers):
                assert_json(self, request(self.base, "GET", "/api/status", headers=headers), expected=403)
        for body, content_type, code in ((b"{", "application/json", 400), (b"[]", "application/json", 400),
                                         (b"{}", "text/plain", 415)):
            with self.subTest(body=body, content_type=content_type):
                assert_json(self, request(self.base, "POST", "/api/query", body=body,
                                         headers={"Content-Type": content_type}), expected=code)
        for path in ("/", "/api/queue"):
            with self.subTest(path=path):
                self.assertEqual(request(self.base, "GET", path)[0], 404)
