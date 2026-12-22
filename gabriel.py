#--------------------------------------------
# file: gabriel.py
# author: Typezer∅
# version: 0.11.1
# created: 2026-06-18
# updated: 2026-06-18
# desc: "Gabriel" - Telegram link-card bot.
#       Turns article/post URLs into clean
#       Open Graph preview cards with title,
#       blurb, hero image, and source link.
#--------------------------------------------

import asyncio
import html
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import (
    parse_qsl,
    urlencode,
    urljoin,
    urlparse,
    urlsplit,
    urlunsplit,
)

# ── Branding ─────────────────────────────────────────────────
BOT_NAME = "Gabriel"
BOT_VERSION = "0.11.1"

import httpx
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, features

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

# ── Private Config ───────────────────────────────────────────
APP_DIR = Path(__file__).resolve().parent

# Standalone repositories use ./config/gabrielrc.py.  GABRIEL_CONFIG can
# point to any external file, and the historical sibling ../config path is
# retained as a migration fallback for older deployments.
def _resolve_config_file() -> Path:
    override = os.environ.get("GABRIEL_CONFIG")
    candidates = []
    if override:
        candidates.append(Path(os.path.expandvars(os.path.expanduser(override))))
    candidates.extend([
        APP_DIR / "config" / "gabrielrc.py",
        APP_DIR.parent / "config" / "gabrielrc.py",
    ])
    for candidate in candidates:
        candidate = candidate.resolve()
        if candidate.is_file():
            return candidate
    searched = "\n  - ".join(str(p.resolve()) for p in candidates)
    raise RuntimeError(
        "Gabriel configuration was not found. Checked:\n  - " + searched +
        "\nCopy config/gabrielrc.example.py to config/gabrielrc.py or set GABRIEL_CONFIG."
    )

CONFIG_FILE = _resolve_config_file()
CONFIG_DIR = CONFIG_FILE.parent
sys.path.insert(0, str(CONFIG_DIR))
try:
    import gabrielrc
except Exception as e:
    raise RuntimeError(f"Failed to load config file {CONFIG_FILE}: {e}")

# Token may live in gabrielrc.py or the GABRIEL_TOKEN env var (env wins if rc blank).
BOT_TOKEN = getattr(gabrielrc, "BOT_TOKEN", "") or os.environ.get("GABRIEL_TOKEN", "")
OWNER_ID = getattr(gabrielrc, "ALLOWED_USER_ID", 0)
ADMIN_USERS = set(getattr(gabrielrc, "ADMIN_USERS", [OWNER_ID]) or [OWNER_ID])
ALLOWED_USERS = set(getattr(gabrielrc, "ALLOWED_USERS", [OWNER_ID]) or [OWNER_ID])
ALLOW_ALL_USERS = getattr(gabrielrc, "ALLOW_ALL_USERS", False)
AUTO_WATCH_DISABLED_CHAT_IDS = set(getattr(gabrielrc, "AUTO_WATCH_DISABLED_CHAT_IDS", []))
DEBUG_MODE = getattr(gabrielrc, "DEBUG_MODE", False)

_configured_base = getattr(gabrielrc, "BASE_DIR", APP_DIR)
BASE_DIR = Path(os.path.expandvars(os.path.expanduser(str(_configured_base)))).resolve()

if not BOT_TOKEN:
    raise RuntimeError(
        f"BOT_TOKEN is missing in {CONFIG_FILE} (or set GABRIEL_TOKEN env). "
        "Paste the token BotFather gave you."
    )
if not OWNER_ID:
    raise RuntimeError(
        f"ALLOWED_USER_ID is missing in {CONFIG_FILE}. "
        "Set the Telegram user ID that owns the bot."
    )

# ── Paths ────────────────────────────────────────────────────
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "gabriel.log"

# Anything Gabriel ever writes to disk goes here (cards are sent from memory,
# so this is normally empty). /clean wipes it.
CACHE_DIR = APP_DIR / "cache"

# ── Logging ──────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
class CredentialRedactingFormatter(logging.Formatter):
    """Prevent Telegram bot credentials from appearing in logs."""

    def format(self, record):
        import re

        message = super().format(record)

        token = globals().get("BOT_TOKEN")

        if isinstance(token, str) and token:
            message = message.replace(token, "[REDACTED]")

        return re.sub(
            r"(?i)(bot)[0-9]+:[A-Za-z0-9_-]+",
            r"\1[REDACTED]",
            message,
        )


for handler in logging.getLogger().handlers:
    previous = handler.formatter

    handler.setFormatter(
        CredentialRedactingFormatter(
            fmt=previous._fmt if previous else None,
            datefmt=previous.datefmt if previous else None,
        )
    )

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


log = logging.getLogger("gabriel")
log.setLevel(logging.INFO if DEBUG_MODE else logging.WARNING)

# ── Card layout / theme  (dark, cyan->teal accent) ───────────
CARD_W = 1000
HERO_H = 540
FADE_H = 190           # hero -> body gradient blend height
PAD_X = 56

BG_TOP = (23, 24, 31)
BG_BOT = (14, 14, 18)
FG_TITLE = (243, 244, 248)
FG_BODY = (165, 169, 182)
FG_META = (122, 206, 255)
ACCENT_A = (110, 200, 255)   # cyan
ACCENT_B = (78, 222, 200)    # teal

# ── Behaviour tunables ───────────────────────────────────────
MIN_HERO_PX = 400                      # short side; smaller -> text-only card
MAX_IMAGE_BYTES = 12 * 1024 * 1024     # skip oversized hero downloads
MAX_FAVICON_BYTES = 2 * 1024 * 1024
MAX_MOVING_MEDIA_BYTES = 64 * 1024 * 1024
MAX_TITLE_CHARS = 250                  # keep caption under Telegram's 1024 limit
DEDUP_TTL = 30.0                       # seconds; suppress repeat link in a chat
HTTP_TIMEOUT = 15.0

# Tracking params stripped from the link shown in the caption.
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "_ga", "ref_src",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# ── Social-post detection ────────────────────────────────────
SOCIAL_HOSTS = (
    "x.com", "twitter.com", "mobile.twitter.com",
    "fxtwitter.com", "vxtwitter.com", "fixupx.com",
    "t.me", "telegram.me",
)
POST_TITLE_RE = re.compile(
    r"^(?P<author>.+?)\s*\((?P<handle>@[\w]+)\)\s*on\s+(?:X|Twitter)\b",
    re.IGNORECASE,
)

# Recent (chat_id, url) -> monotonic timestamp, for lightweight dedup.
_recent: dict[tuple[int, str], float] = {}

# ── Small helpers ────────────────────────────────────────────
def _clean_text(s: str | None) -> str | None:
    """Collapse runs of whitespace/newlines to single spaces."""
    if not s:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def clean_url(u: str) -> str:
    """Drop known tracking query params; keep path and fragment intact."""
    try:
        parts = urlsplit(u)
        kept = [
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in TRACKING_PARAMS
        ]
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment)
        )
    except Exception:  # noqa: BLE001
        return u


def is_duplicate(chat_id: int, url: str) -> bool:
    """True if this (chat, url) was seen within DEDUP_TTL seconds."""
    now = time.monotonic()
    for key, ts in list(_recent.items()):
        if now - ts > DEDUP_TTL:
            _recent.pop(key, None)
    key = (chat_id, url)
    if key in _recent:
        return True
    _recent[key] = now
    return False


def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _dir_stats(path: Path) -> tuple[int, int]:
    """(file_count, total_bytes) under path; (0, 0) if missing."""
    files = total = 0
    if path.exists():
        for p in path.rglob("*"):
            if p.is_file():
                files += 1
                total += p.stat().st_size
    return files, total


