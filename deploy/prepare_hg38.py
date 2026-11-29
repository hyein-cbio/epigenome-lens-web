#!/usr/bin/env python3
"""Prepare the pinned GRCh38.p14 reference on the deployment host (Python 3.10+)."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = Path("data/reference/hg38")
ASSEMBLY = "GCF_000001405.40"
RELEASE = f"{ASSEMBLY}_GRCh38.p14"
NCBI = f"https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/001/405/{RELEASE}"
ARCHIVE = f"{RELEASE}_genomic.fna.gz"
REPORT = f"{RELEASE}_assembly_report.txt"
CHECKSUMS = "md5checksums.txt"
ARCHIVE_SHA256 = "11912a45a545bf01a10b2a7f10eb7a42924436b4d19b476b1899834fb7ba74a3"
EXPECTED_OUTPUTS = {
    "hg38.chr25.fa": "10d5bf784330af73b3fd87bfc0fcf33a9870724a96f75e7023b59073449a438b",
    "hg38.chr25.fa.fai": "a8bb5bafcfec904c2ba2d6121bfbca9bbcace7247ab0592c840931d1e5c19f7e",
    "hg38.chr25.chrom.sizes": "f619f32b709de7e48e672f4982f0a8ff80692474416fb89d30628c74f99bf9cc",
}
ASSIGNED = tuple(map(str, range(1, 23))) + ("X", "Y", "MT")
LINE_BASES = 80


@dataclass(frozen=True)
class Chromosome:
    assigned: str
    name: str
    accession: str
    length: int


def file_info(path: Path, *, ncbi_md5: bool = False) -> dict:
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False) if ncbi_md5 else None
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            sha.update(block)
            if md5 is not None:
                md5.update(block)
            size += len(block)
    result = {"size_bytes": size, "sha256": sha.hexdigest()}
    if md5 is not None:
        result["md5"] = md5.hexdigest()
    return result


def download(name: str, directory: Path) -> None:
    url = f"{NCBI}/{name}"
    print(f"Downloading {url}", flush=True)
    subprocess.run([
        "curl", "-q", "--fail", "--show-error", "--location", "--proto", "=https",
        "--proto-redir", "=https", "--connect-timeout", "20", "--max-time", "7200",
        "--retry", "3", "--retry-connrefused", "--output", str(directory / name), url,
    ], check=True)


def verified_sources(directory: Path) -> dict:
    md5s = {}
    for line in (directory / CHECKSUMS).read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{32})\s+\*?(?:\./)?([^/]+)", line)
        if match and match[2] in (ARCHIVE, REPORT):
            if match[2] in md5s:
                raise ValueError(f"Duplicate NCBI checksum for {match[2]}")
            md5s[match[2]] = match[1]
    sources = {CHECKSUMS: file_info(directory / CHECKSUMS)}
    for name in (ARCHIVE, REPORT):
        if name not in md5s:
            raise ValueError(f"NCBI checksum is missing for {name}")
        info = file_info(directory / name, ncbi_md5=True)
        if info["md5"] != md5s[name]:
            raise ValueError(f"NCBI MD5 mismatch for {name}")
        if name == ARCHIVE and info["sha256"] != ARCHIVE_SHA256:
            raise ValueError(f"Pinned SHA-256 mismatch for {name}")
        sources[name] = info
    return {name: {"url": f"{NCBI}/{name}", **info} for name, info in sources.items()}


def read_chromosomes(report: Path) -> list[Chromosome]:
    lines = report.read_text(encoding="utf-8").splitlines()
    if f"# RefSeq assembly accession: {ASSEMBLY}" not in lines:
        raise ValueError("Unexpected RefSeq assembly accession")
    records: dict[str, Chromosome] = {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 10:
            raise ValueError("Unexpected NCBI assembly report columns")
        _, role, assigned, _, _, _, accession, unit, length, name = fields
        if role != "assembled-molecule" or assigned not in ASSIGNED:
            continue
        expected_name = "chrM" if assigned == "MT" else f"chr{assigned}"
        expected_unit = "non-nuclear" if assigned == "MT" else "Primary Assembly"
        if (assigned in records or unit != expected_unit or name != expected_name
                or not re.fullmatch(r"NC_\d+\.\d+", accession) or int(length) <= 0):
            raise ValueError(f"Invalid or duplicate chromosome in assembly report: {assigned}")
        records[assigned] = Chromosome(assigned, name, accession, int(length))
    if set(records) != set(ASSIGNED) or len({r.accession for r in records.values()}) != len(ASSIGNED):
        raise ValueError("Assembly report does not map all 25 chromosomes uniquely")
    return [records[key] for key in ASSIGNED]


def write_reference(archive: Path, out: Path, chromosomes: list[Chromosome]) -> None:
    """Keep NCBI's sequence bytes and header descriptions; prefix the UCSC names."""
    by_accession = {record.accession.encode("ascii"): record for record in chromosomes}
    index, sizes = [], []
    active = None
    bp = offset = previous_width = 0
    fasta_path = out / "hg38.chr25.fa"

    def finish() -> None:
        if active is None:
            return
        if bp != active.length:
            raise ValueError(f"Unexpected length for {active.name}: {bp} != {active.length}")
        width = min(LINE_BASES, bp)
        index.append(f"{active.name}\t{bp}\t{offset}\t{width}\t{width + 1}\n")
        sizes.append(f"{active.name}\t{bp}\t{active.accession}\t{active.assigned}\n")

    with gzip.open(archive, "rb") as source, fasta_path.open("xb", buffering=1024 * 1024) as fasta:
        for line in source:
            if line.startswith(b">"):
                finish()
                active = by_accession.get(line[1:].split(None, 1)[0])
                if active is None:
                    continue
                if len(index) >= len(chromosomes) or active != chromosomes[len(index)]:
                    raise ValueError(f"Unexpected chromosome order or duplicate: {active.name}")
                if not line.endswith(b"\n") or line.endswith(b"\r\n"):
                    raise ValueError(f"Unexpected FASTA header line ending: {active.name}")
                fasta.write(b">" + active.name.encode("ascii") + b" " + line[1:])
                offset, bp, previous_width = fasta.tell(), 0, 0
            elif active is not None:
                width = len(line) - 1
                if (not line.endswith(b"\n") or line.endswith(b"\r\n")
                        or not 0 < width <= LINE_BASES or (bp and previous_width != LINE_BASES)):
                    raise ValueError(f"Unexpected FASTA line layout: {active.name}")
                fasta.write(line)
                bp += width
                previous_width = width
        finish()
    if len(index) != len(chromosomes):
        raise ValueError("FASTA did not contain every selected chromosome")
    (out / "hg38.chr25.fa.fai").write_bytes("".join(index).encode("ascii"))
    (out / "hg38.chr25.chrom.sizes").write_bytes("".join(sizes).encode("ascii"))


