# Gabriel

<p align="center">
  <img src="assets/gabriel-avatar.png" alt="Gabriel" width="320">
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-0.11.2-blue">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Telegram-26A5E4">
  <img alt="Rendering" src="https://img.shields.io/badge/rendering-Pillow-5A45FF">
  <img alt="Metadata" src="https://img.shields.io/badge/metadata-Open%20Graph-0A66C2">
  <img alt="License" src="https://img.shields.io/badge/license-Typezer%E2%88%85%20All%20Rights%20Reserved-8B0000">
</p>

**Gabriel** is a Telegram link-card bot that turns shared articles and social posts into clean, readable preview cards. It watches for links, extracts useful metadata, renders custom Gabriel-branded cards, and replies with a polished preview while keeping group noise low.

> **Source available, not open source.** Gabriel is publicly viewable for transparency and collaboration, but reuse, redistribution, repackaging, commercial use, and derivative distribution require written permission. See [LICENSE.md](LICENSE.md).

## What Gabriel does

The core pipeline is deliberately small:

```text
Link → Fetch → Extract metadata → Render card → Reply
```

Gabriel currently supports:

- automatic link detection in Telegram groups
- explicit links sent by command or direct message
- Open Graph and Twitter Card metadata extraction
- title and meta-description fallbacks
- custom Pillow-rendered cards with a dark cyan/teal visual identity
- source favicons and domain labels
- hero-image validation, cover cropping, and text-only fallback
- post-oriented layouts for X/Twitter and Telegram links
- clickable X author profiles and post text in Telegram captions
- clickable 🔗 source links for media-only X posts
- compact X captions without redundant source URLs
- resilient X post and quote-post rendering through syndication and FxTwitter, with normal metadata fallback
- animated Gabriel cards for X/Twitter GIF-style media
- automatic video quality fallback and missing-poster recovery
- credential-redacted application logging
- Gabriel-branded video cards for X/Twitter video, including audio when present
- static fallback when moving-media acquisition or rendering is unavailable
- inline color emoji when a compatible system font is available
- up to four full post images
- tracking-parameter cleanup for displayed links
- per-chat 30-second deduplication
- owner-only private-chat access
- per-chat automatic-watch opt-out
- native-media detection so Gabriel does not duplicate Telegram's existing media
- owner `/status` and `/clean` operational commands

## Privacy and behavior

Gabriel is intentionally different from Kokabiel's command-only privacy model: **automatic group link watching is part of Gabriel's purpose**. Telegram Privacy Mode therefore has to be disabled for groups where automatic link detection is expected to work.

Gabriel does not need to archive ordinary group conversation to build cards. It reacts to messages containing supported links and keeps only a short in-memory deduplication record. Runtime logs are written locally according to the configured base directory.

For deployments where automatic watching is not wanted, add the chat ID to `AUTO_WATCH_DISABLED_CHAT_IDS`.

## Commands

| Command | Access | Purpose |
|---|---|---|
| `/start` | Users | Show Gabriel's introduction and usage |
| `/help` | Users | Alias for `/start` |
| `/status` | Owner | Show log/cache/dedup status |
| `/clean` | Owner | Clear cache, truncate the log, and reset dedup state |

## Requirements

- Python 3.10 or newer
- Telegram bot token from BotFather
- `python-telegram-bot` 21+
- `httpx`
- Beautiful Soup 4
- Pillow
- `regex`
- FFmpeg and ffprobe for animated/video cards
- DejaVu fonts recommended
- Noto Color Emoji recommended for color emoji rendering

Install the Python dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On Arch Linux, the recommended system packages include:

```bash
sudo pacman -S ffmpeg ttf-dejavu noto-fonts-emoji
```

## Configuration

Gabriel's canonical private runtime configuration is:

```text
~/bots/config/gabrielrc.py
```

For a standalone checkout, create a private configuration from the checked-in example:

