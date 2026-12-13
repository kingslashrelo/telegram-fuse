# telegram-fuse

A Linux FUSE virtual drive backed by your own Telegram account and a private
Telegram channel.

`telegram-fuse` stores file data as Telegram documents in a private channel and
keeps a local SQLite index for fast directory listing. Files are split into
chunks, uploaded when a file is closed or synced, and downloaded on demand when
they are read.

## Status

Early-stage software. Test it with a disposable Telegram channel before trusting
it with important data.

## Features

- Mounts as a normal directory through FUSE 3.
- Large files split into chunks, each under Telegram's per-file limit.
- Configurable chunk size, default 512 MB.
- Private Telegram channel as the storage backend.
- SQLite metadata cache.
- Manifest messages per file for recovery and remote scans.
- On-demand chunk download and a local read cache.
- Login through a normal Telegram user session, including 2FA.

## Requirements

- Linux with FUSE 3.
- Python 3.11 or newer.
- A Telegram API ID and API hash from <https://my.telegram.org>.
- A Telegram account. A private channel is created automatically.

On Debian/Ubuntu:

```sh
sudo apt install fuse3 libfuse3-dev pkg-config python3-dev build-essential
```

## Install

```sh
git clone https://github.com/kingslashrelo/telegram-fuse.git
cd telegram-fuse
uv sync
```

Or install with pip:

```sh
python -m pip install .
```

## Usage

Create the config, log in, and create or select the private storage channel:

```sh
uv run telegram-fuse init
```

The first login asks for the Telegram code and, if enabled, the 2FA password.
Enter the phone number in international format with the country code, for example
`+919876543210`. The session file and config are written with restrictive
permissions. `init` creates a private channel, or reuses the channel ID already
in the config.

Mount the drive:

```sh
mkdir -p ~/TelegramDrive
uv run telegram-fuse mount
```

The mount runs in the foreground. Use a separate terminal, a service manager, or
`&` if you want it in the background. The default mount point is
`~/TelegramDrive`.

On a new machine, or if the local metadata cache is lost, rebuild it from the
manifest messages in Telegram:

```sh
uv run telegram-fuse mount --scan
```

Or scan without mounting:

```sh
uv run telegram-fuse scan
```

Unmount:

```sh
uv run telegram-fuse unmount
```

Show the current configuration without printing secrets:

```sh
uv run telegram-fuse info
```

## Configuration

Default config path:

```text
~/.config/telegram-fuse/config.toml
```

Default session path:

```text
~/.local/state/telegram-fuse/telegram.session
```

Default cache and staging directory:

```text
~/.cache/telegram-fuse
```

The config contains the API ID, API hash, phone number, session path, storage
channel ID, mount point, chunk size, and cache path. It is chmod `600`.

## How it works

Each file is split into chunks. Each chunk is uploaded to the private channel as
a document named:

```text
telegram-fuse-chunk-<file-uid>-<index>.part
```

Each committed file also gets one manifest document:

```text
telegram-fuse-manifest-<file-uid>.json
```

The manifest records the path, size, mtime, and the ordered chunk message IDs
with their sizes and SHA-256 hashes.

Local metadata lives in:

```text
~/.cache/telegram-fuse/metadata.sqlite3
```

Reads fetch missing chunks into `~/.cache/telegram-fuse/chunks`. Writes are
staged in `~/.cache/telegram-fuse/staging` and uploaded on `release`/`fsync`.
Directory creation is local until files are added; file deletion removes the
manifest and chunk messages.

## Limitations

- Telegram cloud chats are not end-to-end encrypted. Telegram can access stored
  content. Do not treat this as a zero-knowledge encrypted drive.
- The storage channel must remain private. Anyone with access to it can read the
  files.
- A live Telegram user session is required. Revoking the session logs the drive
  out.
- Rename-overwrite and full POSIX permission semantics are not implemented.
- Unlinking a file that is still open returns `EBUSY` instead of deferring the
  delete.
- Concurrent writers to the same file are not coordinated.
- Uploads restart from the beginning of a file after a crash; they do not resume
  a partial file upload.
- No deduplication, compression, or client-side encryption.
- Telegram rate limits and account restrictions apply.
- FUSE is Linux-oriented. macOS and Windows are not supported targets.

## Security

Read [docs/security.md](docs/security.md) before using real data.

The short version: protect the session file and API credentials, keep the
storage channel private, and remember that Telegram is the trust boundary.

## Development

```sh
uv sync
uv run pytest
uv run python -m telegram_fuse --help
```

The chunking and metadata layers have unit tests. A live mount test requires
Telegram API credentials and a private channel.

## License

MIT. See [LICENSE](LICENSE).
