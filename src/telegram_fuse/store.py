from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .models import Chunk, Node

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    inode INTEGER PRIMARY KEY,
    parent INTEGER NOT NULL,
    name TEXT NOT NULL,
    is_dir INTEGER NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    uid TEXT NOT NULL UNIQUE,
    manifest_message_id INTEGER,
    UNIQUE(parent, name)
);
CREATE TABLE IF NOT EXISTS chunks (
    inode INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (inode, idx),
    FOREIGN KEY (inode) REFERENCES nodes(inode) ON DELETE CASCADE
);
"""


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def load_nodes(self) -> list[Node]:
        nodes: dict[int, Node] = {}
        with self._lock:
            for row in self._db.execute("SELECT * FROM nodes ORDER BY inode"):
                nodes[row["inode"]] = Node(
                    inode=row["inode"],
                    parent=row["parent"],
                    name=row["name"],
                    is_dir=bool(row["is_dir"]),
                    size=row["size"],
                    mtime=row["mtime"],
                    uid=row["uid"],
                    manifest_message_id=row["manifest_message_id"],
                )
            for row in self._db.execute("SELECT * FROM chunks ORDER BY inode, idx"):
                node = nodes.get(row["inode"])
                if node is not None:
                    node.chunks.append(
                        Chunk(
                            index=row["idx"],
                            message_id=row["message_id"],
                            size=row["size"],
                            sha256=row["sha256"],
                        )
                    )
        return list(nodes.values())

    def save_node(self, node: Node) -> None:
        with self._lock:
            self._save_node(node)

    def _save_node(self, node: Node) -> None:
        self._db.execute(
            """
            INSERT INTO nodes (inode, parent, name, is_dir, size, mtime, uid, manifest_message_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(inode) DO UPDATE SET
                parent=excluded.parent,
                name=excluded.name,
                is_dir=excluded.is_dir,
                size=excluded.size,
                mtime=excluded.mtime,
                uid=excluded.uid,
                manifest_message_id=excluded.manifest_message_id
            """,
            (
                node.inode,
                node.parent,
                node.name,
                int(node.is_dir),
                node.size,
                node.mtime,
                node.uid,
                node.manifest_message_id,
            ),
        )
        self._db.execute("DELETE FROM chunks WHERE inode = ?", (node.inode,))
        self._db.executemany(
            "INSERT INTO chunks (inode, idx, message_id, size, sha256) VALUES (?, ?, ?, ?, ?)",
            [
                (node.inode, chunk.index, chunk.message_id, chunk.size, chunk.sha256)
                for chunk in node.chunks
            ],
        )
        self._db.commit()

    def delete_node(self, inode: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM nodes WHERE inode = ?", (inode,))
            self._db.commit()

    def next_inode(self) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(inode), 1) + 1 AS value FROM nodes"
            ).fetchone()
        return int(row["value"])
