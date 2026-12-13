from pathlib import Path

from telegram_fuse.config import Config, load_config, with_channel, write_config


def test_config_roundtrip(tmp_path: Path):
    path = tmp_path / "config.toml"
    config = Config(
        api_id=123,
        api_hash="hash",
        phone="+10000000000",
        session=tmp_path / "session",
        channel_id=None,
        channel_title="drive",
        mountpoint=tmp_path / "mnt",
        chunk_size=4 * 1024 * 1024,
        cache_dir=tmp_path / "cache",
    )
    write_config(config, path)
    loaded = load_config(path)
    assert loaded == config
    assert path.stat().st_mode & 0o777 == 0o600
    updated = with_channel(loaded, 99)
    assert updated.channel_id == 99


def test_config_empty_channel_and_phone(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(
        "[telegram]\n"
        "api_id = 1\n"
        'api_hash = "h"\n'
        'phone = ""\n'
        'channel_id = ""\n'
        "\n"
        "[drive]\n"
        'chunk_size_mb = 1\n',
        encoding="utf-8",
    )
    loaded = load_config(path)
    assert loaded.phone is None
    assert loaded.channel_id is None
