import asyncio
from types import SimpleNamespace

import pytest

from telegram_fuse.telegram import (
    AsyncRunner,
    TelegramAuthError,
    TelegramStorage,
    normalize_phone,
)


def test_normalize_phone_accepts_country_code_and_formatting():
    assert normalize_phone("+91 98765-43210") == "+919876543210"
    assert normalize_phone("00 91 98765 43210") == "+919876543210"


@pytest.mark.parametrize("value", ["", "919876543210", "+", "++919876543210"])
def test_normalize_phone_rejects_missing_international_prefix(value: str):
    with pytest.raises(TelegramAuthError):
        normalize_phone(value)


def test_async_runner_runs_coroutines():
    runner = AsyncRunner()
    try:
        assert runner.run(asyncio.sleep(0, result=42)) == 42
    finally:
        runner.stop()


def test_storage_secures_session_file(tmp_path):
    session = tmp_path / "telegram.session"
    session.write_text("")
    session.chmod(0o644)
    storage = TelegramStorage(SimpleNamespace(channel_id=None, session=session))
    try:
        storage._secure_session()
    finally:
        storage.runner.stop()
    assert session.stat().st_mode & 0o777 == 0o600


def test_close_awaits_async_disconnect():
    class FakeClient:
        disconnected = False

        async def disconnect(self):
            self.disconnected = True

    storage = TelegramStorage(SimpleNamespace(channel_id=None))
    client = FakeClient()
    storage.client = client
    storage.close()
    assert client.disconnected