def _wipe_dir(path: Path) -> int:
    """Delete everything under path; return files removed."""
    removed = 0
    if not path.exists():
        return 0
    for p in sorted(path.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        try:
            if p.is_file() or p.is_symlink():
                p.unlink()
                removed += 1
            elif p.is_dir():
                p.rmdir()
        except OSError as e:
            log.warning("clean: could not remove %s: %s", p, e)
    return removed


def _truncate_log() -> int:
    """Truncate the log through the active handler; return bytes freed."""
    size = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    for h in logging.getLogger().handlers:
        if isinstance(h, logging.FileHandler):
            try:
                h.acquire()
                h.stream.seek(0)
                h.stream.truncate()
            except OSError as e:
                log.warning("clean: log truncate failed: %s", e)
            finally:
                h.release()
    return size

# ── Fonts / text helpers ─────────────────────────────────────
def _load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    bold_paths = [
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",            # Arch (arakiel)
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    reg_paths = [
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for path in (bold_paths if bold else reg_paths):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _line_h(font: ImageFont.FreeTypeFont) -> int:
    asc, desc = font.getmetrics()
    return asc + desc


# ── Color emoji support (Noto Color Emoji + RAQM, with fallbacks) ──
_EMOJI_FONT_PATHS = [
    "/usr/share/fonts/noto/NotoColorEmoji.ttf",           # Arch (arakiel)
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",  # Debian/Ubuntu
    "C:/Windows/Fonts/seguiemj.ttf",                      # Windows
]
_EMOJI_STRIKE = 109
_emoji_font = None
for _p in _EMOJI_FONT_PATHS:
    try:
        _layout = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
        _emoji_font = ImageFont.truetype(_p, _EMOJI_STRIKE, layout_engine=_layout)
        break
    except OSError:
        continue
if _emoji_font is None:
    log.warning("no color-emoji font found; emoji will fall back to text glyphs")

try:
    import regex as _regex
    def _graphemes(text):
        return _regex.findall(r"\X", text or "")
except Exception:  # noqa: BLE001 — fallback grapheme splitter (handles flags/ZWJ/VS)
    def _graphemes(text):
        out, i, n = [], 0, len(text or "")
        while i < n:
            cl = text[i]; cp = ord(text[i]); i += 1
            if 0x1F1E6 <= cp <= 0x1F1FF and i < n and 0x1F1E6 <= ord(text[i]) <= 0x1F1FF:
                cl += text[i]; i += 1
            else:
                while i < n and (ord(text[i]) in (0x200D, 0xFE0F, 0xFE0E)
                                 or 0x1F3FB <= ord(text[i]) <= 0x1F3FF
                                 or (cl and cl[-1] == "\u200d")):
                    cl += text[i]; i += 1
            out.append(cl)
        return out


def _is_emoji_cp(cp: int) -> bool:
    return (0x1F1E6 <= cp <= 0x1F1FF or 0x1F300 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF
            or 0x2300 <= cp <= 0x23FF or 0x1F000 <= cp <= 0x1F0FF
            or cp in (0x200D, 0xFE0F, 0x2122, 0x2139))


def _segments(text):
    """Split into (is_emoji, str) runs; text runs merged, emoji clusters kept apart."""
    segs = []
    for cl in _graphemes(text):
        em = _emoji_font is not None and any(_is_emoji_cp(ord(c)) for c in cl)
        if not em and segs and not segs[-1][0]:
            segs[-1] = (False, segs[-1][1] + cl)
        else:
            segs.append((em, cl))
    return segs


_emoji_cache: dict = {}
def _emoji_glyph(cluster: str, h: int):
    key = (cluster, h)
    if key in _emoji_cache:
        return _emoji_cache[key]
    g = None
    try:
        tmp = Image.new("RGBA", (_EMOJI_STRIKE * 3, _EMOJI_STRIKE * 2), (0, 0, 0, 0))
        ImageDraw.Draw(tmp).text((0, 0), cluster, font=_emoji_font, embedded_color=True)
        bb = tmp.getbbox()
        if bb:
            gl = tmp.crop(bb)
            w = max(1, int(gl.width * h / gl.height))
            g = gl.resize((w, h), Image.LANCZOS)
    except Exception:  # noqa: BLE001
        g = None
    _emoji_cache[key] = g
    return g


def _measure_rich(draw, text, font, eh) -> float:
    w = 0.0
    for em, val in _segments(text):
        if em:
            g = _emoji_glyph(val, eh)
            w += (g.width + 3) if g else eh
        else:
            w += draw.textlength(val, font=font)
    return w


def _draw_rich(card, draw, x, y, text, font, fill, eh):
    """Draw a line mixing text and color emoji; return the end x."""
    base = int((_line_h(font) - eh) / 2) + 2
    for em, val in _segments(text):
        if em:
            g = _emoji_glyph(val, eh)
            if g is not None:
                card.alpha_composite(g, (int(x), int(y + base)))
                x += g.width + 3
            else:
                x += eh
        else:
            draw.text((x, y), val, font=font, fill=fill)
            x += draw.textlength(val, font=font)
    return x


def _wrap(draw, text, font, max_w, max_lines, eh=0):
    """Word-wrap to max_lines (emoji-width aware), ellipsizing if truncated."""
    def width(s):
        return _measure_rich(draw, s, font, eh) if eh else draw.textlength(s, font=font)
    words = (text or "").split()
    lines, cur, i = [], "", 0
    while i < len(words):
        trial = f"{cur} {words[i]}".strip()
        if width(trial) <= max_w:
            cur, i = trial, i + 1
        else:
            if not cur:                     # one word longer than the line
                cur, i = words[i], i + 1
            lines.append(cur)
            cur = ""
            if len(lines) == max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)

    if i < len(words) and lines:            # truncated -> ellipsize last line
        last = lines[-1]
        while last and width(last + " \u2026") > max_w:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = (last + " \u2026").strip()
    return lines


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    """Resize + center-crop to fill w x h (CSS object-fit: cover)."""
    img = img.convert("RGB")
    sw, sh = img.size
    scale = max(w / sw, h / sh)
    nw, nh = int(sw * scale + 0.5), int(sh * scale + 0.5)
    img = img.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))

# ── Card rendering ───────────────────────────────────────────
def _vgrad(w: int, h: int, top, bot) -> Image.Image:
    """Vertical gradient (top -> bot)."""
    col = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        col.putpixel((0, y), tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))
    return col.resize((w, h))


def _hgrad_bar(w: int, h: int, a, b, radius: int) -> Image.Image:
    """Horizontal gradient bar (a -> b), rounded corners, transparent outside."""
    col = Image.new("RGB", (w, 1))
    for x in range(w):
        t = x / max(1, w - 1)
        col.putpixel((x, 0), tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))
    col = col.resize((w, h)).convert("RGBA")
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    bar = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bar.paste(col, (0, 0), mask)
    return bar


