from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Chunk:
    index: int
    message_id: int
    size: int
    sha256: str


@dataclass(slots=True)
class Node:
    inode: int
    parent: int
    name: str
    is_dir: bool
    size: int
    mtime: float
    uid: str
    manifest_message_id: int | None = None
    chunks: list[Chunk] = field(default_factory=list)
