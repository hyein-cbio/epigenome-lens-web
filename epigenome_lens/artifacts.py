"""Validate and read saved K562 AG1/AG2 pairs. No SDK or inference runtime."""

import csv
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import numpy as np

from .cohort import CHROM_LENGTHS

K562 = "EFO:0002067"
CONTEXT_WIDTHS = (16_384, 131_072, 524_288, 1_048_576)


def pair_contract(manifest, *, expected_condition=K562):
    schema = manifest.get("schema")
    if schema == 1:
        if expected_condition != K562 or manifest.get("api_version", "v1") != "v1":
            raise ValueError("AG2 cannot use legacy schema 1")
        return {"api_version": "v1", "condition": K562, "track_policy": "observed"}
    if schema != 2 or manifest.get("api_version") != "v2":
        raise ValueError("unsupported pair schema/API version")
    if not {"condition", "track_policy"} <= manifest.keys():
        raise ValueError("missing AG2 condition/track policy")
    result = {key: manifest[key] for key in ("api_version", "condition", "track_policy")}
    if result["track_policy"] not in ("observed", "supported"):
        raise ValueError("invalid AG2 track policy")
    if result["condition"] != expected_condition:
        raise ValueError("unexpected pair reference condition")
    if not manifest.get("sdk_version") or not manifest.get("model_version"):
        raise ValueError("AG2 provenance requires SDK and checkpoint")
    return result


def validate_metadata(rows, api_version, condition=K562):
    column = "ontology_curie" if api_version == "v1" else "biosample_curie"
    if not rows or any(row.get(column) != condition for row in rows):
        raise ValueError("unexpected biosample/condition in AlphaGenome metadata")
    if api_version == "v2" and any(row.get("imputation_mode") not in {"observed", "imputed_supported", "imputed_exploratory"} for row in rows):
        raise ValueError("missing or unknown AG2 imputation_mode")


def provenance(manifest, *, expected_condition=K562):
    return {**pair_contract(manifest, expected_condition=expected_condition), "sdk_version": manifest.get("sdk_version", "historical-unrecorded"),
            "model_version": manifest.get("model_version", "historical-unrecorded")}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_files(directory, manifest):
    for name, digest in manifest["files"].items():
        if Path(name).name != name or sha256(directory / name) != digest:
            raise ValueError(f"artifact checksum mismatch: {name}")


@dataclass(frozen=True)
class RegionVariant:
    chrom: str
    start: int
    end: int
    pos: int
    ref: str
    alt: str
    cell_type: str = "K562"
    assembly: str = "hg38"

    def __post_init__(self):
        if self.cell_type != "K562" or self.assembly != "hg38":
            raise ValueError("only K562 / hg38 is supported")
        if self.chrom not in CHROM_LENGTHS:
            raise ValueError("use a primary hg38 chromosome, e.g. chr12")
        if any(type(v) is not int for v in (self.start, self.end, self.pos)):
            raise ValueError("coordinates must be integers")
        if not 0 <= self.start <= self.pos - 1 < self.end:
            raise ValueError("SNV (1-based) must be inside region [start,end)")
        if self.end - self.start > 1_048_576:
            raise ValueError("region exceeds 1 Mb; split into separate requests")
        if self.ref not in ("A", "C", "G", "T") or self.alt not in ("A", "C", "G", "T") or self.ref == self.alt:
            raise ValueError("REF and ALT must be different single uppercase A/C/G/T bases")


def validate_tiles(request, tiles, context):
    if not tiles:
        raise ValueError("empty tile list")
    cursor = request.start
    for tile in tiles:
        start, end = tile["start"], tile["end"]
        left, right = tile["requested_start"], tile["requested_end"]
        if any(type(v) is not int for v in (start, end, left, right, tile["weight_bp"])):
            raise ValueError("tile coordinates must be integers")
        if not 0 <= start <= left < right <= end or end - start != 6000:
            raise ValueError("tile must cover requested portion with 6 kb support")
        if left != cursor or right > request.end or tile["weight_bp"] != right - left:
            raise ValueError("tile portions must partition requested region")
        if not context["start"] <= start < end <= context["end"]:
            raise ValueError("tile outside AlphaGenome context")
        cursor = right
    if cursor != request.end:
        raise ValueError("tiles do not cover requested region")


def load_raw_pair(directory):
    manifest = json.loads((directory / "pair.json").read_text(encoding="utf-8"))
    contract = pair_contract(manifest)
    if manifest["source"] != "two_predict_sequence_calls":
        raise ValueError("unsupported pair source")
    request = RegionVariant(**manifest["request"])
    context = manifest["context"]
    if (context["chrom"] != request.chrom or type(context["start"]) is not int or type(context["end"]) is not int
            or context["start"] < 0 or context["end"] - context["start"] not in CONTEXT_WIDTHS):
        raise ValueError("invalid model context")
    validate_tiles(request, manifest["tiles"], context)
    verify_files(directory, manifest)
    arrays, metadata = {}, {}
    for allele in ("ref", "alt"):
        arrays[allele], metadata[allele] = {}, {}
        for kind in ("histone", "atac"):
            spec = manifest["alleles"][allele][kind]
            if spec["values"] not in manifest["files"] or spec["metadata"] not in manifest["files"]:
                raise ValueError("unverified array or metadata")
            array = np.load(directory / spec["values"], allow_pickle=False)
            with (directory / spec["metadata"]).open() as handle:
                rows = list(csv.DictReader(handle, delimiter="\t"))
            if (list(array.shape) != spec["shape"] or array.ndim != 2 or array.shape[1] != len(rows) or not rows
                    or type(spec["resolution"]) is not int or spec["resolution"] <= 0
                    or array.shape[0] * spec["resolution"] != context["end"] - context["start"]):
                raise ValueError("pair array/metadata mismatch")
            if not np.isfinite(array).all() or (array < 0).any():
                raise ValueError("invalid K562 tracks")
            validate_metadata(rows, contract["api_version"], contract["condition"])
            arrays[allele][kind], metadata[allele][kind] = array, rows
    for kind in ("histone", "atac"):
        if metadata["ref"][kind] != metadata["alt"][kind] or manifest["alleles"]["ref"][kind]["resolution"] != manifest["alleles"]["alt"][kind]["resolution"]:
            raise ValueError("REF/ALT track order or resolution differs")
    return manifest, arrays, metadata["ref"]
