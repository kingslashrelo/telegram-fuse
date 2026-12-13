from __future__ import annotations

import hashlib
from pathlib import Path


def chunk_ranges(size: int, chunk_size: int) -> list[tuple[int, int, int]]:
    if size < 0:
        raise ValueError("size must be non-negative")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    ranges: list[tuple[int, int, int]] = []
    index = 0
    offset = 0
    while offset < size:
        length = min(chunk_size, size - offset)
        ranges.append((index, offset, length))
        index += 1
        offset += length
    return ranges


def sha256_file(path: Path, offset: int = 0, length: int | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        handle.seek(offset)
        remaining = length
        while True:
            if remaining is None:
                block = handle.read(1024 * 1024)
            else:
                if remaining <= 0:
                    break
                block = handle.read(min(1024 * 1024, remaining))
            if not block:
                break
            digest.update(block)
            if remaining is not None:
                remaining -= len(block)
    return digest.hexdigest()
