"""Optional, synchronous AG2 BYOK for preflight-validated human GRCh38 SNVs."""

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
from threading import BoundedSemaphore
import time
from types import SimpleNamespace

import numpy as np

from .artifacts import K562, verify_files
from .cohort import CHROM_LENGTHS, THRESHOLDS
from .query import CELL_TYPE_PRESETS, ReferenceUnavailable
from .reference import read_sequence
from .tracks import BIN_BP, CORE_MARKS, _extract_tracks, summarize_perturbations

PROFILE = "ag2_k562"
REFERENCE_PROFILE = "ag2_reference"
PRESET_CONDITIONS = tuple(row["curie"] for row in CELL_TYPE_PRESETS)
SDK_VERSION = "2.0.0"
MODEL_VERSION = "ALL_FOLDS"
CONTEXT_BP = 16_384
RPC_TIMEOUT_SECONDS = 20
CANCEL_POLL_SECONDS = 0.1
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
PROVIDER_ADDRESS = "dns:///gdmscience.googleapis.com:443"
OUTPUTS = ("CHIP_HISTONE", "ATAC")
STOP_FILE = Path(__file__).resolve().parents[1] / "data/runtime/alphagenome-v2.STOP"
_DNA_NORM = str.maketrans({chr(c): "N" for c in range(128) if chr(c) not in "ACGT"})


class ByokKeyRejected(Exception):
    """The provider rejected the request credential."""


class ByokNoObservedTracks(Exception):
    """The provider returned no matching observed tracks for the requested biosample."""


class ByokBusy(Exception):
    """No local slot is available or the upstream quota is exhausted."""


class ByokClientDisconnected(Exception):
    """The local proxy closed its connection before the response."""


def _check_client(disconnected):
    if disconnected():
        raise ByokClientDisconnected()


def _wait_for_rpc(call, disconnected, wait_expired):
    """Wait within the request thread; cancel the RPC if the HTTP peer leaves."""
    try:
        while True:
            _check_client(disconnected)
            try:
                return call.result(timeout=CANCEL_POLL_SECONDS)
            except wait_expired:
                # This is only a polling timeout. The RPC has its own deadline.
                continue
    finally:
        if not call.done():
            call.cancel()


def live_capabilities(conditions):
    if tuple(conditions) == (K562,):
        return {"live_profile": PROFILE}
    return {"live_profile": REFERENCE_PROFILE, "live_conditions": list(conditions)}