def _round_icon(img: Image.Image, size: int, radius: int) -> Image.Image:
    """Square favicon -> rounded-rect chip."""
    img = img.convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _tracked(draw, xy, text, font, fill, tracking):
    """Draw text with letter-spacing; return the end x."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + tracking
    return x


def render_card(title, description, domain,
                hero: Image.Image | None = None,
                favicon: Image.Image | None = None) -> bytes:
    title_font = _load_font(True, 48)
    body_font = _load_font(False, 30)
    meta_font = _load_font(True, 25)
    inner_w = CARD_W - 2 * PAD_X

    measure = ImageDraw.Draw(Image.new("RGB", (CARD_W, 4)))
    title_eh = int(_line_h(title_font) * 0.82)
    body_eh = int(_line_h(body_font) * 0.82)
    title_lines = _wrap(measure, title or "(untitled)", title_font, inner_w, 3, title_eh)
    body_lines = _wrap(measure, description, body_font, inner_w, 4, body_eh) if description else []

    title_lh = int(_line_h(title_font) * 0.98)
    body_lh = int(_line_h(body_font) * 1.18)
    src_h = 40
    accent_gap, accent_h = 18, 4

    body_top = (HERO_H + 30) if hero is not None else 64
    th = len(title_lines) * title_lh
    bh = (len(body_lines) * body_lh + 18) if body_lines else 0
    content_h = src_h + accent_gap + accent_h + 22 + th + bh
    card_h = body_top + content_h + 56

    card = _vgrad(CARD_W, card_h, BG_TOP, BG_BOT).convert("RGBA")

    if hero is not None:
        card.paste(_cover(hero, CARD_W, HERO_H), (0, 0))
        ov = Image.new("RGBA", card.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        for i in range(FADE_H):              # blend hero bottom into the body
            a = int(255 * (i / (FADE_H - 1)) ** 1.45)
            yb = HERO_H - FADE_H + i
            od.line([(0, yb), (CARD_W, yb)], fill=(BG_TOP[0], BG_TOP[1], BG_TOP[2], a))
        card = Image.alpha_composite(card, ov)
    else:
        card.alpha_composite(_hgrad_bar(CARD_W, 8, ACCENT_A, ACCENT_B, 0), (0, 0))

    draw = ImageDraw.Draw(card)
    y = body_top

    # source row: favicon chip + tracked domain
    x = PAD_X
    if favicon is not None:
        card.alpha_composite(_round_icon(favicon, 36, 9), (x, y + (src_h - 36) // 2 - 2))
        x += 36 + 16
    dom_y = y + (src_h - _line_h(meta_font)) // 2 - 2
    _tracked(draw, (x, dom_y), domain.upper(), meta_font, FG_META, 2)
    y += src_h + accent_gap

    # accent bar
    card.alpha_composite(_hgrad_bar(64, accent_h, ACCENT_A, ACCENT_B, accent_h // 2), (PAD_X, y))
    y += accent_h + 22

    # title
    for ln in title_lines:
        _draw_rich(card, draw, PAD_X, y, ln, title_font, FG_TITLE, title_eh)
        y += title_lh

    # description
    if body_lines:
        y += 18
        for ln in body_lines:
            _draw_rich(card, draw, PAD_X, y, ln, body_font, FG_BODY, body_eh)
            y += body_lh

    buf = io.BytesIO()
    card.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


POST_TWEET_LINES = 40
FG_TWEET = (229, 231, 238)
FG_FOOT = (120, 128, 146)


def _format_metric(value):
    """Compact an engagement count without changing its stored value."""
    if value is None:
        return None

    try:
        value = int(value)
    except (TypeError, ValueError):
        return None

    if value >= 1_000_000:
        compact = f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{compact}M"
    if value >= 1_000:
        compact = f"{value / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{compact}K"
    return str(value)


def render_post_card(author, handle, text, domain,
                     avatar: Image.Image | None = None,
                     images=None, verified=None,
                     metadata=None,
                     return_layout=False):
    """Post layout: author + @handle byline, post text, then the whole image(s)."""
    name_font = _load_font(True, 32)
    handle_font = _load_font(False, 25)
    tweet_font = _load_font(False, 38)
    foot_font = _load_font(True, 22)
    meta_font = _load_font(False, 21)
    inner_w = CARD_W - 2 * PAD_X
    gap = 16

    measure = ImageDraw.Draw(Image.new("RGB", (CARD_W, 4)))
    tweet_eh = int(_line_h(tweet_font) * 0.82)
    name_eh = int(_line_h(name_font) * 0.82)
    tlines = _wrap(measure, text, tweet_font, inner_w, POST_TWEET_LINES, tweet_eh)
    tweet_lh = int(_line_h(tweet_font) * 1.26)

    av = 76
    imgs = [_fit_box(im, inner_w, 760) for im in (images or []) if im is not None]
    imgs_h = (sum(im.height for im in imgs) + gap * (len(imgs) - 1)) if imgs else 0

    head_top = 44
    tweet_top = head_top + av + 30
    text_bottom = tweet_top + len(tlines) * tweet_lh
    has_meta = bool(metadata)

    content_bottom = text_bottom + (20 + imgs_h if imgs else 0)

    # Measure the canonical metadata component before allocating the card.
    # Drawing onto this temporary surface keeps sizing and final rendering
    # driven by the exact same helper and geometry.
    metadata_top = content_bottom + (24 if has_meta else 0)
    metadata_h = 0

    if has_meta:
        metadata_h = _draw_post_metadata(
            measure,
            PAD_X,
            metadata_top,
            inner_w,
            metadata,
            meta_font,
            28,
        )

    footer_top = (
        metadata_top + metadata_h + 28
        if metadata_h
        else content_bottom + 30
    )
    card_h = footer_top + _line_h(foot_font) + 38

    card = _vgrad(CARD_W, card_h, BG_TOP, BG_BOT).convert("RGBA")
    card.alpha_composite(_hgrad_bar(CARD_W, 8, ACCENT_A, ACCENT_B, 0), (0, 0))
    draw = ImageDraw.Draw(card)

    # header: avatar chip + author + @handle
    tx = PAD_X
    if avatar is not None:
        card.alpha_composite(_round_icon(avatar, av, 20), (PAD_X, head_top))
        tx = PAD_X + av + 22
    end_x = _draw_rich(card, draw, tx, head_top + 6, author or domain, name_font, FG_TITLE, name_eh)
    if verified:
        _badge(draw, int(end_x + 20), int(head_top + 6 + _line_h(name_font) // 2 - 2), 12, verified)
    if handle:
        draw.text((tx, head_top + 46), handle, font=handle_font, fill=FG_META)

    # accent rule
    card.alpha_composite(_hgrad_bar(64, 4, ACCENT_A, ACCENT_B, 2), (PAD_X, tweet_top - 18))

    # post text
    y = tweet_top
    for ln in tlines:
        _draw_rich(card, draw, PAD_X, y, ln, tweet_font, FG_TWEET, tweet_eh)
        y += tweet_lh

    # whole image(s), stacked under the post
    yy = text_bottom + 20
    media_rect = None
    for im in imgs:
        ix = PAD_X + (inner_w - im.width) // 2
        if media_rect is None:
            media_rect = (ix, yy, im.width, im.height)
        _paste_rounded(card, im, ix, yy, 16)
        yy += im.height + gap

    # Canonical X metadata component, shared with quote/multi-post cards.
    if metadata_h:
        _draw_post_metadata(
            draw,
            PAD_X,
            metadata_top,
            inner_w,
            metadata,
            meta_font,
            28,
        )

    # One overall source footer belongs to the complete card.
    _tracked(
        draw,
        (PAD_X, footer_top),
        domain.upper(),
        foot_font,
        FG_FOOT,
        2,
    )

    buf = io.BytesIO()
    card.convert("RGB").save(buf, format="PNG")
    png = buf.getvalue()

    if return_layout:
        return png, {
            "card_size": (CARD_W, card_h),
            "media_rect": media_rect,
        }

    return png


QBG = (28, 30, 38)
QBORDER = (64, 68, 80)
FG_HANDLE = (130, 138, 154)
FG_TEXT = FG_TWEET


def _badge(draw, cx, cy, r, color):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
    draw.line(
        [(cx - r * 0.45, cy + r * 0.05), (cx - r * 0.08, cy + r * 0.42), (cx + r * 0.5, cy - r * 0.4)],
        fill="white", width=max(2, int(r * 0.28)), joint="curve",
    )


def _fit_box(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    """Scale the WHOLE image to fit within max_w x max_h (no crop)."""
    img = img.convert("RGB")
    sw, sh = img.size
    s = min(max_w / sw, max_h / sh)
    return img.resize((max(1, int(sw * s)), max(1, int(sh * s))), Image.LANCZOS)


def _paste_rounded(card, img, x, y, radius=16):
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.width - 1, img.height - 1], radius=radius, fill=255)
    card.paste(img, (int(x), int(y)), mask)


def _format_post_date_time(value):
    """Return separate compact time/date strings for an X post timestamp."""
    if not value:
        return None, None
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        time_text = dt.strftime("%I:%M %p").lstrip("0")
        date_text = dt.strftime("%b %d, %Y").replace(" 0", " ")
        return time_text, date_text
    except (TypeError, ValueError):
        return None, None


def _draw_comment_icon(draw, x, y, size, fill):
    """Draw a balanced X-style reply bubble."""
    w = max(2, round(size * 0.07))

    # Circular speech bubble with the tail integrated into the lower-left.
    draw.arc(
        (
            x + size * 0.10,
            y + size * 0.08,
            x + size * 0.88,
            y + size * 0.80,
        ),
        start=38,
        end=330,
        fill=fill,
        width=w,
    )

    draw.line(
        (
            x + size * 0.34, y + size * 0.73,
            x + size * 0.28, y + size * 0.91,
            x + size * 0.48, y + size * 0.76,
        ),
        fill=fill,
        width=w,
        joint="curve",
    )


def _draw_retweet_icon(draw, x, y, size, fill):
    """Draw balanced opposing X-style repost arrows."""
    w = max(2, round(size * 0.07))

    left = x + size * 0.12
    right = x + size * 0.88
    upper = y + size * 0.31
    lower = y + size * 0.69
    arrow = size * 0.15

    # Upper arrow travels left -> right.
    draw.line(
        (
            left + arrow, upper,
            right - arrow, upper,
        ),
        fill=fill,
        width=w,
    )
    draw.line(
        (
            right - arrow * 1.70, upper - arrow * 0.75,
            right - arrow * 0.70, upper,
            right - arrow * 1.70, upper + arrow * 0.75,
        ),
        fill=fill,
        width=w,
        joint="curve",
    )

    # Lower arrow travels right -> left.
    draw.line(
        (
            right - arrow, lower,
            left + arrow, lower,
        ),
        fill=fill,
        width=w,
    )
    draw.line(
        (
            left + arrow * 1.70, lower - arrow * 0.75,
            left + arrow * 0.70, lower,
            left + arrow * 1.70, lower + arrow * 0.75,
        ),
        fill=fill,
        width=w,
        joint="curve",
    )


def _draw_heart_icon(draw, x, y, size, fill):
    """Draw a balanced X-style like heart."""
    w = max(2, round(size * 0.07))

    pts = [
        (0.50, 0.88),
        (0.42, 0.81),
        (0.24, 0.65),
        (0.15, 0.54),
        (0.10, 0.42),
        (0.10, 0.31),
        (0.14, 0.21),
        (0.22, 0.14),
        (0.32, 0.12),
        (0.41, 0.16),
        (0.50, 0.26),
        (0.59, 0.16),
        (0.68, 0.12),
        (0.78, 0.14),
        (0.86, 0.21),
        (0.90, 0.31),
        (0.90, 0.42),
        (0.85, 0.54),
        (0.76, 0.65),
        (0.58, 0.81),
        (0.50, 0.88),
    ]

    draw.line(
        [(x + px * size, y + py * size) for px, py in pts],
        fill=fill,
        width=w,
        joint="curve",
    )


def _draw_bookmark_icon(draw, x, y, size, fill):
    """Draw a balanced X-style bookmark."""
    w = max(2, round(size * 0.07))

    left = x + size * 0.28
    right = x + size * 0.72
    top = y + size * 0.10
    bottom = y + size * 0.88
    notch = y + size * 0.69
    mid = x + size * 0.50

    draw.line(
        (
            left, bottom,
            left, top,
            right, top,
            right, bottom,
            mid, notch,
            left, bottom,
        ),
        fill=fill,
        width=w,
        joint="curve",
    )


def _draw_post_metadata(draw, x, y, width, metadata, font, icon_size=28):
    """Draw the canonical X-style metadata/action component.

    Each engagement action owns one permanent quarter-width slot:

        Comment | Repost | Like | Bookmark

    Missing metrics leave their assigned slots empty. Existing actions never
    move into another action's position, and missing values are never shown
    as zero.
    """
    metadata = metadata or {}

    time_text, date_text = _format_post_date_time(metadata.get("created_at"))
    views = _format_metric(metadata.get("views"))

    top_parts = [part for part in (time_text, date_text) if part]
    if views is not None:
        top_parts.append(f"{views} Views")

    top_text = "  ·  ".join(top_parts)

    slots = (
        ("replies", _draw_comment_icon),
        ("reposts", _draw_retweet_icon),
        ("likes", _draw_heart_icon),
        ("bookmarks", _draw_bookmark_icon),
    )

    values = []
    any_metric = False

    for key, icon_fn in slots:
        value = _format_metric(metadata.get(key))
        values.append((icon_fn, value))
        if value is not None:
            any_metric = True

    if not top_text and not any_metric:
        return 0

    line_h = _line_h(font)

    if top_text:
        draw.text(
            (x, y),
            top_text,
            font=font,
            fill=FG_META,
        )

    top_h = line_h if top_text else 0
    divider_y = y + top_h + 13

    draw.line(
        (x, divider_y, x + width, divider_y),
        fill=(47, 51, 62),
        width=1,
    )

    if not any_metric:
        return top_h + 14

    row_y = divider_y + 15
    cell_w = width / 4.0

    icon_color = (125, 164, 201)
    value_color = (180, 207, 232)
    text_gap = max(8, round(icon_size * 0.38))

    for index, (icon_fn, value) in enumerate(values):
        if value is None:
            continue

        # Measure the complete icon + count unit so that it is optically
        # centered inside its permanent action slot.
        value_box = draw.textbbox((0, 0), value, font=font)
        value_w = value_box[2] - value_box[0]

        group_w = icon_size + text_gap + value_w
        cell_left = x + index * cell_w
        group_x = cell_left + (cell_w - group_w) / 2.0

        icon_y = row_y + max(0, (line_h - icon_size) / 2.0)

        icon_fn(
            draw,
            group_x,
            icon_y,
            icon_size,
            icon_color,
        )

        draw.text(
            (group_x + icon_size + text_gap, row_y),
            value,
            font=font,
            fill=value_color,
        )

    return top_h + 14 + 15 + max(line_h, icon_size)


def render_quote_card(main, text, quoted, domain,
                      main_avatar=None, quoted_avatar=None,
                      media=None, quoted_media=None,
                      main_metadata=None, quoted_metadata=None) -> bytes:
    """Quote layout: main user + comment + their full image(s), then the quoted
    user + text + their full image(s), each image under its own author."""
    nf = _load_font(True, 30); hf = _load_font(False, 24); mf = _load_font(False, 36)
    qnf = _load_font(True, 26); qhf = _load_font(False, 22); qtf = _load_font(False, 28)
    ff = _load_font(True, 22)
    meta_f = _load_font(False, 19)
    qmeta_f = _load_font(False, 17)
    inner = CARD_W - 2 * PAD_X
    gap = 14
    main_eh = int(_line_h(mf) * 0.82); q_eh = int(_line_h(qtf) * 0.82)

    measure = ImageDraw.Draw(Image.new("RGB", (CARD_W, 4)))
    mlines = _wrap(measure, text, mf, inner, 30, main_eh)
    qpad = 28
    qinner = inner - 2 * qpad
    qlines = _wrap(measure, quoted["text"], qtf, qinner, 24, q_eh) if quoted else []
    mlh = int(_line_h(mf) * 1.28); qtlh = int(_line_h(qtf) * 1.28)

    # Measure the same metadata component that will actually be drawn.
    meta_measure = ImageDraw.Draw(Image.new("RGB", (CARD_W, 240)))
    main_meta_h = _draw_post_metadata(
        meta_measure,
        0,
        0,
        inner,
        main_metadata,
        meta_f,
        icon_size=26,
    )
    quote_meta_h = _draw_post_metadata(
        meta_measure,
        0,
        0,
        qinner,
        quoted_metadata,
        qmeta_f,
        icon_size=22,
    )

    av, qav = 72, 44
    # whole images, scaled to fit (not cropped), stacked
    mimgs = [_fit_box(im, inner, 700) for im in (media or []) if im is not None]
    qimgs = [_fit_box(im, qinner, 520) for im in (quoted_media or []) if im is not None]
    mimgs_h = (sum(im.height for im in mimgs) + gap * (len(mimgs) - 1)) if mimgs else 0
    qimgs_h = (sum(im.height for im in qimgs) + gap * (len(qimgs) - 1)) if qimgs else 0

    head_top = 44
    main_top = head_top + av + 26
    main_h = len(mlines) * mlh
    main_img_block = (20 + mimgs_h) if mimgs else 0

    main_meta_block = (18 + main_meta_h) if main_meta_h else 0

    qbox_top = main_top + main_h + main_img_block + main_meta_block + 26

    qimg_block = (16 + qimgs_h) if qimgs else 0

    quote_meta_block = (16 + quote_meta_h) if quote_meta_h else 0

    qbox_h = (
        qpad
        + qav
        + 16
        + len(qlines) * qtlh
        + qimg_block
        + quote_meta_block
        + qpad
    )

    foot_top = qbox_top + qbox_h + 26
    card_h = foot_top + _line_h(ff) + 44

    card = _vgrad(CARD_W, card_h, BG_TOP, BG_BOT).convert("RGBA")
    card.alpha_composite(_hgrad_bar(CARD_W, 8, ACCENT_A, ACCENT_B, 0), (0, 0))
    draw = ImageDraw.Draw(card)

    # main header
    tx = PAD_X
    if main_avatar is not None:
        card.alpha_composite(_round_icon(main_avatar, av, 18), (PAD_X, head_top))
        tx = PAD_X + av + 20
    end_x = _draw_rich(card, draw, tx, head_top + 2, main["name"] or domain, nf, FG_TITLE, int(_line_h(nf) * 0.82))
    if main.get("verified"):
        _badge(draw, int(end_x + 20), int(head_top + 2 + _line_h(nf) // 2 - 4), 12, main["verified"])
    if main.get("handle"):
        draw.text((tx, head_top + 2 + 40), main["handle"], font=hf, fill=FG_HANDLE)

    # main comment
    y = main_top
    for ln in mlines:
        _draw_rich(card, draw, PAD_X, y, ln, mf, FG_TEXT, main_eh)
        y += mlh

    # main user's image(s) (whole, stacked under their comment)
    yy = y + 20
    for im in mimgs:
        _paste_rounded(card, im, PAD_X + (inner - im.width) // 2, yy, 16)
        yy += im.height + gap

    # main post metadata
    if main_meta_h:
        meta_top = main_top + main_h + main_img_block + 12
        _draw_post_metadata(
            draw,
            PAD_X,
            meta_top,
            inner,
            main_metadata,
            meta_f,
            icon_size=26,
        )

    # nested quoted tweet
    if quoted:
        draw.rounded_rectangle([PAD_X, qbox_top, PAD_X + inner, qbox_top + qbox_h],
                               radius=22, fill=QBG, outline=QBORDER, width=2)
        qx, qy = PAD_X + qpad, qbox_top + qpad
        qtx = qx
        if quoted_avatar is not None:
            card.alpha_composite(_round_icon(quoted_avatar, qav, 12), (qx, qy))
            qtx = qx + qav + 16
        qend = _draw_rich(card, draw, qtx, qy + 2, quoted["name"], qnf, FG_TITLE, int(_line_h(qnf) * 0.82))
        bx = qend + 18
        if quoted.get("verified"):
            _badge(draw, int(bx), int(qy + 2 + _line_h(qnf) // 2 - 2), 11, quoted["verified"]); bx += 24
        if quoted.get("handle"):
            draw.text((bx, qy + 4), quoted["handle"], font=qhf, fill=FG_HANDLE)
        qty = qy + qav + 16
        for ln in qlines:
            _draw_rich(card, draw, qx, qty, ln, qtf, FG_TEXT, q_eh)
            qty += qtlh

        # quoted user's image(s) (whole, stacked under their text)
        qyy = qty + 4
        for im in qimgs:
            _paste_rounded(card, im, qx + (qinner - im.width) // 2, qyy, 14)
            qyy += im.height + gap

        # quoted post metadata
        if quote_meta_h:
            qmeta_top = (
                qy
                + qav
                + 16
                + len(qlines) * qtlh
                + qimg_block
                + 8
            )
            _draw_post_metadata(
                draw,
                qx,
                qmeta_top,
                qinner,
                quoted_metadata,
                qmeta_f,
                icon_size=22,
            )

    # footer
    _tracked(draw, (PAD_X, foot_top), domain.upper(), ff, FG_FOOT, 2)

    buf = io.BytesIO()
    card.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()

# ── Fetch / metadata ─────────────────────────────────────────
async def fetch_html(url: str):
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=HTTP_TIMEOUT
    ) as client:
        r = await client.get(url)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "").lower()
        if "html" not in ctype:
            raise ValueError(f"unsupported content-type: {ctype or 'unknown'}")
        return r.text, str(r.url)


def _meta(soup: BeautifulSoup, *names):
    for name in names:
        tag = soup.find("meta", property=name) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return tag["content"].strip()
    return None


def _icon_url(soup: BeautifulSoup, base_url: str) -> str:
    """Best favicon: apple-touch-icon > any icon link > /favicon.ico."""
    best = None
    for link in soup.find_all("link"):
        rel = link.get("rel") or []
        rel = " ".join(rel).lower() if isinstance(rel, list) else str(rel).lower()
        href = link.get("href")
        if "icon" not in rel or not href:
            continue
        url = urljoin(base_url, href.strip())
        if "apple-touch-icon" in rel:
            return url
        best = best or url
    if best:
        return best
    p = urlsplit(base_url)
    return urlunsplit((p.scheme, p.netloc, "/favicon.ico", "", ""))


def extract_metadata(html_text: str, base_url: str) -> dict:
    soup = BeautifulSoup(html_text, "html.parser")
    title = _clean_text(_meta(soup, "og:title", "twitter:title")) or _clean_text(
        soup.title.string if soup.title and soup.title.string else None
    )
    desc = _clean_text(_meta(soup, "og:description", "twitter:description", "description"))
    img = _meta(soup, "og:image", "og:image:url", "twitter:image", "twitter:image:src")
    if img:
        img = urljoin(base_url, img.strip())
    domain = urlparse(base_url).netloc.replace("www.", "")
    favicon = _icon_url(soup, base_url)
    return {"title": title, "description": desc, "image": img,
            "favicon": favicon, "domain": domain}


def is_social_post(domain: str, title: str | None) -> bool:
    d = (domain or "").lower()
    if any(d == h or d.endswith("." + h) for h in SOCIAL_HOSTS) or "nitter" in d:
        return True
    return bool(title and POST_TITLE_RE.match(title))


def parse_post(meta: dict, url: str):
    """Pull (author, handle, text) out of a social post's OG metadata."""
    title = meta.get("title") or ""
    m = POST_TITLE_RE.match(title)
    if m:
        author, handle = m.group("author").strip(), m.group("handle")
    else:
        author = re.sub(r"\s*on\s+(?:X|Twitter)\b.*$", "", title, flags=re.IGNORECASE).strip()
        author = author or meta.get("domain") or ""
        handle = ""
    if not handle:                       # recover @handle from the URL path
        parts = [p for p in urlsplit(url).path.split("/") if p]
        if parts and parts[0].lower() not in ("i", "status", "home", "intent", "s"):
            handle = "@" + parts[0]
    text = meta.get("description") or ""
    if handle and text.rstrip().endswith(handle):   # drop redundant trailing @handle
        text = text.rstrip()[: -len(handle)].rstrip(" \u2014-\u00b7|")
    return author, handle, text


