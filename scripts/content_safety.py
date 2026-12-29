#!/usr/bin/env python3
"""Deterministic social-post sanitization and code-blob rejection gate.

Shared by draft insertion (social_draft_studio / prepare_content_fallback) and
dispatch (publish_buffer / handle_telegram_callback). Stdlib only.
"""
from __future__ import annotations

import html
import re

try:
    from . import platform_routing as _routing
except ImportError:
    import platform_routing as _routing

# Copy-only output contract helpers (also re-exported below for callers/tests).
strip_meta_preamble = _routing.strip_meta_preamble
strip_meta_framing = _routing.strip_meta_framing
clean_copy_only = _routing.clean_copy_only
sanitize_copy_only = _routing.sanitize_copy_only
to_copy_only = _routing.to_copy_only
enforce_copy_only = _routing.enforce_copy_only
validate_copy_only = _routing.validate_copy_only
reject_meta_preamble = _routing.reject_meta_preamble
meta_preamble_reason = _routing.meta_preamble_reason
copy_only_rejection_reason = _routing.copy_only_rejection_reason
contains_meta_preamble = _routing.contains_meta_preamble
is_meta_preamble = _routing.is_meta_preamble
neutralize_gender_phrasing = _routing.neutralize_gender_phrasing
normalize_insa_positioning = _routing.normalize_insa_positioning

# ---------------------------------------------------------------------------
# Privacy blocklist: reject personal-life keywords in published copy.
# ---------------------------------------------------------------------------
_PRIVACY_BLOCKLIST = (
    (re.compile(r"\b(mother|father|mom|dad|sister|brother|spouse|partner|children|kid|kiddo)\b", re.IGNORECASE), "family_member"),
    (re.compile(r"\b(wife|husband|fianc[eé]|significant other)\b", re.IGNORECASE), "marriage_relationship"),
    (re.compile(r"\b(cancer|tumour|tumor|chemotherapy|radiation|diagnosis|terminal|chronic illness|mental health|depression|anxiety)\b", re.IGNORECASE), "health_condition"),
    (re.compile(r"\b(street|avenue|road|highway|apt|unit|suite|floor|city|state|zip|postal|address|location|residence|home)\b", re.IGNORECASE), "physical_address"),
    (re.compile(r"\b(ssn|social security|sin|national id|passport|driver.*lic|id.*number|employee.*id)\b", re.IGNORECASE), "personal_id"),
    (re.compile(r"\b(account balance|bank account|balance|salary|wage|pay|earnings|compensation| stipend)\b", re.IGNORECASE), "financial_data"),
)

# Zero-width (\u200b-\u200f), BOM (\ufeff), soft hyphen, word joiner, bidi marks.
_INVISIBLE_RE = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_MOJIBAKE_RE = re.compile(r"dY[`\u2019'\"~^?]{1,4}|\ufffd")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)

_CODE_FINGERPRINT_RE = re.compile(
    r"(\bVisitor\b.*\bextends\b|\bextends\s*\(\s*Mixin|\bassocPath\s*\(|"
    r"\b_0x[0-9a-f]{4,}\b|\bwebpackChunk|\bfunction\s*\(\s*\)\s*\{)"
)
_LONG_LINE_NO_WS_RE = re.compile(r"^[^\s]{300,}$", re.MULTILINE)
_LONG_LINE_MINIFIED_RE = re.compile(r"^.{300,}$", re.MULTILINE)
_LONG_IDENT_RE = re.compile(r"\b[A-Za-z_$][A-Za-z0-9_$]{40,}\b")
_SYMBOL_RE = re.compile(r"[{}\[\]()<>:;=+\-*/%&|^!~?#$@`\"'\\]")

MIN_REJECT_LEN = 100
MAX_SYMBOL_DENSITY = 0.35


def _symbol_density(text: str) -> float:
    non_space = re.sub(r"\s+", "", text)
    if not non_space:
        return 0.0
    return len(_SYMBOL_RE.findall(text)) / len(non_space)