def display_path(path: Path) -> str:
    if path.is_relative_to(REPO_ROOT):
        return str(path.relative_to(REPO_ROOT))
    return path.name or "."


def prepare(out: Path, source_dir: Path | None) -> None:
    if os.path.lexists(out):
        raise FileExistsError(f"Output already exists: {display_path(out)}")
    out.parent.mkdir(parents=True, exist_ok=True)
    lock = out.with_name(f".{out.name}.prepare.lock")
    lock.mkdir(mode=0o700)
    try:
        with TemporaryDirectory(prefix=f".{out.name}.prepare-", dir=out.parent) as temp:
            workspace = Path(temp)
            source = source_dir if source_dir is not None else workspace
            if source_dir is None:
                for name in (CHECKSUMS, REPORT, ARCHIVE):
                    download(name, source)
            print("Verifying NCBI inputs and building the reference", flush=True)
            sources = verified_sources(source)
            chromosomes = read_chromosomes(source / REPORT)
            stage = workspace / "release"
            stage.mkdir()
            write_reference(source / ARCHIVE, stage, chromosomes)
            outputs = {}
            for name, expected in EXPECTED_OUTPUTS.items():
                outputs[name] = file_info(stage / name)
                if outputs[name]["sha256"] != expected:
                    raise ValueError(f"Built file differs from the pinned reference: {name}")
            provenance = {
                "schema_version": 1,
                "assembly": "GRCh38.p14",
                "refseq_accession": ASSEMBLY,
                "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source_mode": "download" if source_dir is None else "local_copy",
                "sources": sources,
                "chromosomes": [asdict(record) for record in chromosomes],
                "transform": {"rename": "UCSC-style name prefixed to original FASTA header",
                              "bases_per_full_line": LINE_BASES, "sequence_bytes_changed": False},
                "builder": {"sha256": file_info(Path(__file__))["sha256"], "python": sys.version.split()[0]},
                "outputs": outputs,
            }
            (stage / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
            # The container may run as a different, non-root UID.
            for path in stage.iterdir():
                path.chmod(0o644)
            stage.chmod(0o755)
            if os.path.lexists(out):
                raise FileExistsError(f"Output already exists: {display_path(out)}")
            stage.rename(out)
    finally:
        lock.rmdir()
    print(f"Verified reference published at {display_path(out)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path,
        help=f"New directory for the verified reference (default: {DEFAULT_OUT} under the checkout)",
    )
    parser.add_argument("--source-dir", type=Path, help="Use the three existing NCBI source files without downloading")
    args = parser.parse_args()
    out = REPO_ROOT / DEFAULT_OUT if args.out is None else args.out.absolute()
    try:
        prepare(out, args.source_dir)
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"{parser.prog}: Download failed (curl exit status {exc.returncode})\n")
    except OSError as exc:
        message = exc.strerror or str(exc)
        for filename in (exc.filename, exc.filename2):
            if filename is not None:
                message += f": {display_path(Path(filename).absolute())}"
        parser.exit(1, f"{parser.prog}: {message}\n")
    except (ValueError, EOFError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
