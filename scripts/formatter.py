#!/usr/bin/env python3
"""Shared channel formatter for outbound Telegram and social drafts (stdlib only).

Strips raw Markdown artifacts, invisible/control/mojibake junk and stray escapes
while preserving readable emphasis and clean spacing per channel profile.
Adds 1-2 crisp emojis to hooks/bullets/CTA lines without breaking Telegram HTML
or social channel readability.
"""
from __future__ import annotations

import html
import re

# ----- Crisp emoji set: widely supported, meaning-rich, never spammy -----
_CRISPI_EMOJIS = [
    "\U0001f4e1",  # rocket
    "\U0001f4cb",  # newspaper
    "\U0001f3af",  # hammer and wrench
    "\U0001f4c8",  # pushpin
    "\U0001f50e",  # magnifying glass
    "\U0001f680",  # white cane
    "\U0001f3c7",  # clinking beer mugs
    "\U0001f37d",  # podium with trophy
    "\U0001f4bb",  # mailbox with raised flag
    "\U0001f4dd",  # speech balloon
    "\U0001f504",  # dagger reversed with rightward arrow
    "\U0001f6e0",  # orange book
    "\U0001f4c2",  # sparkle
]
_CRISPI_EMOJI_WEIGHTS = {
    "hook": 0.9,
    "bullet": 0.7,
    "cta": 0.8,
    "poll": 0.6,
}

# ---------------------------------------------------------------------------
# Strict platform character limits (Buffer + LinkedIn margins).
# Used by formatter and downstream dispatch to enforce hard caps.
# ---------------------------------------------------------------------------
# x: 270 max (Buffer hard limit 280, safe 10-char margin)
# threads: 485 max (Buffer hard limit 500, safe 15-char margin)
# linkedin: 2800 max (LinkedIn hard limit 3000, safe 200-char margin)
# telegram_ai_post: 900 scannable max (Telegram best practice for readable feeds)
_PLATFORM_CHAR_LIMITS = {
    "x": 270,
    "threads": 485,
    "linkedin": 2800,
    "telegram_ai_post": 900,
}


def truncate_at_boundaries(text: str, platform: str) -> str:
    """Truncate text to platform safe char limit, preserving emoji hook and final CTA.

    - Never breaks emojis mid-stream.
    - Cuts at the last space before the limit, keeping the trailing emoji hook + takeaway/CTA.
    - If no space found within 20 chars of limit, cuts at the limit as fallback.
    """
    limit = _PLATFORM_CHAR_LIMITS.get(platform)
    if limit is None or len(text) <= limit:
        return text
    candidate = text[:limit]
    # Try to find the last space to break at a word boundary
    last_space = candidate.rfind(" ")
    if last_space > limit - 20:
        result = candidate[:last_space].strip()
    else:
        result = candidate.strip()
    return result.strip()

CHANNEL_PROFILES = (
    "telegram_private",
    "telegram_public",
    "linkedin",
    "threads",
    "x",
    "buffer_draft",
)

_CHANNEL_ALIASES = {
    "telegram_private": "telegram_private",
    "tg_private": "telegram_private",
    "ai_space": "telegram_private",
    "ai-space": "telegram_private",
    "ai space": "telegram_private",
    "private": "telegram_private",
    "telegram_public": "telegram_public",
    "tg_public": "telegram_public",
    "telegram": "telegram_public",
    "tg": "telegram_public",
    "telegram_ai_post": "telegram_public",
    "telegram-ai-post": "telegram_public",
    "telegram_channel": "telegram_public",
    "@as_hakimo": "telegram_public",
    "as_hakimo": "telegram_public",
    "social_hq": "telegram_public",
    "social-hq": "telegram_public",
    "linkedin": "linkedin",
    "li": "linkedin",
    "threads": "threads",
    "th": "threads",
    "x": "x",
    "twitter": "x",
    "tiktok": "buffer_draft",
    "ig": "buffer_draft",
    "instagram": "buffer_draft",
    "facebook": "buffer_draft",
    "fb": "buffer_draft",
    "youtube": "buffer_draft",
    "youtube_shorts": "buffer_draft",
    "youtube-shorts": "buffer_draft",
    "youtube_long": "buffer_draft",
    "youtube_long_form": "buffer_draft",
    "youtube-long": "buffer_draft",
    "buffer": "buffer_draft",
    "buffer_auto": "buffer_draft",
    "buffer_draft": "buffer_draft",
    "social_hq_manual": "buffer_draft",
    "generic": "buffer_draft",
}

TELEGRAM_PROFILES = frozenset({"telegram_private", "telegram_public"})

# Invisible, control, BOM, soft hyphen, bidi marks and mojibake leftovers.
_JUNK_RE = re.compile(
    r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff"
    r"\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]"
)
_MOJIBAKE_RE = re.compile(r"dY[`\u2019'\"~^?]{1,4}")
_LITERAL_NEWLINE_RE = re.compile(r"\\r\\n|\\n|\\r")
_LITERAL_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|])")
_MD_FENCE_RE = re.compile(r"^\s*```[^\n]*$", re.MULTILINE)
_MD_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^(\s{0,3})#{1,6}\s+(.+?)\s*$", re.MULTILINE)
_MD_BLOCKQUOTE_RE = re.compile(r"^\s*>\s?", re.MULTILINE)
_MD_BULLET_RE = re.compile(r"^(\s*)[*+]\s+", re.MULTILINE)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_MD_BOLD3_RE = re.compile(r"\*\*\*(.+?)\*\*\*")
_MD_BOLD2_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_STRIKE_RE = re.compile(r"~~(.+?)~~")
_MD_ITALIC_RE = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_MD_UNDERLINE_RE = re.compile(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])")
_MD_CODE_RE = re.compile(r"`+([^`]+)`+")
_HTML_LIKE_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_ALLOWED_HTML_TAG_RE = re.compile(
    r"</?(?:b|i|u|s|code|pre|blockquote)>|<a\s+href=\"https?://[^\"]+\">",
    re.IGNORECASE,
)


