"""Display tracks and cross-checks derived from validated K562 cohort artifacts."""

import numpy as np

from .artifacts import K562, provenance
from .cohort import THRESHOLDS

CORE_MARKS = ("H3K27ac", "H3K4me3", "H3K4me1", "H3K27me3", "H3K36me3", "H3K9me3", "ATAC")
CORE_RANK = {mark: idx for idx, mark in enumerate(CORE_MARKS)}
BIN_BP = 200
FINE_HALF_BP = 512
FINE_BIN_BP = 4
DISCREPANCY_REL_CUTOFF = 0.01


def channel_key(kind, row):
    condition = row.get("ontology_curie", row.get("biosample_curie"))
    if condition != K562:
        raise ValueError("unexpected biosample")
    protocol = row.get("endedness", "").replace("-ended", "")
    fields = (kind, row.get("histone_mark", "") if kind == "histone" else "ATAC",
              row.get("Assay title", ""), row.get("data_source", ""), protocol,
              row.get("strand", ""), row.get("genetically_modified", "").lower(), condition)
    if not fields[1] or not all(fields[2:6]):
        raise ValueError("incomplete channel matching metadata")
    return fields


def observed_map(kind, metadata, api):
    result = {}
    for index, row in enumerate(metadata):
        if api == "v2" and row.get("imputation_mode") != "observed":
            continue
        key = channel_key(kind, row)
        if key in result:
            raise ValueError("ambiguous observed channel match")
        result[key] = index
    return result


def effect(ref, alt):
    delta = alt - ref
    return delta, delta / ref if ref > 0 else None


def _round_list(arr: np.ndarray, decimals: int = 5) -> list[float]:
    return [round(float(x), decimals) for x in arr]


def _variant_bin_means(values, ctx_start, resolution, start, end):
    """Mean signal in the 200 bp variant bin, weighted by overlap in base pairs."""
    if not ctx_start <= start < end <= ctx_start + len(values) * resolution:
        raise ValueError("variant bin outside source coverage")
    first = (start - ctx_start) // resolution
    last = (end - ctx_start + resolution - 1) // resolution
    left = ctx_start + np.arange(first, last) * resolution
    weights = np.minimum(end, left + resolution) - np.maximum(start, left)
    return (values[first:last].astype(np.float64) * weights[:, None]).sum(axis=0) / (end - start)


