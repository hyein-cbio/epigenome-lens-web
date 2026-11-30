"""Read a GRCh38 sequence slice using the byte offsets in its FASTA index."""

from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=8)
def _load_fai(fai_path: str, index_text: str) -> dict[str, tuple[int, int, int, int]]:
    entries: dict[str, tuple[int, int, int, int]] = {}
    for line in index_text.split("\n"):
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 5:
            raise ValueError(f"Malformed FASTA index entry in {fai_path}")
        name = parts[0]
        length, offset, bases, width = int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
        if length < 0 or offset < 0 or bases <= 0 or width < bases:
            raise ValueError(f"Invalid FASTA index geometry for {name}")
        entries[name] = (length, offset, bases, width)
    return entries


def read_sequence(path: Path, chrom: str, start: int, end: int) -> str:
    fai_path = path.with_suffix(path.suffix + ".fai")
    # Cache by contents so same-size rewrites with unchanged timestamps are noticed.
    entries = _load_fai(str(fai_path), fai_path.read_text(encoding="utf-8"))
    entry = entries.get(chrom)
    if entry is None:
        raise ValueError(f"{chrom} is missing from the FASTA index")
    length, offset, bases, width = entry
    if not 0 <= start < end <= length:
        raise ValueError(f"{chrom}:{start}-{end} is outside 0..{length}")
    first = start // bases * width + start % bases
    last = (end - 1) // bases * width + (end - 1) % bases
    with path.open("rb") as fasta:
        fasta.seek(offset + first)
        raw = fasta.read(last - first + 1)
    seq = raw.replace(b"\n", b"").replace(b"\r", b"").decode("ascii").upper()
    if len(seq) != end - start:
        raise ValueError(f"Truncated FASTA read for {chrom}:{start}-{end}")
    return seq