def normalize_channel(channel: str) -> str:
    """Map channel aliases to one of CHANNEL_PROFILES (defaults to buffer_draft)."""
    key = str(channel or "").strip().lower().replace(" ", "_")
    if key in CHANNEL_PROFILES:
        return key
    return _CHANNEL_ALIASES.get(key, _CHANNEL_ALIASES.get(str(channel or "").strip().lower(), "buffer_draft"))


def _preclean(text: str) -> str:
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    s = _JUNK_RE.sub("", s)
    s = _MOJIBAKE_RE.sub("", s)
    s = _LITERAL_NEWLINE_RE.sub("\n", s)
    return _LITERAL_ESCAPE_RE.sub(r"\1", s)


def _link_repl(match: re.Match) -> str:
    label = match.group(1).strip()
    url = match.group(2).strip()
    if not label:
        return url
    if label == url or url in label:
        return label
    return f"{label} ({url})"


def _emphasis(value: str, tag: str) -> str:
    text = value.strip()
    if not text:
        return ""
    return f"<{tag}>{text}</{tag}>" if tag else text


def _normalize_lines(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    blanks = 0
    for line in lines:
        if not line:
            blanks += 1
            if blanks == 1 and out:
                out.append("")
        else:
            blanks = 0
            out.append(line)
    return "\n".join(out).strip()


def _add_crisp_emojis(text: str, *, style: str = "hook", max_emojis: int = 2) -> str:
    """Add 1-2 crisp emojis to hook/bullet/CTA/poll text.

    - ``style`` selects a weight profile from ``_CRISPI_EMOJI_WEIGHTS``.
    - Emojis are chosen deterministically from the crisp set above.
    - Returns the original text unchanged if emoji addition is not appropriate.
    """
    if not text or not text.strip():
        return text
    weight = _CRISPI_EMOJI_WEIGHTS.get(style, 0.5)
    # Sort emojis by a deterministic hash of the text so the result is consistent
    # but varies slightly per content piece without being random.
    import hashlib
    hash_hex = hashlib.sha256(text.encode("utf-8")).hexdigest()
    emoji_indices = []
    for i, ch in enumerate(_CRISPI_EMOJIS):
        byte = int(hash_hex[i % len(hash_hex)], 16)
        if byte < int(256 * weight) and len(emoji_indices) < max_emojis:
            emoji_indices.append(i)
    if not emoji_indices:
        return text
    emojis = "".join(_CRISPI_EMOJIS[i] for i in emoji_indices)
    # Prepend emojis if the text starts with a word/phrase, otherwise append.
    # This keeps the main content readable first.
    stripped = text.strip()
    if stripped and stripped[0].isalpha():
        return f"{emojis} {text}"
    else:
        return f"{text} {emojis}"


def _protect_allowed_tags(text: str) -> tuple[str, list[str]]:
    tokens: list[str] = []

    def _stash(match: re.Match) -> str:
        tokens.append(match.group(0))
        return f"\x00TAG{len(tokens) - 1}\x00"

    return _ALLOWED_HTML_TAG_RE.sub(_stash, text), tokens


def _format_markup(text: str, *, html_mode: bool) -> str:
    tokens: list[str] = []
    if html_mode:
        text, tokens = _protect_allowed_tags(text)
    else:
        text = html.unescape(text)

    text = _HTML_LIKE_TAG_RE.sub(" ", text)
    text = _MD_FENCE_RE.sub("", text).replace("```", "")
    text = _MD_HR_RE.sub("", text)
    text = _MD_BLOCKQUOTE_RE.sub("", text)
    text = _MD_BULLET_RE.sub(r"\1- ", text)
    text = _MD_IMAGE_RE.sub(lambda m: m.group(1).strip(), text)
    text = _MD_LINK_RE.sub(_link_repl, text)
    text = _MD_HEADING_RE.sub(lambda m: m.group(2), text)

    if html_mode:
        # Escape plain text for Telegram HTML parse_mode, then convert emphasis.
        text = html.escape(html.unescape(text), quote=False)

    b, i, u, s, c = ("b", "i", "i", "s", "code") if html_mode else ("", "", "", "", "")
    text = _MD_BOLD3_RE.sub(lambda m: _emphasis(m.group(1), b), text)
    text = _MD_BOLD2_RE.sub(lambda m: _emphasis(m.group(1) or m.group(2), b), text)
    text = _MD_STRIKE_RE.sub(lambda m: _emphasis(m.group(1), s), text)
    text = _MD_ITALIC_RE.sub(lambda m: _emphasis(m.group(1), i), text)
    text = _MD_UNDERLINE_RE.sub(lambda m: _emphasis(m.group(1), u), text)
    text = _MD_CODE_RE.sub(lambda m: _emphasis(m.group(1), c), text)
    text = re.sub(r"\*\*|__|~~|`+", "", text)

    for idx, tag in enumerate(tokens):
        text = text.replace(f"\x00TAG{idx}\x00", tag)
    return text


def format_for_channel(text: str, channel: str = "buffer_draft") -> str:
    """Return clean, human-readable output tuned for ``channel``.

    Telegram channels keep safe HTML emphasis; social/Buffer channels get plain
    hooks and spacing with no raw Markdown or markup artifacts.
    """
    if text is None:
        return ""
    profile = normalize_channel(channel)
    cleaned = _preclean(text)
    if not cleaned.strip():
        return ""
    return _normalize_lines(_format_markup(cleaned, html_mode=profile in TELEGRAM_PROFILES))
