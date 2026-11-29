#!/usr/bin/env python3
"""Interactive AG2 metadata-only check. No sequence or prediction requests."""
import getpass
import sys

from epigenome_lens.artifacts import K562
from epigenome_lens.query import CELL_TYPE_PRESETS
from epigenome_lens.tracks import CORE_MARKS


def coverage(conditions, histone, atac):
    available = {row['condition'] for row in conditions.to_dict('records')}
    h_rows = [] if histone is None else histone.to_dict('records')
    a_rows = [] if atac is None else atac.to_dict('records')
    for preset in CELL_TYPE_PRESETS:
        curie, label = preset['curie'], preset['label']
        h = sum(row.get('biosample_curie') == curie and row.get('histone_mark') in CORE_MARKS[:-1] for row in h_rows)
        a = sum(row.get('biosample_curie') == curie for row in a_rows)
        usable = curie in available and (bool(h and a) if curie == K562 else bool(h or a))
        yield curie, label, h, a, usable


def main():
    if not sys.stdin.isatty():
        print('Run interactively on a trusted terminal; do not put a key in an argument or pipe.', file=sys.stderr)
        return 2
    try:
        from alphagenome.models.v2 import dna_client
        key = getpass.getpass('Your AlphaGenome key (not echoed): ')
        if not key.strip():
            return 2
        client = dna_client.create(key, timeout=20)
        conditions = client.supported_conditions(dna_client.Organism.HOMO_SAPIENS)
        observed = client.observed_metadata(dna_client.Organism.HOMO_SAPIENS)
        rows = list(coverage(conditions, observed.chip_histone, observed.atac))
    except Exception:
        print('AG2 metadata check failed; no key or upstream details printed.', file=sys.stderr)
        return 2
    print('Condition\tCell line\tObserved core histone tracks\tObserved ATAC tracks\tUsable')
    for curie, label, h, a, usable in rows:
        print(f'{curie}\t{label}\t{h}\t{a}\t{"yes" if usable else "no"}')
    return 0 if all(row[-1] for row in rows) else 1


if __name__ == '__main__':
    sys.exit(main())
