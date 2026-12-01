"""Cache-only query resolution for the public API."""

from __future__ import annotations

from bisect import bisect_left
import json
import os
from pathlib import Path
import re

from .artifacts import K562, load_raw_pair
from .cache_lifecycle import DERIVED_CACHE_VERSION, RESULT_FILENAME, VARIANT_KEY, is_expired
from .cohort import CHROM_LENGTHS, DEFAULT_COHORT, DEFAULT_SCORES, THRESHOLDS, load_cohort
from .reference import read_sequence
from .tracks import cohort_payload

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FASTA = Path("data/reference/hg38/hg38.chr25.fa")
DEFAULT_AG2_CAMPAIGN = ROOT / "data/alphagenome_v2/campaigns/ag1_manifest_10000_20261113T104100Z"
DEFAULT_AG1_RUN = ROOT / "data/experiments/clinvar_k562_10000/run_v1"
DEFAULT_CACHE_DIR = ROOT / "data/query_server_cache"

CELL_TYPE_PRESETS = (
    {"curie": "EFO:0002067", "label": "K562", "description": "Chronic myeloid leukemia (10k cohort + frozen MLP)", "mlp_supported": True},
    {"curie": "EFO:0001187", "label": "HepG2", "description": "Hepatocellular carcinoma (liver)", "mlp_supported": False},
    {"curie": "EFO:0002784", "label": "GM12878", "description": "B-lymphoblastoid cell line", "mlp_supported": False},
    {"curie": "EFO:0003042", "label": "H1-hESC", "description": "Human embryonic stem cell", "mlp_supported": False},
    {"curie": "EFO:0001086", "label": "A549", "description": "Lung adenocarcinoma", "mlp_supported": False},
    {"curie": "EFO:0002791", "label": "HeLa-S3", "description": "Cervical carcinoma", "mlp_supported": False},
    {"curie": "EFO:0001196", "label": "IMR-90", "description": "Fetal lung fibroblast", "mlp_supported": False},
    {"curie": "EFO:0001203", "label": "MCF-7", "description": "Breast adenocarcinoma", "mlp_supported": False},
    {"curie": "EFO:0002824", "label": "HCT116", "description": "Colorectal carcinoma", "mlp_supported": False},
)
PRESET_BY_CURIE = {p["curie"]: p for p in CELL_TYPE_PRESETS}
PRESET_BY_LABEL = {p["label"].upper(): p["curie"] for p in CELL_TYPE_PRESETS}

SNV_PATTERNS = (
    re.compile(r"^(?:grch38\s+)?(?:chr)?([1-9][0-9]*|[xy])\s*:\s*([1-9][0-9,]*)\s+([acgt])\s*(?:>|/|->|→)\s*([acgt])$", re.I),
    re.compile(r"^(?:chr)?([1-9][0-9]*|[xy])\s*[-:_]\s*([1-9][0-9,]*)\s*[-:_]\s*([acgt])\s*[-:_>/]\s*([acgt])$", re.I),
)
LOCUS_PATTERN = re.compile(r"^(?:grch38\s+)?(?:chr)?([1-9][0-9]*|[xy])\s*:\s*([1-9][0-9,]*)$", re.I)

def parse_snv_text(text: str) -> dict | None:
    raw = text.strip()
    for pat in SNV_PATTERNS:
        m = pat.fullmatch(raw)
        if not m:
            continue
        chrom = f"chr{m.group(1).upper()}"
        pos = int(m.group(2).replace(",", ""))
        ref = m.group(3).upper()
        alt = m.group(4).upper()
        if chrom not in CHROM_LENGTHS or not (1 <= pos <= CHROM_LENGTHS[chrom]) or ref == alt:
            return None
        return {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt}
    return None


def parse_locus_text(text: str) -> dict | None:
    m = LOCUS_PATTERN.fullmatch(text.strip())
    if not m:
        return None
    chrom = f"chr{m.group(1).upper()}"
    pos = int(m.group(2).replace(",", ""))
    if chrom not in CHROM_LENGTHS or not (1 <= pos <= CHROM_LENGTHS[chrom]):
        return None
    return {"chrom": chrom, "pos": pos}


def canonical_key(chrom: str, pos: int, ref: str, alt: str) -> str:
    return f"{chrom}_{pos}_{ref}_{alt}"


def normalize_condition(condition: str | None) -> str:
    if condition is None or not str(condition).strip():
        return K562
    raw = str(condition).strip()
    if raw.upper() in PRESET_BY_LABEL:
        return PRESET_BY_LABEL[raw.upper()]
    if not re.fullmatch(r"[A-Z]+:[A-Za-z0-9]+(?:_[A-Z]+:[A-Za-z0-9]+)*", raw):
        raise ValueError("a canonical reference condition CURIE is required")
    return raw