def _coarse_bins(values, count):
    step = max(1, len(values) // count)
    return values[:count * step].reshape(count, step).mean(axis=1)


def _fine_atac(ref, alt, ctx_start, pos):
    offset = pos - 1 - ctx_start
    end = min(len(ref), max(0, offset - FINE_HALF_BP) + 2 * FINE_HALF_BP)
    start = max(0, end - 2 * FINE_HALF_BP)
    end -= (end - start) % FINE_BIN_BP
    if end == start:
        return None
    rf, af = (v[start:end].reshape(-1, FINE_BIN_BP).mean(axis=1) for v in (ref, alt))
    return {"start": ctx_start + start, "end": ctx_start + end, "resolution_bp": FINE_BIN_BP,
            "ref": _round_list(rf, 4), "alt": _round_list(af, 4), "delta": _round_list(af - rf, 4)}


def _extract_tracks(raw_manifest: dict, arrays: dict, metadata: dict, pos: int, *, condition=K562) -> dict:
    ctx = raw_manifest["context"]
    ctx_start, ctx_end = int(ctx["start"]), int(ctx["end"])
    bin_start = ((pos - 1) // BIN_BP) * BIN_BP
    bin_end = bin_start + BIN_BP

    tracks = []
    h_res = int(raw_manifest["alleles"]["ref"]["histone"]["resolution"])
    n_coarse = arrays["ref"]["histone"].shape[0]

    fine_atac = None
    for kind in ("histone", "atac"):
        if not metadata[kind]:
            continue
        resolution = raw_manifest["alleles"]["ref"][kind]["resolution"]
        ref, alt = (np.asarray(arrays[a][kind], dtype=np.float32) for a in ("ref", "alt"))
        ref_means, alt_means = (_variant_bin_means(v, ctx_start, resolution, bin_start, bin_end) for v in (ref, alt))
        for idx, row in enumerate(metadata[kind]):
            mark = row.get("histone_mark", f"mark_{idx}") if kind == "histone" else "ATAC"
            imp = row.get("imputation_mode", "unknown")
            ended = row.get("endedness", "").replace("-ended", "")
            r_vec, a_vec = ref[:, idx], alt[:, idx]
            if kind == "atac":
                if fine_atac is None and imp == "observed":
                    fine_atac = _fine_atac(r_vec, a_vec, ctx_start, pos)
                r_vec, a_vec = (_coarse_bins(v, n_coarse) for v in (r_vec, a_vec))
            d_vec = a_vec - r_vec
            bin_ref, bin_alt = float(ref_means[idx]), float(alt_means[idx])
            bin_delta, rel = effect(bin_ref, bin_alt)
            peak_idx = int(np.argmax(np.abs(d_vec)))
            tracks.append({
                "id": f"{kind}:{mark}:{imp}:{ended}:{idx}",
                "kind": kind,
                "mark": mark,
                "assay": row.get("Assay title", "ATAC-seq" if kind == "atac" else "Histone ChIP-seq"),
                "imputation_mode": imp,
                "endedness": ended,
                "core": mark in CORE_RANK,
                "resolution_bp": int(h_res),
                "bin_ref": round(bin_ref, 6),
                "bin_alt": round(bin_alt, 6),
                "bin_delta": round(bin_delta, 6),
                "bin_rel_pct": round(rel * 100.0, 3) if rel is not None else None,
                "bin_rel_ge_1pct": bool(abs(rel) >= DISCREPANCY_REL_CUTOFF) if rel is not None else None,
                "peak_delta": round(float(d_vec[peak_idx]), 6),
                "peak_pos": int(ctx_start + peak_idx * h_res + h_res // 2),
                "max_signal": round(float(max(np.max(r_vec), np.max(a_vec), 1e-6)), 6),
                "ref": _round_list(r_vec, 4),
                "alt": _round_list(a_vec, 4),
                "delta": _round_list(d_vec, 4),
            })

    # Sort observed core tracks first, then observed others, then imputed core, then imputed others
    def sort_key(t):
        core_rank = CORE_RANK.get(t["mark"], 99)
        imp_rank = 0 if t["imputation_mode"] == "observed" else 1
        return (imp_rank, core_rank, t["mark"], t["endedness"])

    tracks.sort(key=sort_key)

    return {
        "context": {"chrom": ctx["chrom"], "start": ctx_start, "end": ctx_end},
        "variant_bin": {"start": bin_start, "end": bin_end},
        "bin_bp": int(h_res),
        "n_bins": int(n_coarse),
        "tracks": tracks,
        "fine_atac": fine_atac,
        "provenance": provenance(raw_manifest, expected_condition=condition),
    }


def _evaluate_discrepancy(
    scores_ag2: dict,
    scores_ag1: dict,
    raw_ag2: dict,
    arrays_ag2: dict,
    meta_ag2: dict,
    raw_ag1: dict,
    arrays_ag1: dict,
    meta_ag1: dict,
    pos: int,
) -> tuple[dict, list[dict]]:
    """Compute K562 threshold-call discrepancy (when K562 MLP applies) and shared observed track direction discrepancy."""
    diverging_labels = []
    for label in THRESHOLDS:
        s2, s1 = scores_ag2[label], scores_ag1[label]
        ref_diff = s2["ref_positive"] != s1["ref_positive"]
        alt_diff = s2["alt_positive"] != s1["alt_positive"]
        if ref_diff or alt_diff:
            diverging_labels.append({
                "label": label,
                "threshold": THRESHOLDS[label],
                "ref_disagree": ref_diff,
                "alt_disagree": alt_diff,
                "ag2_ref": s2["ref"],
                "ag2_alt": s2["alt"],
                "ag2_delta": s2["delta"],
                "ag1_ref": s1["ref"],
                "ag1_alt": s1["alt"],
                "ag1_delta": s1["delta"],
            })

    ctx_start = int(raw_ag2["context"]["start"])
    bin_start = ((pos - 1) // BIN_BP) * BIN_BP
    bin_end = bin_start + BIN_BP

    diverging_tracks = []
    ag1_comparison_tracks = []
    shared_observed_channels = 0
    n_coarse = arrays_ag2["ref"]["histone"].shape[0]
    for kind in ("histone", "atac"):
        map2 = observed_map(kind, meta_ag2[kind], "v2")
        map1 = observed_map(kind, meta_ag1[kind], "v1")
        if set(map1) != set(map2):
            raise ValueError(f"shared observed {kind} assay/target/protocol sets differ")
        if len({key[1] for key in map1}) != len(map1):
            raise ValueError(f"multiple observed {kind} protocols per target cannot be pooled")
        shared_keys = sorted(map1)
        if not shared_keys:
            continue
        res2 = int(raw_ag2["alleles"]["ref"][kind]["resolution"])
        res1 = int(raw_ag1["alleles"]["ref"][kind]["resolution"])
        if res2 != res1:
            raise ValueError(f"cannot compare unequal native {kind} resolutions: {res1} vs {res2}")

        arr2_ref = np.asarray(arrays_ag2["ref"][kind], dtype=np.float32)
        arr2_alt = np.asarray(arrays_ag2["alt"][kind], dtype=np.float32)
        arr1_ref = np.asarray(arrays_ag1["ref"][kind], dtype=np.float32)
        arr1_alt = np.asarray(arrays_ag1["alt"][kind], dtype=np.float32)
        means2_ref = _variant_bin_means(arr2_ref, ctx_start, res2, bin_start, bin_end)
        means2_alt = _variant_bin_means(arr2_alt, ctx_start, res2, bin_start, bin_end)
        means1_ref = _variant_bin_means(arr1_ref, ctx_start, res1, bin_start, bin_end)
        means1_alt = _variant_bin_means(arr1_alt, ctx_start, res1, bin_start, bin_end)

        for key in shared_keys:
            shared_observed_channels += 1
            i2, i1 = map2[key], map1[key]
            mark = key[1]
            r2, a2 = float(means2_ref[i2]), float(means2_alt[i2])
            r1, a1 = float(means1_ref[i1]), float(means1_alt[i1])
            d2, rel2 = effect(r2, a2)
            d1, rel1 = effect(r1, a1)
            opposite = bool(
                rel1 is not None
                and rel2 is not None
                and abs(rel1) >= DISCREPANCY_REL_CUTOFF
                and abs(rel2) >= DISCREPANCY_REL_CUTOFF
                and np.sign(rel1) != np.sign(rel2)
            )
            if opposite:
                diverging_tracks.append({
                    "kind": kind,
                    "mark": mark,
                    "ag2_bin_ref": round(r2, 6),
                    "ag2_bin_alt": round(a2, 6),
                    "ag2_bin_delta": round(d2, 6),
                    "ag2_rel_pct": round(rel2 * 100.0, 3),
                    "ag1_bin_ref": round(r1, 6),
                    "ag1_bin_alt": round(a1, 6),
                    "ag1_bin_delta": round(d1, 6),
                    "ag1_rel_pct": round(rel1 * 100.0, 3),
                })

            r1_c, a1_c = arr1_ref[:, i1], arr1_alt[:, i1]
            r2_c, a2_c = arr2_ref[:, i2], arr2_alt[:, i2]
            if kind == "atac":
                r1_c, a1_c, r2_c, a2_c = (_coarse_bins(v, n_coarse) for v in (r1_c, a1_c, r2_c, a2_c))
            ag1_comparison_tracks.append({
                "kind": kind,
                "mark": mark,
                "opposite_ge1pct": opposite,
                "ag2_rel_pct": round(rel2 * 100.0, 3) if rel2 is not None else None,
                "ag1_rel_pct": round(rel1 * 100.0, 3) if rel1 is not None else None,
                "ag2_delta": _round_list(a2_c - r2_c, 4),
                "ag1_delta": _round_list(a1_c - r1_c, 4),
                "ag1_ref": _round_list(r1_c, 4),
                "ag1_alt": _round_list(a1_c, 4),
            })

    has_thresh = len(diverging_labels) > 0
    has_track = len(diverging_tracks) > 0
    has_discrepancy = has_thresh or has_track

    reasons = []
    if has_thresh:
        reasons.append(f"{len(diverging_labels)} chromatin threshold call(s) differ")
    if has_track:
        marks_str = ", ".join(t["mark"] for t in diverging_tracks[:4])
        if len(diverging_tracks) > 4:
            marks_str += f" (+{len(diverging_tracks) - 4})"
        reasons.append(f"opposite ≥1% perturbation direction on {marks_str}")

    if not shared_observed_channels:
        summary = f"AG1 has no shared observed histone/ATAC channels for K562 ({K562}); showing AG2 tracks only."
    elif has_discrepancy:
        summary = "Discrepancy detected: " + "; ".join(reasons) + "."
    else:
        summary = "AG1 cross-check agrees with AG2 on all 3 frozen chromatin threshold calls and observed track perturbation directions."

    cross_check = {
        "ag1_checked": True,
        "ag1_supported": shared_observed_channels > 0,
        "shared_observed_channels": shared_observed_channels,
        "has_discrepancy": has_discrepancy,
        "threshold_discrepancy": has_thresh,
        "track_discrepancy": has_track,
        "diverging_labels": diverging_labels,
        "diverging_tracks": diverging_tracks,
        "summary": summary,
    }
    return cross_check, ag1_comparison_tracks


def summarize_perturbations(tracks):
    top = sorted(tracks["tracks"], key=lambda t: abs(t["bin_delta"]), reverse=True)[:12]
    return [
        {k: t[k] for k in ("id", "mark", "kind", "imputation_mode", "bin_ref", "bin_alt",
                           "bin_delta", "bin_rel_pct", "bin_rel_ge_1pct", "peak_delta")}
        for t in top
    ]


def cohort_payload(variant, seq_context, scores, pair_ag2, pair_ag1, cache_meta):
    """Build the same v3 graph payload as a precomputed JSON hit."""
    raw_ag2, arrays_ag2, meta_ag2 = pair_ag2
    raw_ag1, arrays_ag1, meta_ag1 = pair_ag1
    scores_ag2, scores_ag1 = scores["ag2"], scores["ag1"]
    pos = variant["pos"]
    ag2_tracks = _extract_tracks(raw_ag2, arrays_ag2, meta_ag2, pos)
    cross_check, ag1_comparison_tracks = _evaluate_discrepancy(
        scores_ag2, scores_ag1, raw_ag2, arrays_ag2, meta_ag2, raw_ag1, arrays_ag1, meta_ag1, pos,
    )

    return {
        "status": "ok",
        "variant": variant,
        "condition": {"curie": K562, "label": "K562", "mlp_applicable": True},
        "sequence_context": seq_context,
        "thresholds": THRESHOLDS,
        "cache": cache_meta,
        "ag2": {
            "scores": scores_ag2,
            "tracks_bundle": ag2_tracks,
            "top_perturbed": summarize_perturbations(ag2_tracks),
        },
        "cross_check": cross_check,
        # Strictly include AG1 ONLY when AG2 and AG1 disagree!
        "ag1": (
            {
                "scores": scores_ag1,
                "provenance": provenance(raw_ag1),
                "comparison_tracks": sorted(
                    ag1_comparison_tracks,
                    key=lambda t: (
                        0 if t["opposite_ge1pct"] else 1,
                        -abs((t["ag2_rel_pct"] or 0.0) - (t["ag1_rel_pct"] or 0.0)),
                    ),
                ),
            }
            if cross_check["has_discrepancy"]
            else None
        ),
    }
