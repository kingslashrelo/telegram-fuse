from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .chunking import chunk_ranges
from .config import (
    DEFAULT_CONFIG_PATH,
    Config,
    ConfigError,
    default_config,
    ensure_directories,
    load_config,
    with_channel,
    write_config,
)
from .store import Store
from .telegram import TelegramAuthError, TelegramStorage, normalize_phone

__version__ = "0.1.0"


def _prompt(label: str, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    if not value and default is not None:
        return default
    return value


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.config).expanduser()
    base = default_config()
    try:
        current = load_config(path)
    except ConfigError:
        current = base
    api_id = _prompt("Telegram API ID", str(current.api_id or "") or None)
    api_hash = _prompt("Telegram API hash", current.api_hash or None)
    phone = _prompt("Phone number (international format, e.g. +919876543210)", current.phone or None)
    title = _prompt("Storage channel title", current.channel_title)
    mount = _prompt("Mount point", str(current.mountpoint))
    chunk_mb = _prompt("Chunk size in MB", str(current.chunk_size // (1024 * 1024)))
    try:
        parsed_id = int(api_id)
        parsed_chunk = int(chunk_mb)
        if parsed_id <= 0 or parsed_chunk <= 0 or not api_hash:
            raise ValueError
        parsed_phone = normalize_phone(phone) if phone else None
    except ValueError:
        print("API ID, API hash and chunk size must be valid", file=sys.stderr)
        return 1
    except TelegramAuthError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    config = Config(
        api_id=parsed_id,
        api_hash=api_hash,
        phone=parsed_phone,
        session=current.session,
        channel_id=current.channel_id,
        channel_title=title,
        mountpoint=Path(mount).expanduser(),
        chunk_size=parsed_chunk * 1024 * 1024,
        cache_dir=current.cache_dir,
    )
    ensure_directories(config)
    storage = TelegramStorage(config)
    try:
        channel_id = storage.login()
    except TelegramAuthError as exc:
        print(f"Login failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Login failed: {exc}", file=sys.stderr)
        return 1
    finally:
        storage.close()
    config = with_channel(config, channel_id)
    written = write_config(config, path)
    print(f"Saved {written}")
    print(f"Storage channel id: {channel_id}")
    return 0


def cmd_mount(args: argparse.Namespace) -> int:
    import pyfuse3
    import trio

    from .drive import Drive
    from .fuse import FuseDrive

    config = load_config(Path(args.config).expanduser())
    if args.mountpoint:
        config = Config(
            api_id=config.api_id,
            api_hash=config.api_hash,
            phone=config.phone,
            session=config.session,
            channel_id=config.channel_id,
            channel_title=config.channel_title,
            mountpoint=Path(args.mountpoint).expanduser(),
            chunk_size=config.chunk_size,
            cache_dir=config.cache_dir,
        )
    ensure_directories(config)
    if not config.channel_id:
        print("No storage channel configured. Run `telegram-fuse init` first.", file=sys.stderr)
        return 1
    storage = TelegramStorage(config)
    try:
        storage.ensure_channel()
        store = Store(config.cache_dir / "metadata.sqlite3")
        drive = Drive(config, storage, store)
        drive.load(scan=args.scan)
        operations = FuseDrive(drive)
        options = set(pyfuse3.default_options)
        options.add("fsname=telegram-fuse")
        pyfuse3.init(operations, str(config.mountpoint), options)
        try:
            trio.run(pyfuse3.main)
        finally:
            pyfuse3.close()
            drive.close()
    except KeyboardInterrupt:
        return 130
    finally:
        storage.close()
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    from .drive import Drive

    config = load_config(Path(args.config).expanduser())
    ensure_directories(config)
    storage = TelegramStorage(config)
    try:
        storage.ensure_channel()
        store = Store(config.cache_dir / "metadata.sqlite3")
        drive = Drive(config, storage, store)
        drive.load(scan=False)
        count = drive.scan_remote()
        drive.close()
        print(f"Imported {count} manifest(s)")
    finally:
        storage.close()
    return 0


def cmd_unmount(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config).expanduser())
    mountpoint = Path(args.mountpoint).expanduser() if args.mountpoint else config.mountpoint
    result = subprocess.run(["fusermount3", "-u", str(mountpoint)], check=False)
    return result.returncode


def cmd_info(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config).expanduser())
    print(f"API ID: {config.api_id}")
    print(f"Session: {config.session}")
    print(f"Channel: {config.channel_id}")
    print(f"Mount point: {config.mountpoint}")
    print(f"Chunk size: {config.chunk_size // (1024 * 1024)} MB")
    print(f"Cache: {config.cache_dir}")
    print(f"Chunk count for one full chunk: {len(chunk_ranges(config.chunk_size, config.chunk_size_bytes))}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="telegram-fuse", description="Telegram-backed FUSE drive")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Config file path")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="Log in and configure the storage channel")
    init.set_defaults(func=cmd_init)

    mount = sub.add_parser("mount", help="Mount the drive")
    mount.add_argument("mountpoint", nargs="?", help="Override the configured mount point")
    mount.add_argument("--scan", action="store_true", help="Rebuild metadata from Telegram manifests")
    mount.set_defaults(func=cmd_mount)

    scan = sub.add_parser("scan", help="Rebuild metadata from Telegram manifests")
    scan.set_defaults(func=cmd_scan)

    unmount = sub.add_parser("unmount", help="Unmount the drive")
    unmount.add_argument("mountpoint", nargs="?", help="Override the configured mount point")
    unmount.set_defaults(func=cmd_unmount)

    info = sub.add_parser("info", help="Show configuration")
    info.set_defaults(func=cmd_info)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
