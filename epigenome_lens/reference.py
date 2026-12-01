"""Read a GRCh38 sequence slice using the byte offsets in its FASTA index."""

import re
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO

_DNA = re.compile(rb"[ACGTRYSWKMBDHVN]+")
_NEWLINES = (b"", b"\n", b"\r\n")


@lru_cache(maxsize=8)
def _load_fai(fai_path: str, index_text: str) -> dict[str, tuple[int, int, int, int]]:
    entries: dict[str, tuple[int, int, int, int]] = {}
    for line in index_text.split("\n"):
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 5:
            raise ValueError(f"Malformed FASTA index entry in {fai_path}")
        name = parts[0]
        if name in entries:
            raise ValueError(f"Duplicate FASTA index entry for {name}")
        length, offset, bases, width = int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
        if (offset < 0 or not 0 < bases <= length or not 0 <= width - bases <= 2
                or (width == bases and length > bases)):
            raise ValueError(f"Invalid FASTA index geometry for {name}")
        entries[name] = (length, offset, bases, width)

    # A corrupt length can otherwise land on valid-looking rows in another record.
    last_byte = -1
    for length, offset, bases, width in sorted(entries.values(), key=lambda entry: entry[1]):
        if offset <= last_byte:
            raise ValueError(f"Overlapping FASTA index entries in {fai_path}")
        row, col = divmod(length - 1, bases)
        last_byte = offset + row * width + col
    return entries


def _has_reference_header(fasta: BinaryIO, offset: int, chrom: str) -> bool:
    if offset == 0:
        return False
    fasta.seek(offset - 1)
    if fasta.read(1) != b"\n" or fasta.read(1) == b">":
        return False

    # Find the preceding header line without reading the whole FASTA or limiting header length.
    end = offset - 1
    while end:
        start = max(0, end - 4096)
        fasta.seek(start)
        boundary = fasta.read(end - start).rfind(b"\n")
        if boundary >= 0 or start == 0:
            fasta.seek(start + boundary + 1)
            return fasta.read(1) == b">" and fasta.readline().split(None, 1)[:1] == [chrom.encode("utf-8")]
        end = start
    return False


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
    first_row, first_col = divmod(start, bases)
    last_row, last_col = divmod(end - 1, bases)
    final_row, final_col = divmod(length - 1, bases)
    first = offset + first_row * width + first_col
    last = offset + last_row * width + last_col
    newline = _NEWLINES[width - bases]
    locus = f"{chrom}:{start}-{end}"
    with path.open("rb") as fasta:
        size = fasta.seek(0, 2)
        if offset >= size or not _has_reference_header(fasta, offset, chrom):
            raise ValueError(f"Invalid FASTA offset for {chrom}")
        if offset + final_row * width + final_col >= size:
            raise ValueError(f"Truncated FASTA read for {locus}")

        # Check the anchor and the request boundaries even for slices within one line.
        for row in {0, first_row - 1, last_row, final_row} - {-1}:
            row_bases = final_col + 1 if row == final_row else bases
            fasta.seek(offset + row * width + row_bases - 1)
            last_base = fasta.read(1)
            if row == final_row:
                ending = fasta.read(len(newline) + 1)
                valid_ending = not ending or (bool(newline) and ending in (newline, newline + b">"))
            else:
                valid_ending = fasta.read(len(newline)) == newline
            if last_base in (b"\r", b"\n") or not valid_ending:
                raise ValueError(f"Invalid FASTA line geometry for {locus}")

        fasta.seek(first)
        raw = fasta.read(last - first + 1)
    if len(raw) != last - first + 1:
        raise ValueError(f"Truncated FASTA read for {locus}")
    if last_row > first_row:
        lines = raw.split(newline)
        expected = [bases - first_col] + [bases] * (last_row - first_row - 1) + [last_col + 1]
        if [len(line) for line in lines] != expected:
            raise ValueError(f"Invalid FASTA line geometry for {locus}")
        raw = b"".join(lines)
    sequence = raw.upper()
    if not _DNA.fullmatch(sequence):
        raise ValueError(f"Invalid FASTA sequence for {locus}")
    return sequence.decode("ascii")