def code_rejection_reason(text: str) -> str | None:
    """Return a deterministic reason if text is a minified JS/code blob."""
    s = text or ""
    if not s.strip():
        return None
    if _CODE_FINGERPRINT_RE.search(s):
        return "code_fingerprint"
    if _LONG_LINE_NO_WS_RE.search(s):
        return "minified_long_line_no_whitespace"
    if len(s) < MIN_REJECT_LEN:
        return None
    if _LONG_IDENT_RE.search(s):
        return "minified_identifier"
    if any(len(line) > 300 and _symbol_density(line) > 0.25 for line in s.splitlines()):
        return "dense_long_line"
    if _symbol_density(s) > MAX_SYMBOL_DENSITY:
        return "high_symbol_density"
    return None


def is_code_blob(text: str) -> bool:
    return code_rejection_reason(text) is not None


# Aliases used across draft/dispatch scripts.
looks_like_code_blob = is_code_blob
is_code_density_rejected = is_code_blob


def sanitize_post_text(
    text: str,
    *,
    destination: str = "generic",
    reject_code: bool = True,
    max_len: int = 5000,
) -> str:
    """Strip invisible/control/mojibake chars and reject minified code blobs.

    Returns sanitized plain text, or raises ValueError on a code-density
    rejection. Callers should treat ValueError as a hard queue/dispatch block.
    """
    s = str(text or "")
    s = _INVISIBLE_RE.sub("", s)
    s = _CONTROL_RE.sub("", s)
    s = _MOJIBAKE_RE.sub("", s)
    s = s.replace("\r\n", "\n").replace("\xa0", " ")
    had_content = bool(s.strip())
    # Copy-only output contract: strip meta preambles/rubrics/framework framing.
    s = strip_meta_preamble(s)
    # Privacy blocklist: reject personal-life keywords.
    s = reject_privacy_keywords(s)
    if reject_code:
        if had_content and not s.strip():
            raise ValueError("meta_preamble_rejected:empty_copy")
        reason = meta_preamble_reason(s)
        if reason:
            raise ValueError(f"meta_preamble_rejected:{reason}")
        reason = code_rejection_reason(s)
        if reason:
            raise ValueError(f"code_density_rejected:{reason}")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    if (destination or "generic").strip().lower() != "generic":
        return escape_markup(s, destination)
    return s


def escape_markup(text: str, destination: str = "generic") -> str:
    """Escape markup cleanly per destination without inventing formatting."""
    s = str(text or "")
    s = _HTML_TAG_RE.sub(" ", s)
    s = _MD_HEADING_RE.sub("", s)
    s = s.replace("**", "").replace("__", "")
    dest = (destination or "generic").strip().lower()
    if dest in {"telegram", "tg", "@as_hakimo"}:
        # sendMessage uses plain text (no parse_mode); escape stray angle brackets only.
        s = s.replace("<", "&lt;").replace(">", "&gt;")
    elif dest in {"linkedin", "x", "threads", "ig", "instagram", "tiktok"}:
        # Plain-text platforms: strip raw angle-bracket artifacts; keep & readable.
        s = s.replace("<", "").replace(">", "")
    else:
        s = html.escape(s, quote=False)
    return re.sub(r"[ \t]+", " ", s).strip()


def sanitize_for_destination(text: str, destination: str = "generic") -> str:
    """Full sanitize + destination-safe markup escaping."""
    return sanitize_post_text(text, destination=destination)


# Shared channel formatter (re-exported for callers importing content_safety).
try:
    from .formatter import CHANNEL_PROFILES, format_for_channel, normalize_channel
except ImportError:
    from formatter import CHANNEL_PROFILES, format_for_channel, normalize_channel


def _privacy_blocklist_reason(text: str) -> str | None:
    """Return a privacy category if text contains a blocked personal-life keyword."""
    s = str(text or "")
    for pattern, category in _PRIVACY_BLOCKLIST:
        if pattern.search(s):
            return category
    return None


def reject_privacy_keywords(text: str) -> str:
    """Strip or reject personal-life keywords from text; raise ValueError if found."""
    s = str(text or "")
    reason = _privacy_blocklist_reason(s)
    if reason:
        raise ValueError(f"privacy_blocked:{reason}")
    return s


# Alias for callers.
reject_personal_life_keywords = reject_privacy_keywords


def __getattr__(name: str):
    """Expose the canonical platform routing matrix from content_safety too."""
    return getattr(_routing, name)