def supports_variant(variant: dict, conditions=PRESET_CONDITIONS) -> bool:
    return (variant["condition"] in conditions
            and ((variant["pos"] - 1) // BIN_BP + 1) * BIN_BP <= CHROM_LENGTHS[variant["chrom"]])


def _window(variant: dict) -> tuple[int, int]:
    start = min(max(0, variant["pos"] - 1 - CONTEXT_BP // 2), CHROM_LENGTHS[variant["chrom"]] - CONTEXT_BP)
    return start, start + CONTEXT_BP


def _alleles(fasta_path: Path, variant: dict, bounds: tuple[int, int]) -> tuple[str, str]:
    # Adapted from the archived epigenomic_pair.allele_sequences; do not send
    # custom sequence input or produce a disk artifact on an HTTP request.
    try:
        sequence = read_sequence(fasta_path, variant["chrom"], *bounds)
    except (OSError, ValueError) as exc:
        raise ReferenceUnavailable(f"Cannot read reference FASTA or index for {fasta_path}: {exc}") from exc
    reference = sequence.translate(_DNA_NORM)
    offset = variant["pos"] - 1 - bounds[0]
    if len(reference) != CONTEXT_BP or reference[offset] != variant["ref"]:
        raise ValueError("Live REF does not match the reference")
    return reference, reference[:offset] + variant["alt"] + reference[offset + 1:]


def _memo_identity(sequence, interval, condition=K562):
    # Match archived ConservativeClient.predict_sequence's AG2 identity exactly.
    return {"sequence_sha256": hashlib.sha256(sequence.encode()).hexdigest(),
            "interval": {"chromosome": interval.chromosome, "start": interval.start, "end": interval.end},
            "outputs": list(OUTPUTS), "model_version": MODEL_VERSION, "sdk": SDK_VERSION,
            "organism": "HOMO_SAPIENS", "api_version": "v2", "condition": condition, "assembly": "hg38"}


def _read_memo(memo_root, identity, interval, read_tsv):
    """Read-only adaptation of archived ConservativeClient._load."""
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    ag2_dir = memo_root / "ag2"
    directory = ag2_dir / key
    if memo_root.is_symlink() or ag2_dir.is_symlink() or directory.is_symlink():
        raise ValueError("refusing a memo symlink")
    if not directory.exists():
        return None
    response_path = directory / "response.json"
    if response_path.is_symlink():
        raise ValueError("refusing a memo symlink")
    summary = json.loads(response_path.read_text(encoding="utf-8"))
    if summary["identity"] != identity:
        raise ValueError("RPC memo identity mismatch")
    for name in summary["files"]:
        if Path(name).name != name or (directory / name).is_symlink():
            raise ValueError("refusing a memo symlink")
    verify_files(directory, summary)
    tracks = {}
    for name in ("chip_histone", "atac"):
        values_name, metadata_name = f"{name}.npy", f"{name}.tsv"
        if not {values_name, metadata_name} <= summary["files"].keys():
            raise ValueError("unverified RPC memo payload")
        spec = summary["tracks"][name]
        if spec["interval"] != identity["interval"]:
            raise ValueError("RPC memo interval mismatch")
        tracks[name] = SimpleNamespace(values=np.load(directory / values_name, allow_pickle=False),
                                       metadata=read_tsv(directory / metadata_name, sep="\t"),
                                       resolution=spec["resolution"], interval=interval)
    return tracks


def _channels(ref, alt, kind: str, interval: tuple[str, int, int], condition=K562):
    expected_resolution = 128 if kind == "histone" else 1
    if ref.resolution != expected_resolution or alt.resolution != expected_resolution:
        raise ValueError("unexpected AG2 resolution")
    for track in (ref, alt):
        context = track.interval
        if (context.chromosome, context.start, context.end) != interval:
            raise ValueError("AG2 interval mismatch")
    left, right = ref.metadata.to_dict(orient="records"), alt.metadata.to_dict(orient="records")
    fields = ("name", "biosample_curie", "imputation_mode", "histone_mark", "endedness", "strand", "Assay title")
    if [tuple(row.get(k) for k in fields) for row in left] != [tuple(row.get(k) for k in fields) for row in right]:
        raise ValueError("AG2 REF/ALT channel mismatch")
    indexes = [i for i, row in enumerate(left)
               if row.get("biosample_curie") == condition and row.get("imputation_mode") == "observed"
               and (kind == "atac" or row.get("histone_mark") in CORE_MARKS[:-1])]
    if not indexes and condition == K562:
        raise ValueError("missing observed K562 tracks")
    arrays = []
    for track in (ref, alt):
        values = np.asarray(track.values, dtype=np.float32)
        if values.shape != (CONTEXT_BP // expected_resolution, len(left)):
            raise ValueError("unexpected AG2 track shape")
        selected = values[:, indexes]
        if not np.isfinite(selected).all() or (selected < 0).any():
            raise ValueError("invalid AG2 track values")
        arrays.append(selected)
    rows = [{k: v for k in fields if isinstance((v := left[i].get(k)), str)} for i in indexes]
    return arrays[0], arrays[1], rows, expected_resolution


def _live_payload(preflight: dict, pairs: dict, bounds: tuple[int, int], api_calls: int = 2) -> dict:
    variant = preflight["variant"]
    start, end = bounds
    condition = variant["condition"]
    metadata, specs = {}, {}
    arrays = {"ref": {}, "alt": {}}
    for kind in ("histone", "atac"):
        left, right = pairs[kind]
        if condition != K562 and left is None and right is None:
            # Preserve the bin grid without inventing signal for an unreturned assay.
            resolution = 128 if kind == "histone" else 1
            ref = alt = np.empty((CONTEXT_BP // resolution, 0), dtype=np.float32)
            metadata[kind] = []
        else:
            if left is None or right is None:
                raise ValueError("AG2 REF/ALT output mismatch")
            ref, alt, metadata[kind], resolution = _channels(left, right, kind, (variant["chrom"], start, end), condition)
        arrays["ref"][kind], arrays["alt"][kind] = ref, alt
        specs[kind] = {"resolution": resolution}
    if not any(metadata.values()):
        raise ByokNoObservedTracks()
    manifest = {
        "schema": 2, "api_version": "v2", "condition": condition, "track_policy": "observed",
        "sdk_version": SDK_VERSION, "model_version": MODEL_VERSION,
        "context": {"chrom": variant["chrom"], "start": start, "end": end}, "alleles": {"ref": specs},
    }
    tracks = _extract_tracks(manifest, arrays, metadata, variant["pos"], condition=condition)
    return {
        "status": "ok", "variant": variant, "condition": {**preflight["condition"], "mlp_applicable": False},
        "sequence_context": preflight["locus"], "thresholds": THRESHOLDS,
        "cache": {"tier": "byok_live" if api_calls else "byok_memo", "cache_hit": api_calls == 0, "api_calls": api_calls,
                  "rpc": {"attempts": api_calls, "succeeded": api_calls, "failed": 0, "retries": 0, "cache_hits": 2 - api_calls}},
        "ag2": {"scores": None, "tracks_bundle": tracks, "top_perturbed": summarize_perturbations(tracks)},
        "ag1": None, "cross_check": {"ag1_checked": False, "ag1_supported": False, "has_discrepancy": False,
                                    "summary": "AG1 is not run for live BYOK queries."},
    }


def make_live_provider(fasta_path: Path, *, memo_root: Path | None = None):
    """Load the pinned optional SDK. No channel or credential exists at startup."""
    if version("alphagenome") != SDK_VERSION:
        raise RuntimeError(f"BYOK requires alphagenome=={SDK_VERSION}")
    import grpc
    import pandas as pd
    from alphagenome.data import genome
    from alphagenome.models.v2 import dna_client, model_condition, track_data_utils
    from alphagenome.protos.v2 import dna_model_service_pb2, dna_model_service_pb2_grpc

    output_types = (dna_client.OutputType.CHIP_HISTONE, dna_client.OutputType.ATAC)
    slots = BoundedSemaphore(2)
    conditions = {curie: model_condition.from_curies([curie]).to_proto() for curie in PRESET_CONDITIONS}

    def predict(preflight: dict, key: str, *, disconnected) -> dict:
        _check_client(disconnected)
        variant = preflight["variant"]
        if not supports_variant(variant):
            raise ValueError("unsupported live variant")
        if not slots.acquire(blocking=False):
            raise ByokBusy()
        try:
            bounds = _window(variant)
            interval = genome.Interval(variant["chrom"], *bounds)
            alleles = _alleles(fasta_path, variant, bounds)
            curie = variant["condition"]
            results = [_read_memo(memo_root, _memo_identity(seq, interval, curie), interval, pd.read_csv)
                       if memo_root is not None else None for seq in alleles]
            misses = sum(result is None for result in results)
            if misses:
                # Reuse the archived two-call protocol, but use a request-owned
                # channel and a shared RPC deadline. No shared key, retry or memo write.
                deadline = time.monotonic() + RPC_TIMEOUT_SECONDS
                with grpc.secure_channel(PROVIDER_ADDRESS, grpc.ssl_channel_credentials(), options=(
                    ("grpc.enable_retries", 0), ("grpc.max_receive_message_length", MAX_RESPONSE_BYTES),
                )) as channel:
                    stub = dna_model_service_pb2_grpc.DnaModelServiceV2Stub(channel)
                    for i, sequence in enumerate(alleles):
                        if results[i] is not None:
                            continue
                        _check_client(disconnected)
                        if STOP_FILE.exists():
                            raise ByokBusy()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError()
                        request = dna_model_service_pb2.PredictSequenceRequest(
                            sequence=sequence, organism=dna_client.Organism.HOMO_SAPIENS.to_proto(),
                            requested_outputs=[o.to_proto() for o in output_types], model_version=MODEL_VERSION,
                            condition=conditions[curie],
                        )
                        try:
                            call = stub.PredictSequence.future(
                                request, timeout=remaining, metadata=(("x-goog-api-key", key),),
                            )
                            response = _wait_for_rpc(call, disconnected, grpc.FutureTimeoutError)
                        except grpc.RpcError as exc:
                            code = exc.code()
                            if code in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
                                raise ByokKeyRejected() from None
                            if code == grpc.StatusCode.DEADLINE_EXCEEDED:
                                raise TimeoutError() from None
                            if code == grpc.StatusCode.RESOURCE_EXHAUSTED:
                                raise ByokBusy() from None
                            raise RuntimeError("AG2 request failed") from None
                        output = {}
                        for name, output_type in zip(("chip_histone", "atac"), output_types):
                            matches = [o.track_data for o in response.outputs
                                       if o.output_type == output_type.to_proto() and o.HasField("track_data")]
                            if not matches and curie != K562:
                                output[name] = None
                            else:
                                if len(matches) != 1:
                                    raise ValueError("expected one AG2 result for each requested output")
                                output[name] = track_data_utils.from_protos(matches[0], interval=interval)
                        results[i] = output
            _check_client(disconnected)
            pairs = {kind: tuple(result[name] for result in results)
                     for kind, name in (("histone", "chip_histone"), ("atac", "atac"))}
            return _live_payload(preflight, pairs, bounds, misses)
        finally:
            slots.release()

    return predict
