# Security notes

`telegram-fuse` is a convenience layer over Telegram, not an encryption product.

## Trust boundary

Files are uploaded to a private Telegram channel as ordinary Telegram documents.
Telegram cloud chats are not end-to-end encrypted by default. Telegram and anyone
who gains access to the account or channel can read the stored files.

A Telegram secret chat would provide end-to-end encryption, but it is tied to a
single device and is not suitable as a shared cloud filesystem backend.

## Sensitive local files

- `~/.config/telegram-fuse/config.toml` contains the API hash, phone number, and
  channel ID. It is written with mode `600`.
- `~/.local/state/telegram-fuse/telegram.session` is a full Telegram user
  session. Treat it like a password. Revoke it from Telegram's active sessions
  page if it is exposed.
- `~/.cache/telegram-fuse` contains cached plaintext chunks, staging files, and
  metadata. Protect the cache directory and clear it when decommissioning a
  machine.

## Operational guidance

- Use a dedicated Telegram account or at least a dedicated private channel.
- Keep the storage channel private and do not add other members.
- Do not mount the drive on a shared or untrusted machine.
- Back up the Telegram API credentials and session only through a secrets
  manager.
- Test with disposable data first. This project has not been audited.
- Telegram's terms of service and rate limits still apply.

## Threat model

The current design protects against casual local access only through Unix file
permissions. It does not protect data from Telegram, a compromised account, a
compromised host, or a local attacker with access to the session or cache.