```bash
mkdir -p config
cp config/gabrielrc.example.py config/gabrielrc.py
chmod 600 config/gabrielrc.py
```

At minimum, configure:

- `BOT_TOKEN` — token issued by BotFather
- `ALLOWED_USER_ID` — Telegram numeric user ID of Gabriel's owner

`GABRIEL_TOKEN` can provide the token through the environment instead of the config file. For an external config file, set `GABRIEL_CONFIG` to its path.

Configuration resolution order is:

1. `GABRIEL_CONFIG`, when set
2. `./config/gabrielrc.py` in a standalone Gabriel repository
3. `../config/gabrielrc.py` as a deployment-compatible sibling config location

Real credentials and runtime configuration are intentionally ignored by Git.

## Telegram setup

Create the bot with BotFather and configure the token privately. If Gabriel should automatically detect links in a group, disable BotFather Privacy Mode for Gabriel.

Gabriel's owner ID controls private-chat access and the operational commands. Group behavior can be tuned with the allow lists and auto-watch exclusions in the config file.

## Running

From the repository root:

```bash
source .venv/bin/activate
python gabriel.py
```

On the standard bot host, point Gabriel at the canonical runtime config:

```bash
export GABRIEL_CONFIG="$HOME/bots/config/gabrielrc.py"
python gabriel.py
```

By default, logs are stored below the configured `BASE_DIR`; Gabriel's log file is `gabriel.log`. The cache directory lives at `./cache/` and is normally empty because rendered static cards are sent directly from memory and moving-media work uses temporary files.

## Repository layout

```text
Gabriel/
├── assets/
│   └── gabriel-avatar.png
├── config/
│   └── gabrielrc.example.py
├── docs/
│   └── ATTRIBUTION.md
├── gabriel.py
├── CHANGELOG.md
├── LICENSE.md
├── README.md
├── requirements.txt
└── SECURITY.md
```

## Rendering notes

Gabriel prefers page-provided Open Graph/Twitter metadata and falls back to normal HTML title/description fields. Small or invalid hero images are skipped rather than enlarged into poor-quality artwork.

X/Twitter posts use an unofficial syndication endpoint and FxTwitter to retrieve author, text, quote-post, verification, engagement, and media information. If syndication is unavailable or incomplete, Gabriel can recover post information and moving media through FxTwitter while preserving the original post identity. Gabriel also retains normal metadata fallback when neither provider is usable.

Video acquisition supports alternative MP4 quality variants when the preferred variant cannot be downloaded or validated. Missing video posters can be recovered from downloaded media using FFmpeg. Static cards remain available when animated rendering cannot be completed.

Both external providers are unofficial and may change or become unavailable without notice.

For moving X media, Gabriel downloads the selected MP4 to temporary storage, probes it with ffprobe, composites it into the Gabriel post-card layout with FFmpeg, preserves audio for normal video, and sends silent GIF-style media as a Telegram animation. If that path fails, Gabriel falls back to the static poster card.

## Development and validation

Before committing changes, at minimum run:

```bash
python -m py_compile gabriel.py config/gabrielrc.example.py
```

For a full validation, install the requirements in a clean virtual environment and start Gabriel with a private test configuration. Do not commit tokens, owner IDs, logs, cache contents, or a populated `gabrielrc.py`.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for the full version history.

## Attribution

Gabriel depends on several third-party libraries and public metadata mechanisms. See [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md) for project acknowledgements and dependency/license guidance.

## Security

Please do not publish bot tokens, private configuration, logs containing sensitive URLs, or Telegram identifiers in issues. See [SECURITY.md](SECURITY.md).

## License

Copyright © 2026 **Typezer∅**. All rights reserved.

The source is provided for viewing, evaluation, issue reporting, and contribution to this repository. No general permission is granted to redistribute, republish, sell, repackage, sublicense, or distribute modified versions. See [LICENSE.md](LICENSE.md) for the controlling terms.
