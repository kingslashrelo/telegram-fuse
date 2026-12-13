from __future__ import annotations

import errno
import logging
import os
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyfuse3

from .chunking import chunk_ranges, sha256_file
from .config import Config
from .models import Chunk, Node
from .store import Store
from .telegram import CHUNK_PREFIX, MANIFEST_PREFIX, MANIFEST_SUFFIX, TelegramStorage

ROOT_INODE = pyfuse3.ROOT_INODE
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Handle:
    node: Node
    fd: int | None
    staging: Path | None
    dirty: bool
    writable: bool
    is_dir: bool = False


class Drive:
    def __init__(self, config: Config, storage: TelegramStorage, store: Store):
        self.config = config
        self.storage = storage
        self.store = store
        self.nodes: dict[int, Node] = {}
        self.children: dict[int, dict[str, int]] = {}
        self.by_uid: dict[str, int] = {}
        self.handles: dict[int, Handle] = {}
        self.next_fh = 1
        self.staging_dir = config.cache_dir / "staging"
        self.chunk_dir = config.cache_dir / "chunks"

    def load(self, scan: bool = False) -> None:
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.chunk_dir.mkdir(parents=True, exist_ok=True)
        for stale in self.staging_dir.glob("*.data"):
            stale.unlink(missing_ok=True)
        for node in self.store.load_nodes():
            self.nodes[node.inode] = node
        if ROOT_INODE not in self.nodes:
            root = Node(
                inode=ROOT_INODE,
                parent=ROOT_INODE,
                name="",
                is_dir=True,
                size=0,
                mtime=time.time(),
                uid=uuid.uuid4().hex,
            )
            self.nodes[root.inode] = root
            self.store.save_node(root)
        self._reindex()
        if scan and len(self.nodes) == 1:
            self.scan_remote()

    def _reindex(self) -> None:
        self.children.clear()
        self.by_uid.clear()
        for node in self.nodes.values():
            self.by_uid[node.uid] = node.inode
            if node.inode != ROOT_INODE:
                self.children.setdefault(node.parent, {})[node.name] = node.inode

    def close(self) -> None:
        for handle in list(self.handles.values()):
            if handle.fd is not None:
                try:
                    os.close(handle.fd)
                except OSError:
                    pass
        self.handles.clear()
        self.store.close()

    def _node(self, inode: int) -> Node:
        node = self.nodes.get(inode)
        if node is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        return node

    def _dir(self, inode: int) -> Node:
        node = self._node(inode)
        if not node.is_dir:
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        return node

    def _child(self, parent: int, name: str) -> Node:
        child_inode = self.children.get(parent, {}).get(name)
        if child_inode is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        return self._node(child_inode)

    def _new_node(self, parent: int, name: str, is_dir: bool, size: int = 0) -> Node:
        node = Node(
            inode=self.store.next_inode(),
            parent=parent,
            name=name,
            is_dir=is_dir,
            size=size,
            mtime=time.time(),
            uid=uuid.uuid4().hex,
        )
        self.nodes[node.inode] = node
        self.by_uid[node.uid] = node.inode
        if node.inode != ROOT_INODE:
            self.children.setdefault(node.parent, {})[node.name] = node.inode
        return node

    def _persist(self, node: Node) -> None:
        self.store.save_node(node)

    def _remove(self, node: Node) -> None:
        self.nodes.pop(node.inode, None)
        self.by_uid.pop(node.uid, None)
        self.children.get(node.parent, {}).pop(node.name, None)
        self.children.pop(node.inode, None)
        self.store.delete_node(node.inode)

    def _path(self, node: Node) -> str:
        if node.inode == ROOT_INODE:
            return ""
        parts = [node.name]
        current = node
        while current.parent != ROOT_INODE:
            current = self._node(current.parent)
            parts.append(current.name)
        return "/".join(reversed(parts))

    def _attrs(self, node: Node) -> pyfuse3.EntryAttributes:
        attr = pyfuse3.EntryAttributes()
        mtime_ns = int(node.mtime * 1_000_000_000)
        attr.st_ino = node.inode
        attr.st_mode = (stat.S_IFDIR | 0o755) if node.is_dir else (stat.S_IFREG | 0o644)
        attr.st_nlink = 2 if node.is_dir else 1
        attr.st_uid = os.getuid()
        attr.st_gid = os.getgid()
        attr.st_rdev = 0
        attr.st_size = node.size
        attr.st_blksize = 4096
        attr.st_blocks = (node.size + 511) // 512
        attr.st_atime_ns = mtime_ns
        attr.st_mtime_ns = mtime_ns
        attr.st_ctime_ns = mtime_ns
        attr.st_birthtime_ns = mtime_ns
        attr.entry_timeout = 1.0
        attr.attr_timeout = 1.0
        attr.generation = 0
        return attr

    def lookup(self, parent_inode: int, name: bytes) -> pyfuse3.EntryAttributes:
        text = name.decode("utf-8", "surrogateescape")
        parent = self._dir(parent_inode)
        if text == ".":
            return self._attrs(parent)
        if text == "..":
            return self._attrs(self._node(parent.parent))
        return self._attrs(self._child(parent_inode, text))

    def getattr(self, inode: int) -> pyfuse3.EntryAttributes:
        return self._attrs(self._node(inode))

    def readdir_entries(self, fh: int) -> list[tuple[str, pyfuse3.EntryAttributes]]:
        handle = self._handle(fh)
        if not handle.node.is_dir:
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        node = handle.node
        parent = self._node(node.parent)
        entries: list[tuple[str, pyfuse3.EntryAttributes]] = [
            (".", self._attrs(node)),
            ("..", self._attrs(parent)),
        ]
        for name in sorted(self.children.get(node.inode, {})):
            entries.append((name, self._attrs(self._child(node.inode, name))))
        return entries

    def opendir(self, inode: int) -> int:
        node = self._dir(inode)
        fh = self._new_fh()
        self.handles[fh] = Handle(node=node, fd=None, staging=None, dirty=False, writable=False, is_dir=True)
        return fh

    def releasedir(self, fh: int) -> None:
        self.handles.pop(fh, None)

    def open(self, inode: int, flags: int) -> int:
        node = self._node(inode)
        if node.is_dir:
            raise pyfuse3.FUSEError(errno.EISDIR)
        writable = bool(flags & (os.O_WRONLY | os.O_RDWR))
        fd = None
        staging = None
        if writable:
            staging = self._stage(node)
            fd = os.open(staging, os.O_RDWR)
        fh = self._new_fh()
        self.handles[fh] = Handle(node=node, fd=fd, staging=staging, dirty=False, writable=writable)
        return fh

    def create(self, parent_inode: int, name: bytes, mode: int) -> tuple[int, pyfuse3.EntryAttributes]:
        parent = self._dir(parent_inode)
        text = self._valid_name(name)
        if text in self.children.get(parent.inode, {}):
            raise pyfuse3.FUSEError(errno.EEXIST)
        node = self._new_node(parent.inode, text, is_dir=False)
        staging = self.staging_dir / f"{node.inode}.data"
        fd = os.open(staging, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        self._persist(node)
        fh = self._new_fh()
        self.handles[fh] = Handle(node=node, fd=fd, staging=staging, dirty=True, writable=True)
        return fh, self._attrs(node)

    def read(self, fh: int, offset: int, size: int) -> bytes:
        handle = self._handle(fh)
        if offset < 0 or size < 0:
            raise pyfuse3.FUSEError(errno.EINVAL)
        if handle.node.is_dir:
            raise pyfuse3.FUSEError(errno.EISDIR)
        if handle.fd is not None:
            return os.pread(handle.fd, size, offset)
        return self._read_remote(handle.node, offset, size)

    def write(self, fh: int, offset: int, data: bytes) -> int:
        handle = self._handle(fh)
        if not handle.writable or handle.fd is None:
            raise pyfuse3.FUSEError(errno.EBADF)
        written = os.pwrite(handle.fd, data, offset)
        end = offset + written
        handle.node.size = max(handle.node.size, end)
        handle.node.mtime = time.time()
        handle.dirty = True
        return written

    def flush(self, fh: int) -> None:
        self._handle(fh)

    def fsync(self, fh: int, datasync: bool) -> None:
        del datasync
        handle = self._handle(fh)
        if handle.dirty:
            self._commit(handle)

    def release(self, fh: int) -> None:
        handle = self.handles.pop(fh)
        if handle.fd is not None:
            try:
                os.close(handle.fd)
            finally:
                handle.fd = None
        if handle.dirty:
            self._commit(handle)
        if handle.staging is not None and not any(
            other is not handle and other.node.inode == handle.node.inode and other.staging is not None
            for other in self.handles.values()
        ):
            handle.staging.unlink(missing_ok=True)

    def unlink(self, parent_inode: int, name: bytes) -> None:
        parent = self._dir(parent_inode)
        text = self._valid_name(name)
        node = self._child(parent.inode, text)
        if node.is_dir:
            raise pyfuse3.FUSEError(errno.EISDIR)
        if any(handle.node.inode == node.inode for handle in self.handles.values()):
            raise pyfuse3.FUSEError(errno.EBUSY)
        remote_ids = [value for value in [node.manifest_message_id] if value is not None]
        remote_ids.extend(chunk.message_id for chunk in node.chunks)
        if remote_ids:
            self.storage.delete_messages(remote_ids)
        (self.staging_dir / f"{node.inode}.data").unlink(missing_ok=True)
        self._remove(node)

    def mkdir(self, parent_inode: int, name: bytes) -> pyfuse3.EntryAttributes:
        parent = self._dir(parent_inode)
        text = self._valid_name(name)
        if text in self.children.get(parent.inode, {}):
            raise pyfuse3.FUSEError(errno.EEXIST)
        node = self._new_node(parent.inode, text, is_dir=True)
        self._persist(node)
        return self._attrs(node)

    def rmdir(self, parent_inode: int, name: bytes) -> None:
        parent = self._dir(parent_inode)
        text = self._valid_name(name)
        node = self._child(parent.inode, text)
        if not node.is_dir:
            raise pyfuse3.FUSEError(errno.ENOTDIR)
        if self.children.get(node.inode):
            raise pyfuse3.FUSEError(errno.ENOTEMPTY)
        self._remove(node)

    def rename(self, old_parent: int, old_name: bytes, new_parent: int, new_name: bytes) -> None:
        parent_old = self._dir(old_parent)
        parent_new = self._dir(new_parent)
        old_text = self._valid_name(old_name)
        new_text = self._valid_name(new_name)
        node = self._child(parent_old.inode, old_text)
        if parent_old.inode == parent_new.inode and old_text == new_text:
            return
        if new_text in self.children.get(parent_new.inode, {}):
            raise pyfuse3.FUSEError(errno.EEXIST)
        self.children.get(parent_old.inode, {}).pop(old_text, None)
        node.parent = parent_new.inode
        node.name = new_text
        node.mtime = time.time()
        self.children.setdefault(parent_new.inode, {})[new_text] = node.inode
        self._persist(node)
        if node.is_dir:
            for descendant in self._descendants(node):
                if not descendant.is_dir:
                    self._send_manifest(descendant)
        else:
            self._send_manifest(node)

    def setattr(
        self,
        inode: int,
        attr: pyfuse3.EntryAttributes,
        fields: pyfuse3.SetattrFields,
        fh: int | None,
    ) -> pyfuse3.EntryAttributes:
        node = self._node(inode)
        changed = False
        if fields.update_size:
            staging = self._stage(node)
            if fh is not None and fh in self.handles:
                handle = self.handles[fh]
                if handle.fd is None:
                    handle.staging = staging
                    handle.fd = os.open(staging, os.O_RDWR)
                    handle.writable = True
                os.ftruncate(handle.fd, attr.st_size)
                handle.dirty = True
            else:
                os.truncate(staging, attr.st_size)
                node.size = attr.st_size
                node.mtime = time.time()
                self._persist(node)
                self._commit_path(node, staging)
                staging.unlink(missing_ok=True)
            node.size = attr.st_size
            changed = True
        if fields.update_mtime:
            node.mtime = attr.st_mtime_ns / 1_000_000_000
            changed = True
        if fields.update_atime or fields.update_ctime:
            changed = True
        if changed:
            self._persist(node)
        return self._attrs(node)

    def statfs(self) -> pyfuse3.StatvfsData:
        stats = pyfuse3.StatvfsData()
        block = 4096
        total = 1024 * 1024 * 1024 * 1024
        stats.f_bsize = block
        stats.f_frsize = block
        stats.f_blocks = total // block
        stats.f_bfree = total // block
        stats.f_bavail = total // block
        stats.f_files = 1_000_000
        stats.f_ffree = 1_000_000
        stats.f_favail = 1_000_000
        stats.f_namemax = 255
        return stats

    def access(self, inode: int, mode: int) -> bool:
        del mode
        self._node(inode)
        return True

    def forget(self, inode_list: list[tuple[int, int]]) -> None:
        del inode_list

    def scan_remote(self) -> int:
        count = 0
        for payload in self.storage.scan_manifests():
            count += self._import_manifest(payload)
        return count

    def _import_manifest(self, payload: dict[str, Any]) -> int:
        path = str(payload.get("path", "")).strip("/")
        uid = str(payload.get("uid", "")).strip()
        if not path or not uid:
            return 0
        manifest_id = int(payload.get("_manifest_message_id") or 0)
        existing_inode = self.by_uid.get(uid)
        if existing_inode is not None:
            existing = self._node(existing_inode)
            if (
                manifest_id
                and existing.manifest_message_id
                and manifest_id <= existing.manifest_message_id
            ):
                return 0
        parts = [part for part in path.split("/") if part and part not in (".", "..")]
        if not parts:
            return 0
        parent = ROOT_INODE
        for part in parts[:-1]:
            existing = self.children.get(parent, {}).get(part)
            if existing is None:
                directory = self._new_node(parent, part, is_dir=True)
                self._persist(directory)
                parent = directory.inode
            else:
                parent = existing
        name = parts[-1]
        chunks = [
            Chunk(
                index=int(item["index"]),
                message_id=int(item["message_id"]),
                size=int(item["size"]),
                sha256=str(item["sha256"]),
            )
            for item in payload.get("chunks", [])
        ]
        if existing_inode is None:
            path_inode = self.children.get(parent, {}).get(name)
            if path_inode is not None:
                path_node = self._node(path_inode)
                if (
                    not path_node.manifest_message_id
                    or not manifest_id
                    or manifest_id <= path_node.manifest_message_id
                ):
                    return 0
                self._remove(path_node)
            node = self._new_node(parent, name, is_dir=False)
            self.by_uid.pop(node.uid, None)
            node.uid = uid
            self.by_uid[uid] = node.inode
        else:
            node = self._node(existing_inode)
            self.children.get(node.parent, {}).pop(node.name, None)
            node.parent = parent
            node.name = name
            self.children.setdefault(parent, {})[name] = node.inode
        node.size = int(payload.get("size", 0))
        node.mtime = float(payload.get("mtime", time.time()))
        node.chunks = chunks
        node.manifest_message_id = manifest_id or None
        self._persist(node)
        return 1

    def _read_remote(self, node: Node, offset: int, size: int) -> bytes:
        if offset >= node.size or size == 0:
            return b""
        result = bytearray()
        end = min(node.size, offset + size)
        position = offset
        chunk_start = 0
        for chunk in node.chunks:
            chunk_end = chunk_start + chunk.size
            if chunk_end <= position:
                chunk_start = chunk_end
                continue
            if chunk_start >= end:
                break
            path = self._ensure_chunk(chunk)
            read_offset = max(0, position - chunk_start)
            read_size = min(chunk_end, end) - max(chunk_start, position)
            with path.open("rb") as handle:
                handle.seek(read_offset)
                result.extend(handle.read(read_size))
            position += read_size
            chunk_start = chunk_end
        if len(result) != end - offset:
            raise pyfuse3.FUSEError(errno.EIO)
        return bytes(result)

    def _ensure_chunk(self, chunk: Chunk) -> Path:
        path = self.chunk_dir / f"{chunk.message_id}.bin"
        if path.exists():
            if sha256_file(path) == chunk.sha256:
                return path
            path.unlink()
        self.storage.download_chunk(chunk.message_id, path)
        path.chmod(0o600)
        if sha256_file(path) != chunk.sha256:
            path.unlink(missing_ok=True)
            raise pyfuse3.FUSEError(errno.EIO)
        return path

    def _stage(self, node: Node) -> Path:
        staging = self.staging_dir / f"{node.inode}.data"
        if staging.exists():
            return staging
        staging.parent.mkdir(parents=True, exist_ok=True)
        with staging.open("wb") as target:
            for chunk in sorted(node.chunks, key=lambda value: value.index):
                source = self._ensure_chunk(chunk)
                with source.open("rb") as handle:
                    while True:
                        block = handle.read(1024 * 1024)
                        if not block:
                            break
                        target.write(block)
        staging.chmod(0o600)
        return staging

    def _commit(self, handle: Handle) -> None:
        if handle.staging is None:
            raise pyfuse3.FUSEError(errno.EIO)
        self._commit_path(handle.node, handle.staging)
        handle.dirty = False

    def _commit_path(self, node: Node, staging: Path) -> None:
        size = staging.stat().st_size
        ranges = chunk_ranges(size, self.config.chunk_size_bytes)
        uploaded: list[tuple[int, Chunk]] = []
        new_chunk_ids: list[int] = []
        try:
            for index, offset, length in ranges:
                temp = self.staging_dir / f"upload-{node.uid}-{index}.part"
                with staging.open("rb") as source:
                    source.seek(offset)
                    with temp.open("wb") as target:
                        remaining = length
                        while remaining > 0:
                            block = source.read(min(1024 * 1024, remaining))
                            if not block:
                                break
                            target.write(block)
                            remaining -= len(block)
                digest = sha256_file(temp)
                remote_name = f"{CHUNK_PREFIX}{node.uid}-{index}.part"
                message_id = self.storage.upload_chunk(temp, remote_name)
                temp.unlink(missing_ok=True)
                chunk = Chunk(index=index, message_id=message_id, size=length, sha256=digest)
                uploaded.append((message_id, chunk))
                new_chunk_ids.append(message_id)
            old_manifest = node.manifest_message_id
            old_chunks = [chunk.message_id for chunk in node.chunks]
            node.size = size
            node.mtime = time.time()
            node.chunks = [chunk for _, chunk in uploaded]
            manifest_id = self.storage.send_manifest(
                self._manifest_payload(node), f"{MANIFEST_PREFIX}{node.uid}{MANIFEST_SUFFIX}"
            )
            node.manifest_message_id = manifest_id
            self._persist(node)
            self.storage.delete_messages(
                [value for value in [old_manifest] if value is not None] + old_chunks
            )
        except Exception:
            if new_chunk_ids:
                try:
                    self.storage.delete_messages(new_chunk_ids)
                except Exception:
                    logger.warning("Could not remove uploaded chunks after a failed commit", exc_info=True)
            raise

    def _manifest_payload(self, node: Node) -> dict[str, Any]:
        return {
            "format": "telegram-fuse/v1",
            "uid": node.uid,
            "path": self._path(node),
            "size": node.size,
            "mtime": node.mtime,
            "chunks": [
                {
                    "index": chunk.index,
                    "message_id": chunk.message_id,
                    "size": chunk.size,
                    "sha256": chunk.sha256,
                }
                for chunk in sorted(node.chunks, key=lambda value: value.index)
            ],
        }

    def _send_manifest(self, node: Node) -> None:
        if node.is_dir:
            return
        old_manifest = node.manifest_message_id
        manifest_id = self.storage.send_manifest(
            self._manifest_payload(node), f"{MANIFEST_PREFIX}{node.uid}{MANIFEST_SUFFIX}"
        )
        node.manifest_message_id = manifest_id
        self._persist(node)
        if old_manifest is not None and old_manifest != manifest_id:
            try:
                self.storage.delete_messages([old_manifest])
            except Exception:
                logger.warning("Could not remove the previous manifest message", exc_info=True)

    def _descendants(self, node: Node) -> list[Node]:
        result: list[Node] = []
        stack = list(self.children.get(node.inode, {}).values())
        while stack:
            inode = stack.pop()
            child = self._node(inode)
            result.append(child)
            stack.extend(self.children.get(child.inode, {}).values())
        return result

    def _handle(self, fh: int) -> Handle:
        handle = self.handles.get(fh)
        if handle is None:
            raise pyfuse3.FUSEError(errno.EBADF)
        return handle

    def _new_fh(self) -> int:
        fh = self.next_fh
        self.next_fh += 1
        return fh

    def _valid_name(self, name: bytes) -> str:
        text = name.decode("utf-8", "surrogateescape")
        if not text or text in (".", "..") or "/" in text or "\x00" in text:
            raise pyfuse3.FUSEError(errno.EINVAL)
        return text