# ── X syndication (richer than OG: quoted tweet, avatars, verified, media) ──
X_HOSTS = ("x.com", "twitter.com", "mobile.twitter.com",
           "fxtwitter.com", "vxtwitter.com", "fixupx.com")
TWEET_ID_RE = re.compile(r"/status(?:es)?/(\d+)")
BADGE_BLUE = (29, 155, 240)
BADGE_GOLD = (216, 166, 30)
BADGE_GOV = (130, 140, 156)


def is_x_host(domain: str) -> bool:
    d = (domain or "").lower()
    return any(d == h or d.endswith("." + h) for h in X_HOSTS)


def _extract_tweet_id(url: str):
    m = TWEET_ID_RE.search(url or "")
    return m.group(1) if m else None


def _js_base36(num: float) -> str:
    """Mimic JS Number.prototype.toString(36) for the syndication token."""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0:
        return "0"
    neg, num = num < 0, abs(num)
    ipart = int(num)
    frac = num - ipart
    out = ""
    if ipart == 0:
        out = "0"
    else:
        n = ipart
        while n:
            out = digits[n % 36] + out
            n //= 36
    if frac > 0:
        out += "."
        for _ in range(20):
            frac *= 36
            d = int(frac)
            out += digits[d]
            frac -= d
            if frac == 0:
                break
    return ("-" if neg else "") + out


def _x_token(tweet_id: str) -> str:
    return re.sub(r"(0+|\.)", "", _js_base36((int(tweet_id) / 1e15) * math.pi))


def _safe_dict(value):
    return value if isinstance(value, dict) else {}


def _safe_list(value):
    return value if isinstance(value, list) else []


def _safe_text(value):
    return value if isinstance(value, str) else ""


def _safe_url(value):
    from urllib.parse import urlsplit

    if not isinstance(value, str):
        return None

    try:
        parsed = urlsplit(value)

        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
        ):
            return value

    except ValueError:
        pass

    return None


def _verified_color(u: dict):
    u = _safe_dict(u)
    vt = _safe_text(u.get("verified_type")).lower()

    if vt == "business":
        return BADGE_GOLD

    if vt == "government":
        return BADGE_GOV

    if (
        u.get("is_blue_verified") is True
        or u.get("verified") is True
    ):
        return BADGE_BLUE

    return None


def _user_fields(u: dict) -> dict:
    u = _safe_dict(u)
    sn = _safe_text(u.get("screen_name")).lstrip("@")

    return {
        "name": _safe_text(u.get("name")),
        "handle": ("@" + sn) if sn else "",
        "avatar": (
            _safe_url(u.get("profile_image_url_https"))
            or _safe_url(u.get("profile_image_url"))
        ),
        "verified": _verified_color(u),
    }


