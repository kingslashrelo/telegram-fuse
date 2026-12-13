import os
from pathlib import Path

import pyfuse3

from telegram_fuse.config import Config
from telegram_fuse.drive import Drive
from telegram_fuse.store import Store


class FakeStorage:
    def __init__(self):
        self.next_id = 1
        self.data = {}
        self.names = {}
        self.manifests = []
        self.deleted = []

    def upload_chunk(self, path: Path, remote_name: str) -> int:
        message_id = self._id()
        self.data[message_id] = path.read_bytes()
        self.names[message_id] = remote_name
        return message_id

    def send_manifest(self, payload: dict, remote_name: str) -> int:
        message_id = self._id()
        self.manifests.append((message_id, remote_name, payload))
        return message_id

    def download_chunk(self, message_id: int, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.data[message_id])

    def delete_messages(self, message_ids: list[int]) -> None:
        for message_id in message_ids:
            self.deleted.append(message_id)
            self.data.pop(message_id, None)

    def scan_manifests(self) -> list[dict]:
        return [payload for _, _, payload in self.manifests]

    def _id(self) -> int:
        value = self.next_id
        self.next_id += 1
        return value


def make_drive(tmp_path: Path, chunk_size: int = 4) -> tuple[Drive, FakeStorage]:
    config = Config(
        api_id=1,
        api_hash="h",
        phone=None,
        session=tmp_path / "session",
        channel_id=1,
        channel_title="drive",
        mountpoint=tmp_path / "mnt",
        chunk_size=chunk_size,
        cache_dir=tmp_path / "cache",
    )
    storage = FakeStorage()
    store = Store(config.cache_dir / "metadata.sqlite3")
    drive = Drive(config, storage, store)
    drive.load()
    return drive, storage


def test_create_write_commit_and_read(tmp_path: Path):
    drive, storage = make_drive(tmp_path)
    fh, attrs = drive.create(pyfuse3.ROOT_INODE, b"hello.txt", 0o644)
    assert attrs.st_size == 0
    assert drive.write(fh, 0, b"abcdefghij") == 10
    drive.release(fh)
    assert attrs.st_ino in drive.nodes
    assert drive.getattr(attrs.st_ino).st_size == 10
    assert len(storage.data) == 3
    assert [storage.data[key] for key in sorted(storage.data)] == [b"abcd", b"efgh", b"ij"]
    assert len(storage.manifests) == 1
    manifest = storage.manifests[0][2]
    assert manifest["path"] == "hello.txt"
    assert manifest["size"] == 10
    handle = drive.open(attrs.st_ino, os.O_RDONLY)
    assert drive.read(handle, 1, 6) == b"bcdefg"
    drive.release(handle)
    drive.close()


def test_manifest_import_rebuilds_tree(tmp_path: Path):
    drive, storage = make_drive(tmp_path)
    storage.data[21] = b"data"
    payload = {
        "format": "telegram-fuse/v1",
        "uid": "uid-1",
        "path": "docs/readme.txt",
        "size": 4,
        "mtime": 5.0,
        "chunks": [{"index": 0, "message_id": 21, "size": 4, "sha256": "x"}],
        "_manifest_message_id": 20,
    }
    assert drive._import_manifest(payload) == 1
    docs = drive.lookup(pyfuse3.ROOT_INODE, b"docs")
    file = drive.lookup(docs.st_ino, b"readme.txt")
    assert file.st_size == 4
    assert drive._path(drive.nodes[file.st_ino]) == "docs/readme.txt"
    drive.close()


def test_manifest_import_ignores_older_manifest(tmp_path: Path):
    drive, _ = make_drive(tmp_path)
    newer = {
        "format": "telegram-fuse/v1",
        "uid": "uid-1",
        "path": "hello.txt",
        "size": 4,
        "mtime": 5.0,
        "chunks": [{"index": 0, "message_id": 21, "size": 4, "sha256": "new"}],
        "_manifest_message_id": 20,
    }
    older = {
        "format": "telegram-fuse/v1",
        "uid": "uid-1",
        "path": "hello.txt",
        "size": 4,
        "mtime": 4.0,
        "chunks": [{"index": 0, "message_id": 10, "size": 4, "sha256": "old"}],
        "_manifest_message_id": 5,
    }
    assert drive._import_manifest(newer) == 1
    assert drive._import_manifest(older) == 0
    node = drive._node(drive.by_uid["uid-1"])
    assert node.chunks[0].message_id == 21
    assert node.manifest_message_id == 20
    drive.close()


def test_manifest_import_ignores_older_manifest_at_same_path(tmp_path: Path):
    drive, _ = make_drive(tmp_path)
    newer = {
        "format": "telegram-fuse/v1",
        "uid": "uid-new",
        "path": "hello.txt",
        "size": 4,
        "mtime": 5.0,
        "chunks": [{"index": 0, "message_id": 21, "size": 4, "sha256": "new"}],
        "_manifest_message_id": 20,
    }
    older = {
        "format": "telegram-fuse/v1",
        "uid": "uid-old",
        "path": "hello.txt",
        "size": 4,
        "mtime": 4.0,
        "chunks": [{"index": 0, "message_id": 10, "size": 4, "sha256": "old"}],
        "_manifest_message_id": 5,
    }
    assert drive._import_manifest(newer) == 1
    assert drive._import_manifest(older) == 0
    node = drive.lookup(pyfuse3.ROOT_INODE, b"hello.txt")
    assert drive._node(node.st_ino).uid == "uid-new"
    drive.close()
