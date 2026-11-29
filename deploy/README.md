# Deploy and prepare backend data on the VPS

Start with the [end-to-end Production runbook](PRODUCTION_RUNBOOK.md) for the full request path, release checks, and rollback. [VPS deployment](VPS_DEPLOYMENT.md) covers the independent cache backend; [BYOK release controls](BYOK_RELEASE.md) cover the live worker. [BYOK staging](BYOK_STAGING.md) is the separate Access-protected test environment. This page prepares only reference data.

## GRCh38 reference for coordinate lookups

**Current VPS:** This checkout already has all four verified files in `data/reference/hg38/`. Reuse them with the read-only Docker mount; no download, copy, or image rebuild is needed.

### Prepare a checkout with no reference files

The reference directory is ignored by Git. On a fresh checkout, either copy the verified directory as a unit or build it with the script below.

To build, run from the repository root. Use Python 3.10+, `curl`, and at least 5 GiB of free space on the target filesystem. The deploy user must already have write access to the target parent directory. The command does not require root, Docker, samtools, pip packages, or an AlphaGenome key.

```sh
python3 deploy/prepare_hg38.py
```

By default, the script writes to `data/reference/hg38/` under this checkout, regardless of the working directory. This path is ignored by Git. Use `--out` to override it; the output directory must not already exist. The script downloads [NCBI RefSeq GRCh38.p14, accession `GCF_000001405.40`](https://www.ncbi.nlm.nih.gov/datasets/genome/GCF_000001405.40/), verifies the published MD5 checksums and a pinned FASTA archive SHA-256, then selects `chr1`–`chr22`, `chrX`, `chrY`, and `chrM`. It preserves sequence bytes and line wrapping, adds UCSC-style chromosome names, and verifies these three outputs against the original research reference:

- `hg38.chr25.fa` — uncompressed FASTA, about 3.1 GB.
- `hg38.chr25.fa.fai` — byte-offset index for the exact FASTA above.
- `hg38.chr25.chrom.sizes` — four tab-separated columns: chromosome, length, RefSeq accession, assigned molecule.

`provenance.json` records source URLs, checksums, chromosome mapping, the transformation, and output SHA-256 values. The verified directory is published all at once; no existing release is overwritten. If the three NCBI source files are already stored together, add `--source-dir ../ncbi-source` (or use your own source directory) to verify and build offline.

For Docker, mount this checkout's `data/` at `/app/data` **read-only**, as shown in [the VPS deployment guide](VPS_DEPLOYMENT.md). The backend FASTA path is then `/app/data/reference/hg38/hg38.chr25.fa`; the `.fai` must stay beside it. Do not copy either file into the image, Git, or Vercel's `web/` directory. If the backend only serves a precomputed cohort and does not support arbitrary coordinate/REF lookup, this FASTA is optional.

This script prepares only public reference data. The lookup index and precomputed query results are separate deployment artifacts; it does not download, generate, or redistribute AlphaGenome predictions, cohort scores, caches, or model weights.