def _all_media(node: dict, limit: int = 4):
    node = _safe_dict(node)
    urls = []

    for media in _safe_list(node.get("mediaDetails")):
        url = _safe_url(
            _safe_dict(media).get("media_url_https")
        )

        if url and url not in urls:
            urls.append(url)

    video = _safe_dict(node.get("video"))
    poster = _safe_url(video.get("poster"))

    if poster and poster not in urls:
        urls.append(poster)

    return urls[:limit]


def _moving_media(node: dict):
    """Normalize syndication moving media safely."""
    node = _safe_dict(node)

    def variants_for(items, type_key, url_key):
        variants = {}

        for item in _safe_list(items):
            item = _safe_dict(item)

            if item.get(type_key) != "video/mp4":
                continue

            url = _safe_url(item.get(url_key))

            if not url:
                continue

            bitrate = _fx_nonnegative_int(
                item.get("bitrate")
            ) or 0

            variants[url] = max(
                bitrate, variants.get(url, 0)
            )

        return sorted(
            [
                {"url": url, "bitrate": bitrate}
                for url, bitrate in variants.items()
            ],
            key=lambda item: item["bitrate"],
            reverse=True,
        )

    def aspect_ratio(value):
        values = _safe_list(value)

        if len(values) < 2:
            return None

        width = _fx_nonnegative_int(values[0])
        height = _fx_nonnegative_int(values[1])

        return [width, height] if width and height else None

    for media in _safe_list(node.get("mediaDetails")):
        media = _safe_dict(media)
        kind = _safe_text(media.get("type")).lower()

        if kind not in {"video", "animated_gif"}:
            continue

        info = _safe_dict(media.get("video_info"))

        variants = variants_for(
            info.get("variants"),
            "content_type",
            "url",
        )

        if not variants:
            continue

        original = _safe_dict(media.get("original_info"))
        best = variants[0]

        return {
            "kind": kind,
            "url": best["url"],
            "poster": _safe_url(media.get("media_url_https")),
            "width": _fx_nonnegative_int(
                original.get("width")
            ) or 0,
            "height": _fx_nonnegative_int(
                original.get("height")
            ) or 0,
            "aspect_ratio": aspect_ratio(
                info.get("aspect_ratio")
            ),
            "bitrate": best["bitrate"],
            "variants": variants,
        }

    video = _safe_dict(node.get("video"))

    variants = variants_for(
        video.get("variants"),
        "type",
        "src",
    )

    if not variants:
        return None

    best = variants[0]
    content_type = _safe_text(
        video.get("contentType")
    ).lower()

    return {
        "kind": (
            "animated_gif"
            if content_type == "gif"
            else "video"
        ),
        "url": best["url"],
        "poster": _safe_url(video.get("poster")),
        "width": 0,
        "height": 0,
        "aspect_ratio": aspect_ratio(
            video.get("aspectRatio")
        ),
        "bitrate": best["bitrate"],
        "variants": variants,
    }


async def fetch_x_syndication(tweet_id: str):
    if not tweet_id:
        return None
    url = ("https://cdn.syndication.twimg.com/tweet-result"
           f"?id={tweet_id}&token={_x_token(tweet_id)}&lang=en")
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True, timeout=HTTP_TIMEOUT,
        ) as client:
            r = await client.get(url)
            if r.status_code != 200:
                log.warning("x syndication %s -> %s", tweet_id, r.status_code)
                return None
            return r.json()
    except Exception as e:  # noqa: BLE001
        log.warning("x syndication failed: %s", e)
        return None


def _clean_tweet_text(node: dict) -> str:
    node = _safe_dict(node)

    text = (
        _safe_text(node.get("text"))
        or _safe_text(node.get("full_text"))
    )

    entities = _safe_dict(node.get("entities"))

    for item in _safe_list(entities.get("urls")):
        item = _safe_dict(item)

        tco = _safe_text(item.get("url"))
        display = _safe_text(item.get("display_url"))
        expanded = _safe_text(item.get("expanded_url"))

        if tco:
            text = text.replace(
                tco,
                "" if "/status/" in expanded else display,
            )

    media = (
        _safe_list(node.get("mediaDetails"))
        + _safe_list(entities.get("media"))
    )

    for item in media:
        url = _safe_text(_safe_dict(item).get("url"))

        if url:
            text = text.replace(url, "")

    return re.sub(r"\s+", " ", text).strip()


async def fetch_x_metadata(tweet_id: str):
    """Fetch FxTwitter status data for enrichment or full fallback."""
    if not tweet_id:
        return None

    url = f"https://api.fxtwitter.com/2/status/{tweet_id}"

    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
            timeout=HTTP_TIMEOUT,
        ) as client:
            r = await client.get(url)

            if r.status_code != 200:
                log.warning("x metadata enrichment %s -> %s",
                            tweet_id, r.status_code)
                return None

            payload = r.json()
            status = payload.get("status")

            if not isinstance(status, dict):
                log.warning("x metadata enrichment %s returned no status",
                            tweet_id)
                return None

            return status

    except Exception as e:  # noqa: BLE001
        log.warning("x metadata enrichment failed: %s", e)
        return None


def _enrichment_metadata(node: dict | None):
    node = _safe_dict(node)
    metadata = {}

    for field in ("likes", "replies", "reposts", "views", "bookmarks"):
        value = _fx_nonnegative_int(node.get(field))

        if value is not None:
            metadata[field] = value

    return metadata


def _merge_x_metadata(target: dict | None, source: dict | None):
    """Merge verified FxTwitter engagement metadata into one post object."""
    if not isinstance(target, dict) or not isinstance(source, dict):
        return False

    target_id = str(target.get("id") or "")
    source_id = str(source.get("id") or "")

    if not target_id or not source_id or target_id != source_id:
        return False

    target.setdefault("metadata", {}).update(_enrichment_metadata(source))
    return True


def enrich_x_metadata(parsed: dict | None, source: dict | None):
    """Enrich normalized syndication data while preserving post hierarchy."""
    if not isinstance(parsed, dict) or not isinstance(source, dict):
        return parsed

    _merge_x_metadata(parsed, source)

    quoted = parsed.get("quoted")
    source_quote = source.get("quote")

    if isinstance(quoted, dict) and isinstance(source_quote, dict):
        _merge_x_metadata(quoted, source_quote)

    return parsed


def _post_metadata(node: dict | None):
    node = _safe_dict(node)
    metadata = {}

    created_at = _safe_text(node.get("created_at"))

    if created_at:
        metadata["created_at"] = created_at

    field_map = {
        "favorite_count": "likes",
        "retweet_count": "reposts",
        "bookmark_count": "bookmarks",
        "view_count": "views",
    }

    for source, target in field_map.items():
        value = _fx_nonnegative_int(node.get(source))

        if value is not None:
            metadata[target] = value

    replies = _fx_nonnegative_int(node.get("reply_count"))

    if replies is None:
        replies = _fx_nonnegative_int(
            node.get("conversation_count")
        )

    if replies is not None:
        metadata["replies"] = replies

    return metadata


def parse_syndication(data: dict):
    """Normalize syndication posts, including media-only posts."""
    if not isinstance(data, dict):
        return None

    def normalize(node):
        return {
            "id": str(node.get("id_str") or node.get("id") or ""),
            "text": _clean_tweet_text(node),
            "media": _all_media(node),
            "moving_media": _moving_media(node),
            "metadata": _post_metadata(node),
        }

    out = normalize(data)
    out["main"] = _user_fields(data.get("user"))
    out["quoted"] = None

    q = _safe_dict(data.get("quoted_tweet"))

    if q:
        quote = normalize(q)
        quote.update(_user_fields(q.get("user")))

        if (
            quote["id"]
            and quote["id"] != out["id"]
            and (
                quote["name"]
                or quote["handle"]
                or quote["text"]
                or quote["media"]
                or quote["moving_media"]
            )
        ):
            out["quoted"] = quote

    if not out["id"]:
        return None

    if not out["main"]["name"] and not out["main"]["handle"]:
        return None

    if not (
        out["text"]
        or out["media"]
        or out["moving_media"]
        or out["quoted"]
    ):
        return None

    return out



