"""Enforce and prune the seven-day lifetime of derived JSON result caches."""

import argparse
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import re
import stat
import time

DERIVED_CACHE_VERSION = 3
RESULT_FILENAME = f"result.v{DERIVED_CACHE_VERSION}.json"
RETENTION_NS = 7 * 24 * 60 * 60 * 1_000_000_000
VARIANT_KEY = re.compile(
    r"(?:[A-Z]+_[A-Za-z0-9]+(?:_[A-Z]+_[A-Za-z0-9]+)*__)?"
    r"chr(?:[1-9]|1[0-9]|2[0-2]|X|Y)_[1-9][0-9]*_[ACGT]_[ACGT]"
)


def is_expired(info: os.stat_result, *, now_ns: int | None = None) -> bool:
    now = time.time_ns() if now_ns is None else now_ns
    return info.st_mtime_ns <= now - RETENTION_NS


@contextmanager
def _open_directory(path, *, dir_fd=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _entry_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def prune_cache(cache_dir: Path, *, apply: bool = False, now_ns: int | None = None) -> list[Path]:
    """Report or remove only expired regular result files in canonical variant directories."""
    now = time.time_ns() if now_ns is None else now_ns
    affected = []
    try:
        with _open_directory(cache_dir) as cache_fd, _open_directory("variants", dir_fd=cache_fd) as variants_fd:
            for key in sorted(os.listdir(variants_fd)):
                if not VARIANT_KEY.fullmatch(key):
                    continue
                try:
                    with _open_directory(key, dir_fd=variants_fd) as key_fd:
                        info = os.stat(RESULT_FILENAME, dir_fd=key_fd, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or not is_expired(info, now_ns=now):
                            continue
                        if apply:
                            current = os.stat(RESULT_FILENAME, dir_fd=key_fd, follow_symlinks=False)
                            if not stat.S_ISREG(current.st_mode) or _entry_signature(current) != _entry_signature(info):
                                continue
                            os.unlink(RESULT_FILENAME, dir_fd=key_fd)
                        affected.append(Path("variants") / key / RESULT_FILENAME)
                except OSError as exc:
                    if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                        raise
    except FileNotFoundError:
        # A deployment can start with an empty or entirely absent cache.
        pass
    return affected


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True, type=Path, help="Cache root containing the variants/ directory.")
    parser.add_argument("--apply", action="store_true", help="Delete expired files. Without this flag, only report them.")
    args = parser.parse_args()
    try:
        affected = prune_cache(args.cache_dir, apply=args.apply)
    except OSError as exc:
        parser.exit(1, f"Cache pruning failed: {exc}\n")
    action = "deleted" if args.apply else "would delete"
    for path in affected:
        print(f"{action}: {path}")
    print(f"{action}: {len(affected)} expired cache result(s)")


if __name__ == "__main__":
    main()
