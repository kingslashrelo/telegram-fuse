from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path


class ConfigError(RuntimeError):
    pass


DEFAULT_CONFIG_PATH = Path("~/.config/telegram-fuse/config.toml").expanduser()
DEFAULT_SESSION_PATH = Path("~/.local/state/telegram-fuse/telegram.session").expanduser()
DEFAULT_CACHE_DIR = Path("~/.cache/telegram-fuse").expanduser()
DEFAULT_MOUNT = Path("~/TelegramDrive").expanduser()


@dataclass(frozen=True, slots=True)
class Config:
    api_id: int
    api_hash: str
    phone: str | None
    session: Path
    channel_id: int | None
    channel_title: str
    mountpoint: Path
    chunk_size: int
    cache_dir: Path

    @property
    def chunk_size_bytes(self) -> int:
        return self.chunk_size


def default_config() -> Config:
    return Config(
        api_id=0,
        api_hash="",
        phone=None,
        session=DEFAULT_SESSION_PATH,
        channel_id=None,
        channel_title="telegram-fuse",
        mountpoint=DEFAULT_MOUNT,
        chunk_size=512 * 1024 * 1024,
        cache_dir=DEFAULT_CACHE_DIR,
    )


def load_config(path: Path | None = None) -> Config:
    config_path = (path or DEFAULT_CONFIG_PATH).expanduser()
    if not config_path.exists():
        raise ConfigError(f"Config not found: {config_path}. Run `telegram-fuse init` first.")
    with config_path.open("rb") as handle:
        data = tomllib.load(handle)
    telegram = data.get("telegram", {})
    drive = data.get("drive", {})
    try:
        api_id = int(telegram["api_id"])
        api_hash = str(telegram["api_hash"]).strip()
        if api_id <= 0 or not api_hash:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError("telegram.api_id and telegram.api_hash are required") from exc
    raw_channel = telegram.get("channel_id")
    if raw_channel in (None, "", 0, "0"):
        channel_id = None
    else:
        try:
            channel_id = int(raw_channel)
        except (TypeError, ValueError) as exc:
            raise ConfigError("telegram.channel_id must be an integer") from exc
    raw_phone = telegram.get("phone")
    phone = str(raw_phone).strip() if raw_phone else None
    try:
        chunk_size_mb = int(drive.get("chunk_size_mb", 512))
    except (TypeError, ValueError) as exc:
        raise ConfigError("drive.chunk_size_mb must be an integer") from exc
    if chunk_size_mb <= 0:
        raise ConfigError("drive.chunk_size_mb must be positive")
    return Config(
        api_id=api_id,
        api_hash=api_hash,
        phone=phone,
        session=Path(telegram.get("session", str(DEFAULT_SESSION_PATH))).expanduser(),
        channel_id=channel_id,
        channel_title=str(telegram.get("channel_title", "telegram-fuse")),
        mountpoint=Path(drive.get("mountpoint", str(DEFAULT_MOUNT))).expanduser(),
        chunk_size=chunk_size_mb * 1024 * 1024,
        cache_dir=Path(drive.get("cache_dir", str(DEFAULT_CACHE_DIR))).expanduser(),
    )


def write_config(config: Config, path: Path | None = None) -> Path:
    config_path = (path or DEFAULT_CONFIG_PATH).expanduser()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.parent.chmod(0o700)
    phone = "" if config.phone is None else config.phone
    channel_id = "" if config.channel_id is None else str(config.channel_id)
    q = json.dumps
    content = (
        "[telegram]\n"
        f"api_id = {config.api_id}\n"
        f'api_hash = {q(config.api_hash)}\n'
        f'phone = {q(phone)}\n'
        f'session = {q(str(config.session))}\n'
        f'channel_id = {q(channel_id)}\n'
        f'channel_title = {q(config.channel_title)}\n'
        "\n"
        "[drive]\n"
        f'mountpoint = {q(str(config.mountpoint))}\n'
        f"chunk_size_mb = {config.chunk_size // (1024 * 1024)}\n"
        f'cache_dir = {q(str(config.cache_dir))}\n'
    )
    config_path.write_text(content, encoding="utf-8")
    config_path.chmod(0o600)
    return config_path


def ensure_directories(config: Config) -> None:
    config.session.parent.mkdir(parents=True, exist_ok=True)
    config.session.parent.chmod(0o700)
    config.cache_dir.mkdir(parents=True, exist_ok=True)
    config.cache_dir.chmod(0o700)
    (config.cache_dir / "chunks").mkdir(parents=True, exist_ok=True)
    (config.cache_dir / "chunks").chmod(0o700)
    (config.cache_dir / "staging").mkdir(parents=True, exist_ok=True)
    (config.cache_dir / "staging").chmod(0o700)
    config.mountpoint.mkdir(parents=True, exist_ok=True)


def with_channel(config: Config, channel_id: int) -> Config:
    return replace(config, channel_id=channel_id)