def _fx_nonnegative_int(value):
    """Normalize optional non-negative integer values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value >= 0 else None


def _fx_user_fields(author):
    author = _safe_dict(author)
    verification = _safe_dict(author.get("verification"))
    verified = None

    if verification.get("verified") is True:
        kind = _safe_text(verification.get("type")).lower()

        if kind == "business":
            verified = BADGE_GOLD
        elif kind == "government":
            verified = BADGE_GOV
        else:
            verified = BADGE_BLUE

    screen_name = _safe_text(
        author.get("screen_name")
    ).lstrip("@")

    return {
        "name": _safe_text(author.get("name")),
        "handle": ("@" + screen_name) if screen_name else "",
        "avatar": _safe_url(author.get("avatar_url")),
        "verified": verified,
    }


def _fx_post_metadata(node):
    """Normalize FxTwitter timestamps and engagement metadata."""
    from datetime import datetime, timezone

    metadata = _enrichment_metadata(node)
    timestamp = _fx_nonnegative_int(node.get("created_timestamp"))

    if timestamp is not None:
        try:
            metadata["created_at"] = datetime.fromtimestamp(
                timestamp, timezone.utc
            ).isoformat()
        except (ValueError, OverflowError, OSError):
            pass

    if "created_at" not in metadata:
        created = node.get("created_at")
        if isinstance(created, str) and created:
            try:
                metadata["created_at"] = datetime.strptime(
                    created, "%a %b %d %H:%M:%S %z %Y"
                ).isoformat()
            except ValueError:
                pass

    return metadata


def _fx_media_items(node):
    """Reconcile ordered FxTwitter media collections."""
    from copy import deepcopy

    media = _safe_dict(
        _safe_dict(node).get("media")
    )

    result = []
    identities = {}

    for field in ("all", "photos", "videos"):
        for item in _safe_list(media.get(field)):
            if not isinstance(item, dict):
                continue

            media_id = item.get("id")
            url = _safe_url(item.get("url"))

            keys = []

            if isinstance(media_id, (str, int)) and media_id:
                keys.append(("id", str(media_id)))

            if url:
                keys.append(("url", url))

            if not keys:
                continue

            matches = {
                identities[key]
                for key in keys
                if key in identities
            }

            if len(matches) > 1:
                continue

            if matches:
                index = next(iter(matches))
                existing = result[index]

                old_id = existing.get("id")

                if (
                    old_id and media_id
                    and str(old_id) != str(media_id)
                ):
                    continue

                for key, value in item.items():
                    if not existing.get(key):
                        existing[key] = deepcopy(value)

                formats = _safe_list(
                    existing.get("formats")
                )

                for variant in _safe_list(
                    item.get("formats")
                ):
                    if variant not in formats:
                        formats.append(deepcopy(variant))

                if formats:
                    existing["formats"] = formats

            else:
                index = len(result)
                result.append(deepcopy(item))

            for key in keys:
                identities[key] = index

    return result


def _fx_all_media(node, limit=4):
    """Normalize photo URLs and moving-media posters."""
    urls = []

    for item in _fx_media_items(node):
        kind = str(item.get("type") or "").lower()

        if kind in {"video", "gif", "animated_gif"}:
            url = item.get("thumbnail_url")
        elif kind in {"photo", "image"}:
            url = item.get("url")
        else:
            continue

        url = _safe_url(url)

        if url and url not in urls:
            urls.append(url)

    return urls[:limit]


def _fx_moving_media(node):
    """Normalize moving media and retain alternative MP4 variants."""
    for item in _fx_media_items(node):
        kind = str(item.get("type") or "").lower()

        if kind not in {"video", "gif", "animated_gif"}:
            continue

        variants = []
        seen = set()

        formats = item.get("formats") or []
        if not isinstance(formats, list):
            formats = []

        for variant in formats:
            if not isinstance(variant, dict):
                continue

            if str(variant.get("container") or "").lower() != "mp4":
                continue

            url = _safe_url(variant.get("url"))

            if not url or url in seen:
                continue

            seen.add(url)

            variants.append({
                "url": url,
                "bitrate": _fx_nonnegative_int(
                    variant.get("bitrate")
                ) or 0,
            })

        direct = _safe_url(item.get("url"))
        media_format = str(item.get("format") or "").lower()

        if (
            isinstance(direct, str)
            and direct
            and direct not in seen
            and (
                media_format == "video/mp4"
                or direct.split("?", 1)[0].lower().endswith(".mp4")
            )
        ):
            variants.append({
                "url": direct,
                "bitrate": 0,
            })

        if not variants:
            continue

        variants.sort(
            key=lambda variant: variant["bitrate"],
            reverse=True,
        )

        best = variants[0]

        width = _fx_nonnegative_int(item.get("width")) or 0
        height = _fx_nonnegative_int(item.get("height")) or 0

        return {
            "kind": (
                "animated_gif"
                if kind in {"gif", "animated_gif"}
                else "video"
            ),
            "url": best["url"],
            "poster": _safe_url(item.get("thumbnail_url")),
            "width": width,
            "height": height,
            "aspect_ratio": [width, height] if width and height else None,
            "bitrate": best["bitrate"],
            "variants": variants,
        }

    return None


def parse_fxtwitter(data, expected_id):
    """Normalize an FxTwitter status into Gabriel's existing post model."""
    if not isinstance(data, dict):
        return None

    post_id = str(data.get("id") or "")

    if not post_id or post_id != str(expected_id):
        return None

    author = _fx_user_fields(data.get("author"))
    text = data.get("text")

    if not isinstance(text, str):
        text = ""

    media = _fx_all_media(data)
    moving = _fx_moving_media(data)

    quoted = None
    quote = data.get("quote")

    if isinstance(quote, dict) and quote.get("id"):
        quote_id = str(quote["id"])

        if quote_id != post_id:
            quote_text = quote.get("text")

            quoted = {
                "id": quote_id,
                **_fx_user_fields(quote.get("author")),
                "text": (
                    quote_text.strip()
                    if isinstance(quote_text, str)
                    else ""
                ),
                "media": _fx_all_media(quote),
                "moving_media": _fx_moving_media(quote),
                "metadata": _fx_post_metadata(quote),
            }

    if not author["name"] and not author["handle"]:
        return None

    if not text.strip() and not media and not moving and not quoted:
        return None

    return {
        "id": post_id,
        "main": author,
        "text": text.strip(),
        "media": media,
        "moving_media": moving,
        "metadata": _fx_post_metadata(data),
        "quoted": quoted,
    }




def _reconcile_moving_media(primary, fallback):
    """Merge variants only when media identity is established."""
    from copy import deepcopy

    if not primary:
        return deepcopy(fallback)

    if not fallback:
        return primary

    if primary.get("kind") != fallback.get("kind"):
        return primary

    primary_urls = set(moving_media_urls(primary))
    fallback_urls = set(moving_media_urls(fallback))

    # A shared post ID alone does not establish video identity.
    if not primary_urls.intersection(fallback_urls):
        return primary

    variants = {}

    for moving in (primary, fallback):
        url = _safe_url(moving.get("url"))

        if url:
            bitrate = _fx_nonnegative_int(
                moving.get("bitrate")
            ) or 0

            variants[url] = max(
                bitrate, variants.get(url, 0)
            )

        for variant in _safe_list(moving.get("variants")):
            variant = _safe_dict(variant)
            url = _safe_url(variant.get("url"))

            if url:
                bitrate = _fx_nonnegative_int(
                    variant.get("bitrate")
                ) or 0

                variants[url] = max(
                    bitrate, variants.get(url, 0)
                )

    result = deepcopy(primary)

    result["variants"] = sorted(
        [
            {"url": url, "bitrate": bitrate}
            for url, bitrate in variants.items()
        ],
        key=lambda item: item["bitrate"],
        reverse=True,
    )

    for field in ("poster", "width", "height", "aspect_ratio"):
        if not result.get(field) and fallback.get(field):
            result[field] = deepcopy(fallback[field])

    return result


def _merge_x_post_fields(target, fallback):
    """Recover missing fields without replacing existing post content."""
    if not isinstance(target, dict) or not isinstance(fallback, dict):
        return False

    target_id = str(target.get("id") or "")
    fallback_id = str(fallback.get("id") or "")

    if not target_id or target_id != fallback_id:
        return False

    if not target.get("text") and fallback.get("text"):
        target["text"] = fallback["text"]

    if not target.get("media") and fallback.get("media"):
        target["media"] = list(fallback["media"])

    target["moving_media"] = _reconcile_moving_media(
        target.get("moving_media"),
        fallback.get("moving_media"),
    )

    metadata = target.setdefault("metadata", {})

    for key, value in fallback.get("metadata", {}).items():
        if metadata.get(key) is None:
            metadata[key] = value

    return True


def _merge_x_author_fields(target, fallback):
    """Recover missing author fields without changing known identity."""
    if not isinstance(target, dict) or not isinstance(fallback, dict):
        return

    target_handle = target.get("handle")
    fallback_handle = fallback.get("handle")

    if (
        target_handle
        and fallback_handle
        and target_handle.casefold() != fallback_handle.casefold()
    ):
        return

    for key in ("name", "handle", "avatar"):
        if not target.get(key) and fallback.get(key):
            target[key] = fallback[key]


def merge_x_post(primary, fallback):
    """Enrich matching normalized posts while preserving their hierarchy."""
    if not _merge_x_post_fields(primary, fallback):
        return primary

    _merge_x_author_fields(
        primary.get("main"),
        fallback.get("main"),
    )

    primary_quote = primary.get("quoted")
    fallback_quote = fallback.get("quoted")

    if primary_quote is None and isinstance(fallback_quote, dict):
        primary["quoted"] = fallback_quote.copy()

    elif isinstance(primary_quote, dict) and isinstance(fallback_quote, dict):
        if _merge_x_post_fields(primary_quote, fallback_quote):
            _merge_x_author_fields(primary_quote, fallback_quote)

    return primary



def requested_x_status_id(url):
    """Recognize X status identity independently of page metadata."""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(url)

        if parsed.scheme not in {"http", "https"}:
            return None

        host = (parsed.hostname or "").lower()

        if not is_x_host(host):
            return None

        import re

        match = re.fullmatch(
            r"/(?:[^/]+/status|i/web/status)/([0-9]+)(?:/.*)?",
            parsed.path,
        )

        return match.group(1) if match else None

    except (TypeError, ValueError):
        return None


async def resolve_x_post(tweet_id):
    """Resolve X posts through primary and fallback providers."""
    if not tweet_id:
        return None

    tweet_id = str(tweet_id)
    primary = None
    raw_fx = None
    fallback = None

    try:
        primary = parse_syndication(
            await fetch_x_syndication(tweet_id)
        )

        if primary and primary.get("id") != tweet_id:
            log.warning(
                "x syndication identity mismatch for %s",
                tweet_id,
            )
            primary = None

    except Exception as exc:
        log.warning(
            "x syndication normalization failed for %s: %s",
            tweet_id, exc,
        )

    try:
        raw_fx = await fetch_x_metadata(tweet_id)
        fallback = parse_fxtwitter(raw_fx, tweet_id)

    except Exception as exc:
        log.warning(
            "x fxtwitter normalization failed for %s: %s",
            tweet_id, exc,
        )

    if primary:
        if fallback:
            merge_x_post(primary, fallback)

        # Preserve the existing engagement enrichment behavior.
        if isinstance(raw_fx, dict):
            if str(raw_fx.get("id") or "") == tweet_id:
                enrich_x_metadata(primary, raw_fx)

        log.info(
            "x post %s resolved via syndication; moving=%s quote=%s",
            tweet_id,
            bool(primary.get("moving_media")),
            bool(primary.get("quoted")),
        )

        return primary

    if fallback:
        log.info(
            "x post %s resolved via fxtwitter fallback; moving=%s quote=%s",
            tweet_id,
            bool(fallback.get("moving_media")),
            bool(fallback.get("quoted")),
        )

        return fallback

    log.warning(
        "x post %s unavailable from both providers; using OG fallback",
        tweet_id,
    )

    return None


async def download_moving_media(url: str | None, destination: Path):
    """Download moving media with a hard size cap."""
    if not url:
        return None

    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=HTTP_TIMEOUT,
        ) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()

                declared = response.headers.get("content-length")
                if declared:
                    try:
                        if int(declared) > MAX_MOVING_MEDIA_BYTES:
                            log.warning(
                                "moving media too large (%s bytes), skipping",
                                declared,
                            )
                            return None
                    except ValueError:
                        pass

                total = 0
                with destination.open("wb") as handle:
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_MOVING_MEDIA_BYTES:
                            log.warning(
                                "moving media exceeded %d bytes, skipping",
                                MAX_MOVING_MEDIA_BYTES,
                            )
                            handle.close()
                            destination.unlink(missing_ok=True)
                            return None
                        handle.write(chunk)

        return destination

    except Exception as e:  # noqa: BLE001
        destination.unlink(missing_ok=True)
        log.warning("moving media download failed: %s", e)
        return None


