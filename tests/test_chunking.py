from pathlib import Path

import pytest

from telegram_fuse.chunking import chunk_ranges, sha256_file


def test_chunk_ranges_exact_multiple():
    assert chunk_ranges(10, 5) == [(0, 0, 5), (1, 5, 5)]


def test_chunk_ranges_remainder():
    assert chunk_ranges(11, 5) == [(0, 0, 5), (1, 5, 5), (2, 10, 1)]


def test_chunk_ranges_empty():
    assert chunk_ranges(0, 5) == []


def test_chunk_ranges_rejects_bad_values():
    with pytest.raises(ValueError):
        chunk_ranges(-1, 5)
    with pytest.raises(ValueError):
        chunk_ranges(1, 0)


def test_sha256_file_full_and_partial(tmp_path: Path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"abcdef")
    assert sha256_file(path) == "bef57ec7f53a6d40beb640a780a639c83bc29ac8a9816f1fc6c5c6dcd93c4721"
    assert sha256_file(path, offset=2, length=3) == sha256_file(_write(tmp_path, b"cde"))


def _write(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "expected.bin"
    path.write_bytes(data)
    return path
