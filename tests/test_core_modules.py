"""Direct unit tests for artifacts, cohort, and tracks core modules."""

import csv
import importlib.util
from pathlib import Path
import tempfile
import unittest

_HAS_DEPS = importlib.util.find_spec("epigenome_lens") is not None and importlib.util.find_spec("numpy") is not None


@unittest.skipUnless(_HAS_DEPS, "local backend and NumPy are required; see tests/README.md")
class ArtifactsCohortTracksTest(unittest.TestCase):
    def test_region_variant_and_tiles_validation(self):
        from epigenome_lens.artifacts import RegionVariant, pair_contract, validate_metadata, validate_tiles

        rv = RegionVariant(chrom="chr1", start=0, end=6000, pos=100, ref="A", alt="G")
        self.assertEqual(rv.cell_type, "K562")

        for kwargs in (
            {"chrom": "chrM", "start": 0, "end": 6000, "pos": 100, "ref": "A", "alt": "G"},
            {"chrom": "chr1", "start": 0, "end": 6000, "pos": 100, "ref": "A", "alt": "A"},
            {"chrom": "chr1", "start": 0, "end": 6000, "pos": 6001, "ref": "A", "alt": "G"},
            {"chrom": "chr1", "start": 0, "end": 2_000_000, "pos": 100, "ref": "A", "alt": "G"},
            {"chrom": "chr1", "start": 0, "end": 6000, "pos": True, "ref": "A", "alt": "G"},
            {"chrom": "chr1", "start": 0, "end": 6000, "pos": 100, "ref": "A", "alt": "G", "cell_type": "HepG2"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                RegionVariant(**kwargs)

        context = {"start": 0, "end": 16_384}
        good_tile = {"start": 0, "end": 6000, "requested_start": 0, "requested_end": 6000, "weight_bp": 6000}
        validate_tiles(rv, [good_tile], context)
        for bad_tiles in (
            [],
            [{**good_tile, "end": 5000}],
            [{**good_tile, "weight_bp": 5999}],
            [{**good_tile, "requested_end": 5000}],
            [{**good_tile, "start": 12000, "end": 18000, "requested_start": 0, "requested_end": 6000}],
        ):
            with self.subTest(bad_tiles=bad_tiles), self.assertRaises(ValueError):
                validate_tiles(rv, bad_tiles, context)

        # pair_contract & validate_metadata
        self.assertEqual(pair_contract({"schema": 1}), {"api_version": "v1", "condition": "EFO:0002067", "track_policy": "observed"})
        with self.assertRaises(ValueError):
            pair_contract({"schema": 1, "api_version": "v2"})
        with self.assertRaises(ValueError):
            pair_contract({"schema": 2, "api_version": "v2", "condition": "EFO:0002067", "track_policy": "invalid",
                           "sdk_version": "2.0.0", "model_version": "ALL_FOLDS"})
        with self.assertRaises(ValueError):
            validate_metadata([{"biosample_curie": "EFO:0002067", "imputation_mode": "bogus"}], "v2")

    def test_cohort_loader_validation_errors(self):
        from epigenome_lens.cohort import COHORT_FIELDS, SCORE_FIELDS, THRESHOLDS, load_cohort

        def write_tsv(path: Path, header, rows):
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t")
                writer.writerow(header)
                writer.writerows(rows)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cohort = root / "variants.tsv"
            scores = root / "scores.tsv"
            good_variant = ("rs123", "chr1", "100", "A", "G", "GENE1;GENE2", "Pathogenic", "2", "criteria", "99", "2026-01-01", "PhenoA|PhenoB")
            good_scores = [
                ("rs123_A_G", label, str(thresh), "0.1", "0.2", "0.1", str(0.1 >= thresh), str(0.2 >= thresh),
                 "0.1", "0.5", "0.4", str(0.1 >= thresh), str(0.5 >= thresh))
                for label, thresh in THRESHOLDS.items()
            ]
            write_tsv(cohort, COHORT_FIELDS, [good_variant])
            write_tsv(scores, SCORE_FIELDS, good_scores)
            loaded = load_cohort(cohort, scores)
            self.assertIn("rs123_A_G", loaded)
            self.assertTrue(loaded["rs123_A_G"]["discordant"])
            self.assertEqual(loaded["rs123_A_G"]["genes"], ["GENE1", "GENE2"])

            # Duplicate variant rejected
            write_tsv(cohort, COHORT_FIELDS, [good_variant, good_variant])
            with self.assertRaisesRegex(ValueError, "duplicate variant"):
                load_cohort(cohort, scores)

            # Threshold decision disagreement rejected
            write_tsv(cohort, COHORT_FIELDS, [good_variant])
            bad_scores = list(good_scores)
            bad_scores[0] = (
                "rs123_A_G", "screen_enhancer_overlap", str(THRESHOLDS["screen_enhancer_overlap"]),
                "0.1", "0.2", "0.1", "True", "True", "0.1", "0.5", "0.4", "False", "True",
            )
            write_tsv(scores, SCORE_FIELDS, bad_scores)
            with self.assertRaisesRegex(ValueError, "threshold decision disagrees"):
                load_cohort(cohort, scores)

            # Missing label rejected
            write_tsv(scores, SCORE_FIELDS, good_scores[:2])
            with self.assertRaisesRegex(ValueError, "missing labels"):
                load_cohort(cohort, scores)

    def test_tracks_bin_weighting_fine_atac_bounds_and_empty_assay(self):
        import numpy as np
        from epigenome_lens.tracks import _extract_tracks, _fine_atac, _variant_bin_means, effect

        # effect handles REF == 0 without division by zero
        self.assertEqual(effect(0.0, 0.5), (0.5, None))
        self.assertEqual(effect(2.0, 2.5), (0.5, 0.25))

        # Overlap-weighted 200 bp bin mean spanning two 128 bp bins:
        # bin [0, 128) contributes 128 bp of value 1.0, bin [128, 256) contributes 72 bp of value 3.0
        values = np.array([[1.0], [3.0]], dtype=np.float32)
        mean = _variant_bin_means(values, ctx_start=0, resolution=128, start=0, end=200)
        self.assertAlmostEqual(float(mean[0]), (128 * 1.0 + 72 * 3.0) / 200.0, places=5)

        # Out-of-coverage bin raises ValueError
        with self.assertRaises(ValueError):
            _variant_bin_means(values, ctx_start=0, resolution=128, start=200, end=400)

        # _fine_atac clamps cleanly at start and end of 16 kb context
        arr = np.arange(16_384, dtype=np.float32)
        near_start = _fine_atac(arr, arr + 1.0, ctx_start=0, pos=1)
        self.assertEqual((near_start["start"], near_start["end"], len(near_start["ref"])), (0, 1024, 256))
        near_end = _fine_atac(arr, arr + 1.0, ctx_start=0, pos=16_384)
        self.assertEqual((near_end["start"], near_end["end"], len(near_end["ref"])), (15_360, 16_384, 256))

        # _extract_tracks supports histone-only presets (empty ATAC metadata & 0-column array)
        manifest = {
            "schema": 2, "api_version": "v2", "condition": "EFO:0003042", "track_policy": "observed",
            "sdk_version": "2.0.0", "model_version": "ALL_FOLDS",
            "context": {"chrom": "chr1", "start": 0, "end": 16_384},
            "alleles": {"ref": {"histone": {"resolution": 128}, "atac": {"resolution": 1}}},
        }
        arrays = {
            "ref": {"histone": np.ones((128, 1), dtype=np.float32), "atac": np.empty((16_384, 0), dtype=np.float32)},
            "alt": {"histone": np.full((128, 1), 1.5, dtype=np.float32), "atac": np.empty((16_384, 0), dtype=np.float32)},
        }
        metadata = {
            "histone": [{"biosample_curie": "EFO:0003042", "histone_mark": "H3K27ac", "imputation_mode": "observed", "endedness": "single-ended"}],
            "atac": [],
        }
        bundle = _extract_tracks(manifest, arrays, metadata, pos=8001, condition="EFO:0003042")
        self.assertEqual(len(bundle["tracks"]), 1)
        self.assertIsNone(bundle["fine_atac"])
        self.assertEqual(bundle["tracks"][0]["mark"], "H3K27ac")
        self.assertAlmostEqual(bundle["tracks"][0]["bin_rel_pct"], 50.0, places=3)


if __name__ == "__main__":
    unittest.main()
