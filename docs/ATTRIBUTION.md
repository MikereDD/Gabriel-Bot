# Attribution and Third-Party Components

Gabriel is an independent Typezer∅ project built on third-party libraries, services, formats, and platform APIs.

## Telegram

Gabriel operates through Telegram's bot platform using the `python-telegram-bot` library. Telegram names, marks, and platform services belong to their respective owners.

## Python dependencies

The runtime uses third-party packages listed in [`requirements.txt`](../requirements.txt), including:

- `python-telegram-bot`
- `httpx`
- `beautifulsoup4`
- `Pillow`
- `regex`

Those packages remain subject to their own licenses. Their inclusion does not place Gabriel's original Typezer∅ source under those licenses.

## Open Graph and site metadata

Gabriel reads metadata exposed by the pages users share, including Open Graph and Twitter Card-style tags, normal HTML titles, descriptions, favicons, and page images. Content retrieved from third-party websites remains owned and governed by those sites and content owners.

## X/Twitter syndication

Gabriel includes an optional richer metadata path for X/Twitter posts using a syndication endpoint. That endpoint is not treated as a stable public API and may change without notice. Gabriel falls back to page metadata when richer syndication data is unavailable. X/Twitter names and marks belong to their respective owner.

## Fonts and emoji

Gabriel can use system-installed DejaVu and Noto Color Emoji fonts when available. Those fonts are not bundled in this repository and remain under their respective licenses.

## Gabriel artwork

The Gabriel avatar under `assets/` is project artwork used to identify Gabriel. Its presence in this source repository does not grant separate redistribution or merchandising rights.