def condition_label(curie: str) -> str:
    preset = PRESET_BY_CURIE.get(curie)
    return preset["label"] if preset else curie


def condition_cache_key(chrom: str, pos: int, ref: str, alt: str, condition: str = K562) -> str:
    base = canonical_key(chrom, pos, ref, alt)
    if condition == K562:
        return base
    return f"{condition.replace(':', '_')}__{base}"


def _empty_api_rpc() -> dict:
    return {"attempts": 0, "succeeded": 0, "retries": 0, "failed": 0, "cache_hits": 0}


def _empty_rpc_stats() -> dict:
    return {
        "attempts": 0,
        "succeeded": 0,
        "retries": 0,
        "failed": 0,
        "cache_hits": 0,
        "by_api": {"ag2": _empty_api_rpc(), "ag1": _empty_api_rpc()},
    }


class ReferenceUnavailable(RuntimeError):
    """Operator-facing details for missing, unreadable, or invalid reference data."""


class QueryEngine:
    """Read-only cohort index, derived JSON cache, and GRCh38 reference lookup."""

    def __init__(
        self,
        *,
        cohort_path: Path = ROOT / DEFAULT_COHORT,
        scores_path: Path = ROOT / DEFAULT_SCORES,
        ag2_campaign: Path = DEFAULT_AG2_CAMPAIGN,
        ag1_run: Path = DEFAULT_AG1_RUN,
        cache_dir: Path = DEFAULT_CACHE_DIR,
        fasta_path: Path = ROOT / DEFAULT_FASTA,
    ):
        self.cohort_path = Path(cohort_path)
        self.scores_path = Path(scores_path)
        self.ag2_campaign = Path(ag2_campaign)
        self.ag1_run = Path(ag1_run)
        self.variants_cache_dir = Path(cache_dir) / "variants"
        self.fasta_path = Path(fasta_path)

        # Tier-1 pre-collected cohort index
        self.by_key: dict[str, dict] = {}
        self.by_rsid: dict[str, list[dict]] = {}
        self._sorted_rsids: list[str] = []
        self.by_gene: dict[str, list[dict]] = {}
        self.by_locus: dict[tuple[str, int], list[dict]] = {}
        self.cohort_scores: dict[str, dict] = {}
        self.gene_index: list[dict] = []

        self._load_cohort_index()

    def _load_cohort_index(self) -> None:
        if not self.cohort_path.is_file() or not self.scores_path.is_file():
            return
        variants = load_cohort(self.cohort_path, self.scores_path)
        for case, variant in variants.items():
            chrom, pos, ref, alt = (variant[k] for k in ("chrom", "pos", "ref", "alt"))
            rsid, genes = variant["rsid"], variant["genes"]
            key = canonical_key(chrom, pos, ref, alt)
            phenotypes = [
                name for name in variant["phenotypes"]
                if name.lower() not in {"not specified", "not provided", "see cases"}
            ]
            rec = {
                "case": case,
                "key": key,
                "rsid": rsid,
                "chrom": chrom,
                "pos": pos,
                "ref": ref,
                "alt": alt,
                "genes": genes,
                "clinvar": {
                    "clinical_significance": variant["clinical_significance"],
                    "stars": variant["stars"],
                    "review_status": variant["review_status"],
                    "clinvar_variation_id": variant["clinvar_variation_id"],
                    "last_evaluated": variant["last_evaluated"],
                    "phenotypes": list(dict.fromkeys(phenotypes)),
                },
                "threshold_discordant": variant["discordant"],
            }
            self.by_key[key] = rec
            self.by_rsid.setdefault(rsid.upper(), []).append(rec)
            self.by_locus.setdefault((chrom, pos), []).append(rec)
            for gene in genes:
                self.by_gene.setdefault(gene.upper(), []).append(rec)
            self.cohort_scores[case] = {
                model: {label: scores[model] for label, scores in variant["scores"].items()}
                for model in ("ag2", "ag1")
            }

        self._sorted_rsids = sorted(self.by_rsid)
        self.gene_index = sorted(
            [
                {
                    "gene": next((sym for sym in recs[0]["genes"] if sym.upper() == g), g),
                    "upper": g,
                    "count": len(recs),
                    "discordant": sum(1 for r in recs if r["threshold_discordant"]),
                }
                for g, recs in self.by_gene.items()
            ],
            key=lambda x: (-x["count"], x["upper"]),
        )

    def _try_load_cached_variant(self, key: str) -> dict | None:
        if not VARIANT_KEY.fullmatch(key):
            return None
        path = self.variants_cache_dir / key / RESULT_FILENAME
        if (self.variants_cache_dir.parent.is_symlink() or self.variants_cache_dir.is_symlink()
                or path.parent.is_symlink() or path.is_symlink() or not path.is_file()):
            return None
        try:
            with path.open(encoding="utf-8") as handle:
                if is_expired(os.fstat(handle.fileno())):
                    return None
                cached = json.load(handle)
        except (FileNotFoundError, OSError, ValueError):
            # The maintenance process may remove the entry between stat and open,
            # or an incomplete/corrupt cache file may be unreadable.
            return None
        if not isinstance(cached, dict):
            return None
        cache = cached.get("cache")
        if not isinstance(cache, dict) or cache.get("cache_schema_version") != DERIVED_CACHE_VERSION:
            return None
        if "rpc" in cache:
            cache.setdefault("origin_rpc", cache["rpc"])
        cache.update(tier="server_cache", api_calls=0, cache_hit=True, rpc=_empty_rpc_stats())
        return cached

    def list_server_cache(self) -> list[dict]:
        if (self.variants_cache_dir.parent.is_symlink() or self.variants_cache_dir.is_symlink()
                or not self.variants_cache_dir.is_dir()):
            return []
        items = []
        for path in self.variants_cache_dir.glob(f"*/{RESULT_FILENAME}"):
            try:
                payload = self._try_load_cached_variant(path.parent.name)
                if payload is None:
                    continue
                v, cache = payload["variant"], payload["cache"]
                cond = v.get("condition") or K562
                items.append((path.stat().st_mtime, {
                    **{k: v[k] for k in ("key", "chrom", "pos", "ref", "alt")},
                    "condition": cond, "condition_label": v.get("condition_label") or condition_label(cond),
                    "rsid": v.get("rsid"), "genes": v.get("genes", []),
                    "cached_at": cache.get("cached_at"), "origin": cache.get("origin", "live_query"),
                    "cache_schema_version": DERIVED_CACHE_VERSION,
                    "has_discrepancy": payload["cross_check"]["has_discrepancy"],
                }))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
        return [entry for _, entry in sorted(items, key=lambda item: item[0], reverse=True)]

    def refbase_lookup(self, chrom: str, pos: int) -> dict:
        if chrom not in CHROM_LENGTHS or not (1 <= pos <= CHROM_LENGTHS[chrom]):
            raise ValueError(f"Invalid GRCh38 coordinate: {chrom}:{pos}")
        left_start = max(0, pos - 1 - 10)
        right_end = min(CHROM_LENGTHS[chrom], pos + 10)
        try:
            if not self.fasta_path.is_file():
                raise ReferenceUnavailable(f"Reference FASTA unavailable: {self.fasta_path}")
            seq = read_sequence(self.fasta_path, chrom, left_start, right_end)
        except (OSError, ValueError) as exc:
            raise ReferenceUnavailable(f"Cannot read reference FASTA or index for {self.fasta_path}: {exc}") from exc
        ref_idx = (pos - 1) - left_start
        ref_base = seq[ref_idx]
        left_flank = seq[:ref_idx]
        right_flank = seq[ref_idx + 1:]

        cached_at_locus = []
        for rec in self.by_locus.get((chrom, pos), []):
            cached_at_locus.append({
                "chrom": rec["chrom"], "pos": rec["pos"], "ref": rec["ref"], "alt": rec["alt"],
                "rsid": rec["rsid"], "genes": rec["genes"], "tier": "cohort_cache",
            })
        for alt in ("A", "C", "G", "T"):
            if alt == ref_base:
                continue
            key = canonical_key(chrom, pos, ref_base, alt)
            if not any(c["alt"] == alt for c in cached_at_locus) and self._try_load_cached_variant(key) is not None:
                cached_at_locus.append({
                    "chrom": chrom, "pos": pos, "ref": ref_base, "alt": alt,
                    "rsid": None, "genes": [], "tier": "server_cache",
                })

        return {
            "chrom": chrom,
            "pos": pos,
            "ref": ref_base,
            "left_flank": left_flank,
            "right_flank": right_flank,
            "alt_options": [b for b in ("A", "C", "G", "T") if b != ref_base],
            "cached_variants": cached_at_locus,
        }

    def suggest(self, query: str) -> dict:
        raw = query.strip()
        if not raw:
            return {"genes": [], "variants": [], "locus": None}

        # Check if user typed a bare GRCh38 coordinate -> return instant refbase lookup!
        loc = parse_locus_text(raw)
        if loc is not None:
            try:
                ref_info = self.refbase_lookup(loc["chrom"], loc["pos"])
                return {"genes": [], "variants": [], "locus": ref_info}
            except ReferenceUnavailable:
                raise
            except Exception:
                return {"genes": [], "variants": [], "locus": None}

        upper = raw.upper()
        variants = []
        if upper.startswith("RS"):
            idx = bisect_left(self._sorted_rsids, upper)
            for rsid in self._sorted_rsids[idx:]:
                if not rsid.startswith(upper):
                    break
                for r in self.by_rsid[rsid]:
                    variants.append({
                        "key": r["key"], "rsid": r["rsid"], "genes": r["genes"],
                        "chrom": r["chrom"], "pos": r["pos"], "ref": r["ref"], "alt": r["alt"],
                        "discordant": r["threshold_discordant"], "tier": "cohort_cache",
                    })
                    if len(variants) >= 10:
                        break
                if len(variants) >= 10:
                    break
            return {"genes": [], "variants": variants, "locus": None}

        starts = [g for g in self.gene_index if g["upper"].startswith(upper)][:8]
        if len(starts) < 8:
            seen = {g["upper"] for g in starts}
            starts.extend([g for g in self.gene_index if upper in g["upper"] and g["upper"] not in seen][: 8 - len(starts)])
        return {"genes": starts, "variants": variants, "locus": None}

    def search_gene(self, gene: str) -> list[dict]:
        recs = self.by_gene.get(gene.strip().upper(), [])
        return [
            {
                "key": r["key"],
                "rsid": r["rsid"],
                "chrom": r["chrom"],
                "pos": r["pos"],
                "ref": r["ref"],
                "alt": r["alt"],
                "genes": r["genes"],
                "threshold_discordant": r["threshold_discordant"],
                "stars": r["clinvar"]["stars"],
            }
            for r in recs
        ]

    def _resolve_cohort_raw_dirs(self, case: str) -> tuple[Path, Path]:
        c2_path = self.ag2_campaign / "jobs" / case / "complete.json"
        if not c2_path.is_file():
            raise FileNotFoundError(f"Missing AG2 campaign artifact for {case}")
        c2 = json.loads(c2_path.read_text(encoding="utf-8"))
        p2 = self.ag2_campaign / c2["raw"]
        p1 = self.ag1_run / "jobs" / case / "attempt_001/raw"
        if not (p1 / "pair.json").is_file():
            attempts = sorted((self.ag1_run / "jobs" / case).glob("attempt_*/raw"))
            if not attempts:
                raise FileNotFoundError(f"Missing AG1 raw artifact for {case}")
            p1 = attempts[-1]
        return p2, p1

    def query_variant(
        self,
        *,
        chrom: str | None = None,
        pos: int | None = None,
        ref: str | None = None,
        alt: str | None = None,
        query: str | None = None,
        condition: str | None = None,
    ) -> dict:
        cond = normalize_condition(condition)
        cond_name = condition_label(cond)

        if query and not (chrom and pos and ref and alt):
            if not isinstance(query, str):
                raise ValueError("query must be a string")
            q = query.strip()
            snv = parse_snv_text(q)
            if snv:
                chrom, pos, ref, alt = snv["chrom"], snv["pos"], snv["ref"], snv["alt"]
            elif q.upper() in self.by_rsid:
                rec = self.by_rsid[q.upper()][0]
                chrom, pos, ref, alt = rec["chrom"], rec["pos"], rec["ref"], rec["alt"]
            elif q.upper() in self.by_gene:
                matches = self.search_gene(q)
                return {"status": "gene_matches", "gene": q.upper(), "condition": cond, "condition_label": cond_name, "variants": matches}
            else:
                loc = parse_locus_text(q)
                if loc:
                    ref_info = self.refbase_lookup(loc["chrom"], loc["pos"])
                    return {"status": "locus_prompt", "condition": cond, "condition_label": cond_name, "locus": ref_info}
                raise ValueError(
                    "Unrecognized query. Enter a GRCh38 SNV (e.g. chr11:31806492 C>T), "
                    "coordinate (e.g. chr7:117534366), rsID, or gene symbol."
                )

        if not all(isinstance(v, str) for v in (chrom, ref, alt)) or pos is None:
            raise ValueError("Provide a query or chrom, pos, ref and alt.")
        chrom = chrom.strip()
        chrom = f"chr{chrom[3:].upper()}" if chrom[:3].lower() == "chr" else f"chr{chrom.upper()}"
        ref, alt = ref.strip().upper(), alt.strip().upper()
        if type(pos) is not int and not (isinstance(pos, str) and pos.isascii() and pos.isdigit()):
            raise ValueError("pos must be an integer")
        pos = int(pos)
        if chrom not in CHROM_LENGTHS or not (1 <= pos <= CHROM_LENGTHS[chrom]):
            raise ValueError(f"Coordinate out of GRCh38 bounds: {chrom}:{pos}")
        if ref not in {"A", "C", "G", "T"} or alt not in {"A", "C", "G", "T"} or ref == alt:
            raise ValueError("REF and ALT must be distinct single bases in {A, C, G, T}.")
        base_key = canonical_key(chrom, pos, ref, alt)
        key = condition_cache_key(chrom, pos, ref, alt, cond)

        cohort_rec = self.by_key.get(base_key)
        cached_hit = self._try_load_cached_variant(key)
        if cached_hit is not None:
            return cached_hit

        # Only K562 has precomputed cohort tracks.
        if cond == K562 and cohort_rec is not None:
            case = cohort_rec["case"]
            p2, p1 = self._resolve_cohort_raw_dirs(case)
            seq_ctx = self.refbase_lookup(chrom, pos) if self.fasta_path.is_file() else None
            variant = {k: cohort_rec[k] for k in ("key", "chrom", "pos", "ref", "alt", "rsid", "genes", "clinvar")}
            variant.update(condition=cond, condition_label=cond_name)
            return cohort_payload(
                variant, seq_ctx, self.cohort_scores[case], load_raw_pair(p2), load_raw_pair(p1),
                {"tier": "cohort_cache", "origin": "cohort_10000", "cache_hit": True,
                 "api_calls": 0, "rpc": _empty_rpc_stats(), "cache_schema_version": DERIVED_CACHE_VERSION,
                 "discrepancy_method": "alphagenome_compare_rebin_v1", "cached_at": None},
            )

        # Report the reference allele before showing a cache-miss preview.
        seq_ctx = self.refbase_lookup(chrom, pos)
        if seq_ctx["ref"] != ref:
            return {
                "status": "ref_mismatch",
                "message": f"GRCh38 reference base at {chrom}:{pos} is {seq_ctx['ref']}, not {ref}.",
                "locus": seq_ctx,
                "api_calls": 0,
                "rpc": _empty_rpc_stats(),
            }

        return {
            "status": "cache_miss",
            "variant": {
                "key": key,
                "chrom": chrom,
                "pos": pos,
                "ref": ref,
                "alt": alt,
                "condition": cond,
                "condition_label": cond_name,
                "rsid": cohort_rec["rsid"] if cohort_rec else None,
                "genes": cohort_rec["genes"] if cohort_rec else [],
            },
            "condition": {"curie": cond, "label": cond_name, "mlp_applicable": cond == K562},
            "locus": seq_ctx,
            "live_available": False,
            "api_calls": 0,
            "rpc": _empty_rpc_stats(),
            "message": f"No cached result for {cond_name} ({cond}). This server is cache-only.",
        }

    def status_summary(self) -> dict:
        server_cached = self.list_server_cache()
        examples = []
        # Curated showcase examples (concordant AG2-only + threshold/track discrepancy)
        for rsid, tag, note in (
            ("rs75527207", "concordant", "CFTR · AG2-only view (AG1 concordant)"),
            ("rs587783595", "discordant", "DNM2 · reChIP threshold discrepancy"),
            ("rs752281590", "discordant", "ITPR1 · Threshold + 4-mark divergence"),
            ("rs1060502579", "discordant", "RUNX1 · Enhancer perturbation shift"),
        ):
            recs = self.by_rsid.get(rsid.upper())
            if recs:
                r = recs[0]
                examples.append({
                    "key": r["key"], "rsid": r["rsid"], "genes": r["genes"],
                    "chrom": r["chrom"], "pos": r["pos"], "ref": r["ref"], "alt": r["alt"],
                    "tag": tag, "note": note,
                })
        return {
            "cohort_variants": len(self.by_key),
            "server_cached_count": len(server_cached),
            "server_cached": server_cached[:20],
            "fasta_available": self.fasta_path.is_file(),
            "live_available": False,
            "default_condition": K562,
            "cell_types": list(CELL_TYPE_PRESETS),
            "thresholds": THRESHOLDS,
            "examples": examples,
        }
