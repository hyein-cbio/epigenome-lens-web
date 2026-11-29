"""Read a GRCh38 sequence slice using the byte offsets in its FASTA index."""

from pathlib import Path


def read_sequence(path: Path, chrom: str, start: int, end: int) -> str:
    with path.with_suffix(path.suffix + ".fai").open() as index:
        for line in index:
            name, length, offset, bases, width = line.split()
            if name == chrom:
                break
        else:
            raise ValueError(f"{chrom} is missing from the FASTA index")
    if not 0 <= start < end <= int(length):
        raise ValueError(f"{chrom}:{start}-{end} is outside 0..{length}")
    bases, width = int(bases), int(width)
    first = start // bases * width + start % bases
    last = (end - 1) // bases * width + (end - 1) % bases
    with path.open("rb") as fasta:
        fasta.seek(int(offset) + first)
        raw = fasta.read(last - first + 1)
    return raw.replace(b"\n", b"").replace(b"\r", b"").decode("ascii").upper()