def probe_media(path: Path):
    """Return normalized ffprobe metadata for a local media file."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        log.warning("ffprobe was not found on PATH")
        return None

    command = [
        ffprobe,
        "-v", "error",
        "-show_entries",
        "format=duration,size:stream=index,codec_type,codec_name,width,height",
        "-of", "json",
        str(path),
    ]

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        )
        payload = json.loads(result.stdout)
    except Exception as e:  # noqa: BLE001
        log.warning("ffprobe failed: %s", e)
        return None

    streams = payload.get("streams") or []
    video = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    audio = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"),
        None,
    )

    if not video:
        return None

    fmt = payload.get("format") or {}

    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0

    try:
        size_bytes = int(fmt.get("size") or path.stat().st_size)
    except (TypeError, ValueError, OSError):
        size_bytes = 0

    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "duration": duration,
        "video_codec": video.get("codec_name") or "",
        "audio_codec": (audio or {}).get("codec_name") or "",
        "has_audio": audio is not None,
        "size_bytes": size_bytes,
    }



def moving_media_urls(moving):
    """Return unique MP4 candidates in preferred download order."""
    if not isinstance(moving, dict):
        return []

    urls = []

    def add(url):
        if (
            isinstance(url, str)
            and url.startswith(("https://", "http://"))
            and url not in urls
        ):
            urls.append(url)

    add(moving.get("url"))

    variants = moving.get("variants") or []

    if isinstance(variants, list):
        variants = [
            variant for variant in variants
            if isinstance(variant, dict)
        ]

        variants.sort(
            key=lambda variant: (
                _fx_nonnegative_int(variant.get("bitrate")) or 0
            ),
            reverse=True,
        )

        for variant in variants:
            add(variant.get("url"))

    return urls


def usable_moving_media(info):
    """Reject empty, corrupt or non-moving downloads."""
    if not isinstance(info, dict):
        return False

    try:
        duration = float(info.get("duration") or 0)

        return (
            math.isfinite(duration)
            and duration > 0
            and int(info.get("width") or 0) > 0
            and int(info.get("height") or 0) > 0
            and 0 < int(info.get("size_bytes") or 0)
                <= MAX_MOVING_MEDIA_BYTES
            and bool(info.get("video_codec"))
        )

    except (TypeError, ValueError, OverflowError):
        return False


async def download_moving_media_with_fallback(moving, destination):
    """Try available MP4 qualities until a valid source is obtained."""
    urls = moving_media_urls(moving)

    for index, url in enumerate(urls, start=1):
        destination.unlink(missing_ok=True)

        log.info(
            "moving media download attempt %d/%d",
            index, len(urls),
        )

        downloaded = await download_moving_media(url, destination)

        if not downloaded:
            log.warning(
                "moving media variant %d/%d unavailable",
                index, len(urls),
            )
            continue

        info = await asyncio.to_thread(probe_media, destination)

        if usable_moving_media(info):
            log.info(
                "moving media variant %d/%d accepted: %sx%s",
                index, len(urls),
                info["width"], info["height"],
            )
            return destination

        log.warning(
            "moving media variant %d/%d failed validation",
            index, len(urls),
        )

        destination.unlink(missing_ok=True)

    destination.unlink(missing_ok=True)
    log.warning("all moving media variants exhausted")
    return None


def extract_video_poster(source_media):
    """Recover a layout poster from the first decodable video frame."""
    ffmpeg = shutil.which("ffmpeg")

    if not ffmpeg:
        log.warning("poster recovery requires ffmpeg")
        return None

    with tempfile.TemporaryDirectory(prefix="gabriel-poster-") as tmp:
        poster_path = Path(tmp) / "poster.png"

        command = [
            ffmpeg,
            "-nostdin",
            "-v", "error",
            "-y",
            "-i", str(source_media),
            "-map", "0:v:0",
            "-frames:v", "1",
            "-an",
            str(poster_path),
        ]

        try:
            subprocess.run(
                command,
                capture_output=True,
                check=True,
                timeout=30,
            )

            with Image.open(poster_path) as image:
                image.load()
                return image.convert("RGB")

        except Exception as exc:
            log.warning("video poster recovery failed: %s", exc)
            return None


def render_animated_post_card(
    author,
    handle,
    text,
    domain,
    source_media: Path,
    avatar: Image.Image | None = None,
    poster: Image.Image | None = None,
    verified=None,
    metadata=None,
    output_path: Path | None = None,
):
    """Render a Gabriel post card whose media region contains moving video."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        log.warning("ffmpeg was not found on PATH")
        return None

    if poster is None:
        log.warning("animated card requires a poster image for layout")
        return None

    shell_png, layout = render_post_card(
        author,
        handle,
        text,
        domain,
        avatar=avatar,
        images=[poster],
        verified=verified,
        metadata=metadata,
        return_layout=True,
    )

    media_rect = layout.get("media_rect")
    if not media_rect:
        log.warning("animated card has no media layout rectangle")
        return None

    x, y, width, height = media_rect

    if output_path is None:
        raise ValueError("output_path is required")

    with tempfile.TemporaryDirectory(prefix="gabriel-render-") as tmp:
        shell_path = Path(tmp) / "shell.png"
        mask_path = Path(tmp) / "media-mask.png"
        shell_path.write_bytes(shell_png)

        # Use Pillow for the same 16 px rounded geometry as static cards.
        mask = Image.new("L", (width, height), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, width - 1, height - 1],
            radius=16,
            fill=255,
        )
        mask.save(mask_path)

        # The shell and mask are static inputs. The moving source remains the
        # timeline master, so the finished card ends when the source ends.
        filter_graph = (
            f"[1:v]scale={width}:{height}:flags=lanczos,format=rgba[media];"
            f"[2:v]format=gray[mask];"
            f"[media][mask]alphamerge[rounded];"
            f"[0:v][rounded]overlay={x}:{y}:shortest=1[composite];"
            f"[composite]pad=ceil(iw/2)*2:ceil(ih/2)*2[outv]"
        )

        command = [
            ffmpeg,
            "-y",
            "-loop", "1",
            "-i", str(shell_path),
            "-i", str(source_media),
            "-loop", "1",
            "-i", str(mask_path),
            "-filter_complex", filter_graph,
            "-map", "[outv]",
            "-map", "1:a?",
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-shortest",
        ]

        source_probe = probe_media(source_media)
        if not source_probe:
            log.warning("animated card source could not be probed")
            return None

        duration = source_probe.get("duration") or 0
        if duration <= 0:
            log.warning("animated card source has no usable duration")
            return None

        if source_probe.get("has_audio"):
            command.extend([
                "-c:a", "aac",
                "-b:a", "160k",
            ])
        else:
            command.append("-an")

        # The shell and mask are looped still images, so explicitly use the
        # moving source duration as the output timeline boundary.
        command.extend([
            "-t", f"{duration:.6f}",
            str(output_path),
        ])

        try:
            subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=True,
                timeout=120,
            )
        except subprocess.CalledProcessError as e:
            output_path.unlink(missing_ok=True)
            stderr = (e.stderr or "").strip()
            if stderr:
                log.warning(
                    "animated card render failed (ffmpeg exit %s): %s",
                    e.returncode,
                    stderr,
                )
            else:
                log.warning(
                    "animated card render failed (ffmpeg exit %s)",
                    e.returncode,
                )
            return None
        except Exception as e:  # noqa: BLE001
            output_path.unlink(missing_ok=True)
            log.warning("animated card render failed: %s", e)
            return None

    return output_path if output_path.is_file() else None


async def fetch_image(url: str | None):
    if not url:
        return None
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=HTTP_TIMEOUT
        ) as client:
            r = await client.get(url)
            r.raise_for_status()
            if len(r.content) > MAX_IMAGE_BYTES:
                log.warning("hero too large (%d bytes), skipping", len(r.content))
                return None
            img = Image.open(io.BytesIO(r.content))
            img.load()                      # force decode now so errors land here
            return img
    except Exception as e:  # noqa: BLE001
        log.warning("hero image failed: %s", e)
        return None


async def fetch_favicon(url: str | None):
    if not url:
        return None
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=HTTP_TIMEOUT
        ) as client:
            r = await client.get(url)
            r.raise_for_status()
            if len(r.content) > MAX_FAVICON_BYTES:
                return None
            img = Image.open(io.BytesIO(r.content))
            img.load()
            return img
    except Exception as e:  # noqa: BLE001
        log.warning("favicon failed: %s", e)
        return None

# ── Access control  (mirrors ytbot's group auto-watch model) ─
def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_USERS or user_id == OWNER_ID


def can_use_context(user_id: int, chat_id: int, chat_type: str) -> bool:
    """Groups/supergroups: anyone. Private: owner (or allow-listed). Else: no."""
    if chat_type in ("group", "supergroup"):
        return True
    if chat_type == "private":
        return ALLOW_ALL_USERS or user_id in ALLOWED_USERS or is_admin(user_id)
    return False


def auto_watch_disabled_for_chat(chat) -> bool:
    if not chat or getattr(chat, "type", None) not in ("group", "supergroup"):
        return False
    return int(chat.id) in AUTO_WATCH_DISABLED_CHAT_IDS


def message_has_native_media(message) -> bool:
    """Skip passive link-watch when the message already carries Telegram media."""
    if not message:
        return False
    attrs = ("photo", "video", "animation", "document", "audio", "voice", "video_note")
    return any(bool(getattr(message, a, None)) for a in attrs)

# ── Handlers ─────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        f"I'm {BOT_NAME} (v{BOT_VERSION}). Send me a link and I'll reply with a "
        "preview card.\nWorks best on news and blog articles."
    )


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner-only: report what Gabriel currently has on disk / in memory."""
    user = update.effective_user
    if not user or not is_admin(user.id):
        return
    log_size = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    files, total = _dir_stats(CACHE_DIR)
    await update.effective_message.reply_text(
        f"<b>{BOT_NAME} v{BOT_VERSION}</b>\n"
        f"log: {_human_size(log_size)}\n"
        f"cache: {files} file(s), {_human_size(total)}\n"
        f"dedup: {len(_recent)} in memory",
        parse_mode=ParseMode.HTML,
    )


async def cmd_clean(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner-only: wipe the cache dir, truncate the log, clear the dedup cache."""
    user = update.effective_user
    if not user or not is_admin(user.id):
        return
    _, cache_bytes = _dir_stats(CACHE_DIR)
    removed = _wipe_dir(CACHE_DIR)
    log_freed = _truncate_log()
    dedup = len(_recent)
    _recent.clear()
    await update.effective_message.reply_text(
        f"Cleaned.\n"
        f"cache: removed {removed} file(s) ({_human_size(cache_bytes)})\n"
        f"log: freed {_human_size(log_freed)}\n"
        f"dedup: cleared {dedup} entr{'y' if dedup == 1 else 'ies'}"
    )


