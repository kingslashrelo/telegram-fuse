from __future__ import annotations

import errno
import functools
import inspect
from typing import Any

import pyfuse3
import trio

from .drive import Drive


def _to_fuse_error(exc: Exception) -> pyfuse3.FUSEError:
    if isinstance(exc, FileNotFoundError):
        return pyfuse3.FUSEError(errno.ENOENT)
    if isinstance(exc, FileExistsError):
        return pyfuse3.FUSEError(errno.EEXIST)
    if isinstance(exc, PermissionError):
        return pyfuse3.FUSEError(errno.EACCES)
    if isinstance(exc, OSError) and exc.errno:
        return pyfuse3.FUSEError(exc.errno)
    return pyfuse3.FUSEError(errno.EIO)


def _guard_errors(fn: Any) -> Any:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except pyfuse3.FUSEError:
            raise
        except Exception as exc:
            raise _to_fuse_error(exc) from exc

    return wrapper


class _GuardedOperations(pyfuse3.Operations):
    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name, value in list(cls.__dict__.items()):
            if not name.startswith("_") and inspect.iscoroutinefunction(value):
                setattr(cls, name, _guard_errors(value))


class FuseDrive(_GuardedOperations):
    def __init__(self, drive: Drive):
        self.drive = drive

    async def lookup(self, parent_inode: int, name: bytes, ctx: Any) -> pyfuse3.EntryAttributes:
        del ctx
        return self.drive.lookup(parent_inode, name)

    async def getattr(self, inode: int, ctx: Any) -> pyfuse3.EntryAttributes:
        del ctx
        return self.drive.getattr(inode)

    async def setattr(
        self,
        inode: int,
        attr: pyfuse3.EntryAttributes,
        fields: pyfuse3.SetattrFields,
        fh: int | None,
        ctx: Any,
    ) -> pyfuse3.EntryAttributes:
        del ctx
        return await trio.to_thread.run_sync(self.drive.setattr, inode, attr, fields, fh)

    async def readdir(self, fh: int, start_id: int, token: pyfuse3.ReaddirToken) -> None:
        entries = self.drive.readdir_entries(fh)
        for index, (name, attr) in enumerate(entries):
            if index < start_id:
                continue
            if not pyfuse3.readdir_reply(token, name.encode("utf-8"), attr, index + 1):
                break

    async def open(self, inode: int, flags: int, ctx: Any) -> pyfuse3.FileInfo:
        del ctx
        fh = await trio.to_thread.run_sync(self.drive.open, inode, flags)
        return pyfuse3.FileInfo(fh=fh, direct_io=True, keep_cache=False)

    async def create(
        self,
        parent_inode: int,
        name: bytes,
        mode: int,
        flags: int,
        ctx: Any,
    ) -> tuple[pyfuse3.FileInfo, pyfuse3.EntryAttributes]:
        del flags, ctx
        fh, attrs = self.drive.create(parent_inode, name, mode)
        return pyfuse3.FileInfo(fh=fh, direct_io=True, keep_cache=False), attrs

    async def read(self, fh: int, off: int, size: int) -> bytes:
        return await trio.to_thread.run_sync(self.drive.read, fh, off, size)

    async def write(self, fh: int, off: int, buf: bytes) -> int:
        return await trio.to_thread.run_sync(self.drive.write, fh, off, buf)

    async def flush(self, fh: int) -> None:
        self.drive.flush(fh)

    async def fsync(self, fh: int, datasync: bool) -> None:
        await trio.to_thread.run_sync(self.drive.fsync, fh, datasync)

    async def release(self, fh: int) -> None:
        await trio.to_thread.run_sync(self.drive.release, fh)

    async def unlink(self, parent_inode: int, name: bytes, ctx: Any) -> None:
        del ctx
        await trio.to_thread.run_sync(self.drive.unlink, parent_inode, name)

    async def mkdir(self, parent_inode: int, name: bytes, mode: int, ctx: Any) -> pyfuse3.EntryAttributes:
        del mode, ctx
        return self.drive.mkdir(parent_inode, name)

    async def rmdir(self, parent_inode: int, name: bytes, ctx: Any) -> None:
        del ctx
        self.drive.rmdir(parent_inode, name)

    async def rename(
        self,
        parent_inode_old: int,
        name_old: bytes,
        parent_inode_new: int,
        name_new: bytes,
        flags: int,
        ctx: Any,
    ) -> None:
        del flags, ctx
        await trio.to_thread.run_sync(
            self.drive.rename, parent_inode_old, name_old, parent_inode_new, name_new
        )

    async def opendir(self, inode: int, ctx: Any) -> int:
        del ctx
        return self.drive.opendir(inode)

    async def releasedir(self, fh: int) -> None:
        self.drive.releasedir(fh)

    async def statfs(self, ctx: Any) -> pyfuse3.StatvfsData:
        del ctx
        return self.drive.statfs()

    async def access(self, inode: int, mode: int, ctx: Any) -> bool:
        del ctx
        return self.drive.access(inode, mode)

    async def forget(self, inode_list: list[tuple[int, int]]) -> None:
        self.drive.forget(inode_list)

    async def mknod(self, parent_inode: int, name: bytes, mode: int, rdev: int, ctx: Any) -> pyfuse3.EntryAttributes:
        del rdev, ctx
        fh, attrs = self.drive.create(parent_inode, name, mode)
        self.drive.release(fh)
        return attrs
