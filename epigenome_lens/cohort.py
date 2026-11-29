"""Read the variant metadata and frozen AG1/AG2 scores used by cohort search."""

import csv
import math
from pathlib import Path
import re

DEFAULT_COHORT = Path("data/experiments/clinvar_k562_10000/cohort/variants.tsv")
DEFAULT_SCORES = Path("data/alphagenome_v2/downstream/ag1_ag2_10000_offline/inference/scores.tsv")
# GRCh38 primary chromosomes used by this cohort, with 1-based inclusive bounds.
CHROM_LENGTHS = dict(zip(
    [f"chr{i}" for i in range(1, 23)] + ["chrX", "chrY"],
    [248956422, 242193529, 198295559, 190214555, 181538259, 170805979, 159345973,
     145138636, 138394717, 133797422, 135086622, 133275309, 114364328, 107043718,
     101991189, 90338345, 83257441, 80373285, 58617616, 64444167, 46709983,
     50818468, 156040895, 57227415], strict=True,
))
THRESHOLDS = {
    "screen_enhancer_overlap": 0.15,
    "screen_promoter_overlap": 0.39999999999999997,
    "rechip_bivalent_overlap": 0.35,
}
COHORT_FIELDS = (
    "rsid", "chrom", "pos", "ref", "alt", "gene", "clinical_significance", "stars",
    "review_status", "clinvar_variation_id", "last_evaluated", "phenotypes",
)
SCORE_GROUPS = (
    ("v1_ref", "v1_alt", "ag1_delta", "v1_ref_positive", "v1_alt_positive"),
    ("v2_ref", "v2_alt", "ag2_delta", "v2_ref_positive", "v2_alt_positive"),
)
SCORE_FIELDS = ("case", "label", "frozen_threshold", *(key for group in SCORE_GROUPS for key in group))


def _read_tsv(path, required):
    with path.open(encoding="utf-8", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        fields = rows.fieldnames or []
        if len(set(fields)) != len(fields) or not set(required).issubset(fields):
            raise ValueError(f"{path}: missing required columns or duplicate headers")
        for row in rows:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path}:{rows.line_num}: wrong number of columns")
            yield {key: row[key] for key in required}


def _load_variants(path):
    variants = {}
    for row in _read_tsv(path, COHORT_FIELDS):
        rsid, chrom, ref, alt = (row[key] for key in ("rsid", "chrom", "ref", "alt"))
        case = f"{rsid}_{ref}_{alt}"  # Case directory name in the raw artifact manifests.
        if (not re.fullmatch(r"rs[1-9][0-9]*", rsid)
                or not re.fullmatch(r"[1-9][0-9]*", row["pos"])
                or not 1 <= int(row["pos"]) <= CHROM_LENGTHS.get(chrom, 0)
                or ref not in {"A", "C", "G", "T"} or alt not in {"A", "C", "G", "T"}
                or ref == alt or not re.fullmatch(r"[1-9][0-9]*", row["clinvar_variation_id"])
                or row["stars"] not in {"0", "1", "2", "3", "4"}):
            raise ValueError(f"{path}: invalid cohort metadata for {case}")
        if case in variants:
            raise ValueError(f"{path}: duplicate variant {case}")
        variants[case] = {
            **row, "pos": int(row["pos"]), "stars": int(row["stars"]),
            "genes": [gene.strip() for gene in row["gene"].split(";") if gene.strip() not in {"", "-"}],
            "phenotypes": [name.strip() for name in re.split(r"[|;]", row["phenotypes"]) if name.strip()],
            "scores": {},
        }
        del variants[case]["gene"]
    return variants


def _score(row, keys, threshold):
    ref_key, alt_key, delta_key, ref_state_key, alt_state_key = keys
    ref, alt, delta = (float(row[key]) for key in (ref_key, alt_key, delta_key))
    # The producer subtracts in the score dtype (float32 in the preserved run).
    if not (0 <= ref <= 1 and 0 <= alt <= 1 and math.isclose(delta, alt - ref, rel_tol=1e-7)):
        raise ValueError("invalid REF, ALT, or ALT−REF")
    ref_positive, alt_positive = ref >= threshold, alt >= threshold
    if row[ref_state_key] != str(ref_positive) or row[alt_state_key] != str(alt_positive):
        raise ValueError("saved threshold decision disagrees with the frozen threshold")
    return {"ref": ref, "alt": alt, "delta": delta,
            "ref_positive": ref_positive, "alt_positive": alt_positive}


def _load_scores(path, variants):
    for row in _read_tsv(path, SCORE_FIELDS):
        case, label = row["case"], row["label"]
        if case not in variants or label not in THRESHOLDS:
            raise ValueError(f"{path}: unknown variant or label: {case} / {label}")
        scores = variants[case]["scores"]
        if label in scores:
            raise ValueError(f"{path}: duplicate score: {case} / {label}")
        threshold = THRESHOLDS[label]
        try:
            if float(row["frozen_threshold"]) != threshold:
                raise ValueError("unexpected frozen threshold")
            ag1, ag2 = (_score(row, group, threshold) for group in SCORE_GROUPS)
        except ValueError as exc:
            raise ValueError(f"{path}: {case} / {label}: {exc}") from exc
        scores[label] = {"ag1": ag1, "ag2": ag2}

    for case, variant in variants.items():
        scores = variant["scores"]
        if missing := THRESHOLDS.keys() - scores.keys():
            raise ValueError(f"{path}: missing labels for {case}: {', '.join(sorted(missing))}")
        variant["discordant"] = any(
            models["ag1"][key] != models["ag2"][key]
            for models in scores.values() for key in ("ref_positive", "alt_positive")
        )


def load_cohort(cohort, scores):
    """Read and validate the paired TSVs used by the query index."""
    variants = _load_variants(cohort)
    _load_scores(scores, variants)
    return variants
