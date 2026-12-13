from __future__ import annotations

import asyncio
import getpass
import json
import logging
import threading
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.tl.functions.channels import CreateChannelRequest
from telethon.tl.types import Channel, DocumentAttributeFilename, PeerChannel

from .config import Config

logger = logging.getLogger(__name__)

MANIFEST_PREFIX = "telegram-fuse-manifest-"
MANIFEST_SUFFIX = ".json"
CHUNK_PREFIX = "telegram-fuse-chunk-"


class TelegramAuthError(RuntimeError):
    pass


def normalize_phone(value: str) -> str:
    raw = value.strip()
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    cleaned = "".join(char for char in raw if char not in " -().")
    if (
        not cleaned.startswith("+")
        or cleaned.count("+") != 1
        or not cleaned[1:].isdigit()
    ):
        raise TelegramAuthError(
            "Phone number must be in international format, e.g. +919876543210"
        )
    return cleaned


class AsyncRunner:
    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="telegram-fuse-asyncio", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro: Any) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result()

    def stop(self) -> None:
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        if not self._loop.is_closed():
            self._loop.close()


class TelegramStorage:
    def __init__(self, config: Config):
        self.config = config
        self.runner = AsyncRunner()
        self.client: TelegramClient | None = None
        self._channel_id = config.channel_id

    def _client(self) -> TelegramClient:
        if self.client is None:
            self.client = TelegramClient(
                str(self.config.session), self.config.api_id, self.config.api_hash
            )
        return self.client

    def login(self) -> int:
        return self.runner.run(self._login())

    def _secure_session(self) -> None:
        try:
            self.config.session.chmod(0o600)
        except FileNotFoundError:
            pass

    async def _login(self) -> int:
        client = self._client()
        await client.connect()
        self._secure_session()
        if not await client.is_user_authorized():
            if not self.config.phone:
                raise TelegramAuthError("A phone number is required for first login")
            phone = normalize_phone(self.config.phone)
            await client.send_code_request(phone)
            code = await asyncio.to_thread(input, "Telegram code: ")
            try:
                await client.sign_in(phone, code)
            except SessionPasswordNeededError:
                password = await asyncio.to_thread(getpass.getpass, "Telegram 2FA password: ")
                await client.sign_in(password=password)
        return await self._ensure_channel()

    def ensure_channel(self) -> int:
        return self.runner.run(self._ensure_channel())

    async def _ensure_channel(self) -> int:
        client = self._client()
        await client.connect()
        self._secure_session()
        if not await client.is_user_authorized():
            raise TelegramAuthError("Not logged in. Run `telegram-fuse init` first.")
        if self._channel_id is not None:
            try:
                entity = await client.get_entity(PeerChannel(int(self._channel_id)))
                if isinstance(entity, Channel):
                    return int(self._channel_id)
            except Exception:
                logger.warning("Stored channel is unavailable; creating a new one", exc_info=True)
            self._channel_id = None
        result = await client(
            CreateChannelRequest(
                title=self.config.channel_title,
                about="telegram-fuse storage channel",
                megagroup=False,
            )
        )
        channel = result.chats[0]
        self._channel_id = int(channel.id)
        return self._channel_id

    def _entity(self) -> PeerChannel:
        if self._channel_id is None:
            raise TelegramAuthError("Storage channel is not initialized")
        return PeerChannel(int(self._channel_id))

    def upload_chunk(self, path: Path, remote_name: str) -> int:
        return self.runner.run(self._upload_chunk(path, remote_name))

    async def _upload_chunk(self, path: Path, remote_name: str) -> int:
        client = self._client()
        message = await client.send_file(
            self._entity(),
            str(path),
            caption="telegram-fuse chunk",
            force_document=True,
            attributes=[DocumentAttributeFilename(remote_name)],
        )
        return int(message.id)

    def send_manifest(self, payload: dict[str, Any], remote_name: str) -> int:
        return self.runner.run(self._send_manifest(payload, remote_name))

    async def _send_manifest(self, payload: dict[str, Any], remote_name: str) -> int:
        client = self._client()
        temp_path = self.config.cache_dir / "staging" / remote_name
        temp_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        try:
            message = await client.send_file(
                self._entity(),
                str(temp_path),
                caption="telegram-fuse manifest",
                force_document=True,
                attributes=[DocumentAttributeFilename(remote_name)],
                )
            return int(message.id)
        finally:
            temp_path.unlink(missing_ok=True)

    def download_chunk(self, message_id: int, path: Path) -> None:
        self.runner.run(self._download_chunk(message_id, path))

    async def _download_chunk(self, message_id: int, path: Path) -> None:
        client = self._client()
        message = await client.get_messages(self._entity(), ids=int(message_id))
        if message is None:
            raise FileNotFoundError(f"Telegram message {message_id} not found")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".part")
        await client.download_media(message, file=str(temp))
        temp.replace(path)

    def delete_messages(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        self.runner.run(self._delete_messages(message_ids))

    async def _delete_messages(self, message_ids: list[int]) -> None:
        await self._client().delete_messages(
            self._entity(), [int(value) for value in message_ids]
        )

    def scan_manifests(self) -> list[dict[str, Any]]:
        return self.runner.run(self._scan_manifests())

    async def _scan_manifests(self) -> list[dict[str, Any]]:
        client = self._client()
        manifests: list[dict[str, Any]] = []
        async for message in client.iter_messages(self._entity()):
            name = self._document_name(message)
            if not name or not name.startswith(MANIFEST_PREFIX) or not name.endswith(MANIFEST_SUFFIX):
                continue
            temp = self.config.cache_dir / "staging" / name
            temp.parent.mkdir(parents=True, exist_ok=True)
            await client.download_media(message, file=str(temp))
            try:
                payload = json.loads(temp.read_text(encoding="utf-8"))
                payload["_manifest_message_id"] = int(message.id)
                manifests.append(payload)
            finally:
                temp.unlink(missing_ok=True)
        return manifests

    @staticmethod
    def _document_name(message: Any) -> str | None:
        document = getattr(message, "document", None)
        if document is None:
            return None
        for attribute in document.attributes:
            if isinstance(attribute, DocumentAttributeFilename):
                return attribute.file_name
        return None

    async def _disconnect(self) -> None:
        if self.client is not None:
            await self.client.disconnect()

    def close(self) -> None:
        try:
            if self.client is not None:
                self.runner.run(self._disconnect())
        except Exception:
            logger.warning("Could not close the Telegram client cleanly", exc_info=True)
        finally:
            self.runner.stop()