def build_caption(title: str, url: str) -> str:
    title = (title or "").strip()
    if len(title) > MAX_TITLE_CHARS:
        title = title[: MAX_TITLE_CHARS - 1].rstrip() + "\u2026"
    parts = [f"<b>{html.escape(title)}</b>"]
    if url:
        parts.append(url)
    return "\n".join(parts)


def _caption_truncate(value, limit):
    """Truncate visible text conservatively using UTF-16 units."""
    value = (value or "").strip()

    if limit <= 0:
        return ""

    if len(value.encode("utf-16-le")) // 2 <= limit:
        return value

    result = []
    remaining = limit - 1

    for character in value:
        units = 2 if ord(character) > 0xFFFF else 1

        if units > remaining:
            break

        result.append(character)
        remaining -= units

    return "".join(result).rstrip() + "\u2026"


def build_x_caption(author, handle, text, url):
    """Build a compact, linked Telegram caption for an X post."""
    import re

    post_id = requested_x_status_id(url)

    if not post_id:
        return build_post_caption(author, text, url)

    author = author.strip() if isinstance(author, str) else ""
    handle = handle.strip().lstrip("@") if isinstance(handle, str) else ""
    text = text.strip() if isinstance(text, str) else ""

    valid_handle = bool(
        re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle)
    )

    post_url = f"https://x.com/i/web/status/{post_id}"

    if valid_handle:
        profile_url = f"https://x.com/{handle}"
        post_url = f"{profile_url}/status/{post_id}"

        if author and author.casefold() != handle.casefold():
            suffix = f" (@{handle})"
            name = _caption_truncate(
                author,
                160 - len(suffix),
            ) + suffix
        else:
            name = f"@{handle}"

        heading = (
            f'<a href="{html.escape(profile_url, quote=True)}">'
            f'{html.escape(name)}</a>'
        )
    else:
        name = _caption_truncate(author, 160)
        heading = f"<b>{html.escape(name)}</b>" if name else ""

    heading_units = len(name.encode("utf-16-le")) // 2

    if text:
        budget = 1024 - heading_units - bool(heading) - 2
        visible = "\u201c" + _caption_truncate(text, budget) + "\u201d"
    else:
        visible = "\U0001f517"

    post_link = (
        f'<a href="{html.escape(post_url, quote=True)}">'
        f'{html.escape(visible)}</a>'
    )

    return "\n".join(part for part in (heading, post_link) if part)


def build_post_caption(title: str, text: str, url: str) -> str:
    """Caption for posts: title line, the post text in quotes, then the link."""
    parts = []
    title = (title or "").strip()
    if title:
        parts.append(f"<b>{html.escape(title)}</b>")
    text = (text or "").strip()
    if text:
        if len(text) > 600:                       # keep caption under Telegram's limit
            text = text[:599].rstrip() + "\u2026"
        parts.append(f"\u201c{html.escape(text)}\u201d")
    if url:
        parts.append(url)
    return "\n".join(parts)


def _is_telegram_host(domain: str) -> bool:
    d = (domain or "").lower()
    return d in ("t.me", "telegram.me") or d.endswith(".t.me")


async def handle_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or not user or not msg.text:
        return
    if not can_use_context(user.id, chat.id, chat.type):
        return
    if auto_watch_disabled_for_chat(chat):
        return
    if message_has_native_media(msg):
        return

    m = URL_RE.search(msg.text)
    if not m:                       # silent in groups when there's no link
        return
    url = m.group(0).rstrip(").,]\"'")

    if is_duplicate(chat.id, clean_url(url)):
        return

    await context.bot.send_chat_action(msg.chat_id, ChatAction.UPLOAD_PHOTO)

    animated = None
    animated_kind = None
    animated_args = None
    x_caption_author = None
    x_caption_handle = None

    try:
        original_x_id = requested_x_status_id(url)

        try:
            page_html, final = await fetch_html(url)

        except Exception as exc:
            if not original_x_id:
                raise

            log.warning(
                "x page retrieval failed for %s; trying providers: %s",
                original_x_id, exc,
            )

            page_html, final = "", url

        meta = extract_metadata(page_html, final)
        og = await fetch_image(meta["image"])
        big = og is not None and min(og.size) >= MIN_HERO_PX
        post_text = None

        final_x_id = requested_x_status_id(final)

        tweet_id = original_x_id or final_x_id

        if tweet_id or is_social_post(meta["domain"], meta["title"]):
            syn = None

            if tweet_id:
                syn = await resolve_x_post(tweet_id)

                if syn:
                    meta["domain"] = "x.com"

                    if original_x_id:
                        final = url

            if syn:                              # richer X path: real avatars, verified, quote
                post_text = syn["text"]
                x_caption_author = syn["main"]["name"]
                x_caption_handle = syn["main"]["handle"]
                main_av = await fetch_image(syn["main"]["avatar"])
                media_imgs = [
                    im for im in
                    [await fetch_image(u) for u in syn["media"]]
                    if im
                ]

                if syn["quoted"]:
                    q_av = await fetch_image(syn["quoted"]["avatar"])
                    q_imgs = [
                        im for im in
                        [await fetch_image(u) for u in syn["quoted"]["media"]]
                        if im
                    ]
                    png = await asyncio.to_thread(
                        render_quote_card,
                        syn["main"],
                        syn["text"],
                        syn["quoted"],
                        meta["domain"],
                        main_av,
                        q_av,
                        media_imgs,
                        q_imgs,
                        syn["metadata"],
                        syn["quoted"]["metadata"],
                    )
                else:
                    png = await asyncio.to_thread(
                        render_post_card,
                        syn["main"]["name"],
                        syn["main"]["handle"],
                        syn["text"],
                        meta["domain"],
                        main_av,
                        media_imgs,
                        syn["main"]["verified"],
                        syn["metadata"],
                    )

                    # Animated X cards currently target the main, non-quote
                    # post. Any failure leaves the static PNG above intact.
                    moving = syn.get("moving_media")
                    if moving:
                        animated_kind = moving.get("kind")
                        animated_args = {
                            "moving": moving,
                            "avatar": main_av,
                            "poster_url": moving.get("poster"),
                            "author": syn["main"]["name"],
                            "handle": syn["main"]["handle"],
                            "text": syn["text"],
                            "domain": meta["domain"],
                            "verified": syn["main"]["verified"],
                            "metadata": syn["metadata"],
                        }
            else:                                # OG fallback (X without syndication, or t.me)
                author, handle, text = parse_post(meta, final)
                post_text = text
                if tweet_id and final_x_id == tweet_id:
                    x_caption_author = author
                    x_caption_handle = handle
                png = await asyncio.to_thread(
                    render_post_card,
                    author,
                    handle,
                    text,
                    meta["domain"],
                    None if big else og,
                    [og] if big else None,
                )
        else:
            favicon = await fetch_favicon(meta.get("favicon"))
            png = await asyncio.to_thread(
                render_card,
                meta["title"],
                meta["description"],
                meta["domain"],
                og if big else None,
                favicon,
            )

    except Exception as e:  # noqa: BLE001
        log.warning("card build failed for %s: %s", url, e)
        if chat.type == "private":  # stay quiet in groups; just notify in DMs
            await msg.reply_text("Couldn't build a card for that link.")
        return

    title = meta["title"] or meta["domain"]
    link = "" if _is_telegram_host(meta["domain"]) else clean_url(final)
    if tweet_id:
        caption = build_x_caption(
            x_caption_author,
            x_caption_handle,
            post_text if syn or final_x_id == tweet_id else None,
            url if original_x_id else final,
        )
    else:
        caption = (
            build_post_caption(title, post_text, link)
            if post_text else build_caption(title, link)
        )

    # Try the moving-card path only after the normal static card has been
    # built successfully. Static PNG remains the fallback for every failure.
    if animated_args:
        try:
            with tempfile.TemporaryDirectory(prefix="gabriel-send-") as tmp:
                tmp_dir = Path(tmp)
                source_path = tmp_dir / "source.mp4"
                output_path = tmp_dir / "gabriel.mp4"

                moving = animated_args["moving"]
                downloaded = await download_moving_media_with_fallback(
                    moving,
                    source_path,
                )

                poster = None

                if downloaded:
                    poster = await fetch_image(
                        animated_args["poster_url"]
                    )

                    if poster is None:
                        log.info(
                            "moving media poster unavailable; "
                            "recovering from video"
                        )

                        poster = await asyncio.to_thread(
                            extract_video_poster,
                            source_path,
                        )

                    if poster is None:
                        log.warning(
                            "moving media poster recovery exhausted; "
                            "using static fallback"
                        )

                if downloaded and poster is not None:
                    animated = await asyncio.to_thread(
                        render_animated_post_card,
                        animated_args["author"],
                        animated_args["handle"],
                        animated_args["text"],
                        animated_args["domain"],
                        source_path,
                        animated_args["avatar"],
                        poster,
                        animated_args["verified"],
                        animated_args["metadata"],
                        output_path,
                    )

                if animated:
                    await context.bot.send_chat_action(
                        msg.chat_id,
                        ChatAction.UPLOAD_VIDEO,
                    )

                    with animated.open("rb") as media_file:
                        if animated_kind == "animated_gif":
                            await msg.reply_animation(
                                animation=media_file,
                                caption=caption,
                                parse_mode=ParseMode.HTML,
                            )
                        else:
                            await msg.reply_video(
                                video=media_file,
                                caption=caption,
                                parse_mode=ParseMode.HTML,
                                supports_streaming=True,
                            )
                    return

        except Exception as e:  # noqa: BLE001
            log.warning(
                "animated card failed for %s; using static fallback: %s",
                url,
                e,
            )

    await msg.reply_photo(
        photo=png,
        caption=caption,
        parse_mode=ParseMode.HTML,
    )

# ── Main ─────────────────────────────────────────────────────
def main():
    request = HTTPXRequest(connect_timeout=20, read_timeout=40, write_timeout=60)
    app = ApplicationBuilder().token(BOT_TOKEN).request(request).build()
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("clean", cmd_clean))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_url))
    print(f"{BOT_NAME} v{BOT_VERSION} - starting (debug={DEBUG_MODE})")
    app.run_polling()


if __name__ == "__main__":
    main()
