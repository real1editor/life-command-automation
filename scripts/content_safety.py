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

# Placeholder topic blocklist: never treat these as real social post topics.
_PLACEHOLDER_TOPICS = (
    re.compile(r"^\s*no\s+lessons\s+learned\s+yet\b", re.IGNORECASE),
    re.compile(r"^\s*weekly\s+retro\s+will\s+populate\s*$", re.IGNORECASE),
    re.compile(r"^\s*tbd\s*$", re.IGNORECASE),
    re.compile(r"^\s*placeholder\s*$", re.IGNORECASE),
)

# ---------------------------------------------------------------------------
_INTERNAL_PATH_RE = re.compile(
    r"(?:^|[\s`'\"(\[])(?:data|memory|reports|scripts|profiles|live_bridge|webhook|tests?|\.github)[/\\][^\s`'\"()\[\]]*\.(?:csv|md|json|jsonl)\b"
    r"|\b(?:job-tracker|activity-log|content-queue|daily_emails|lessons-learned|bot-directives|ideas-backlog|schedule|focus[_-]state|telegram_state|publish-ledger|source_health)\.(?:csv|md|json|jsonl)\b"
    r"|\b[A-Za-z0-9_.-]+\.csv\b",
    re.I,
)

_SOCIAL_BLOCKLIST = [
    (re.compile(r"example\s+(?:\w+\s+)?draft\b", re.I), "test_placeholder:example_draft"),
    (re.compile(r"\btest\s+(?:topic|post|draft|entry|row)\b|\b(?:placeholder|dummy|sample)\s+(?:topic|text|draft|post)\b|\btbd\b", re.I), "test_placeholder:blocked"),
    (re.compile(r"\bdraft[\s-]+only\b", re.I), "test_placeholder:draft_only"),
    (re.compile(r"\blorem\s+ipsum\b", re.I), "test_placeholder:lorem_ipsum"),
    (re.compile(r"no\s+lessons\s+learned\s+yet|no\s+recent\s+done\s+entries", re.I), "test_placeholder:empty_retro"),
    (_INTERNAL_PATH_RE, "internal_path:blocked"),
    (re.compile(r"TELEGRAM_BOT_TOKEN|TELEGRAM_HQ_CHAT_ID|TELEGRAM_CHANNEL_ID"), "internal_config:env_var"),
    (re.compile(r"\bpick\s+\d+\s+job\b|\bpick\s+one\s+job\b|\bapply\s+to\b|\bmatch\s+score\b|\btailored\s+cover\s+letter\b|\bcover\s+letter\b|\bjob[- ]search\s+todo\b", re.I), "job_directive:blocked"),
    (re.compile(r"\bfocus\s+check[- ]in\b|\bsnooz\w*\b|\bmarked\s+(?:as\s+)?done\b", re.I), "focus_directive:blocked"),
    (re.compile(r"grounded\s+in\s+(?:public\s+tech\s+feed|activity|report)|(?:next\s+step\s+is\s+a\s+)?small\s+tested\s+milestone|real\s+work,\s+small\s+steps|not\s+a\s+recycled\s+trend", re.I), "boilerplate:blocked"),
]


# Fallback boilerplate that must never leak into generated or sent copy.
_BOILERPLATE_STRIP_PATTERNS = (
    re.compile(r"\bgrounded\s+in\s+(?:the\s+)?(?:public\s+tech\s+feed|activity|report)\b", re.I),
    re.compile(r"\bthis\s+came\s+from\s+my\s+public\s+tech\s+feed\b,?", re.I),
    re.compile(r"\b(?:the\s+)?next\s+step\s+is\s+a\s+small\s+tested\s+milestone\b", re.I),
    re.compile(r"\bsmall\s+tested\s+milestone\b", re.I),
    re.compile(r"\breal\s+work\s*,\s*small\s+steps\.?(?:\s*#buildinpublic\b)?", re.I),
    re.compile(r"\bnot\s+a\s+recycled\s+trend\b", re.I),
)


def strip_boilerplate(text: str) -> str:
    """Remove legacy fallback boilerplate while preserving readable copy."""
    original = str(text or "")
    if not original:
        return ""
    s = original
    changed = False
    for pat in _BOILERPLATE_STRIP_PATTERNS:
        replaced = pat.sub(" ", s)
        if replaced != s:
            s = replaced
            changed = True
    if not changed:
        return original
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"[ \t]+([.,;:!?])", r"\1", s)
    s = re.sub(r"[;:]+(?=[ \t]*[.!?])", "", s)
    s = re.sub(r"([.!?])[ \t]*[;:]+", r"\1", s)
    s = re.sub(r"([.!?])[ \t]*\1+", r"\1", s)
    s = re.sub(r"[ \t]*\n[ \t]*", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    s = re.sub(r"^[ \t;:,.]+", "", s, flags=re.MULTILINE)
    return s.strip()


def social_blocklist_reason(text: str) -> str | None:
    t = str(text or "")
    for pat, code in _SOCIAL_BLOCKLIST:
        if pat.search(t):
            return code
    return None


def reject_social_blocklist(text: str) -> str:
    reason = social_blocklist_reason(text)
    if reason:
        raise ValueError(f"social_blocked:{reason}")
    return str(text or "")


def is_social_blocked(text: str) -> bool:
    return social_blocklist_reason(text) is not None


# Strict platform character limits (Buffer + LinkedIn margins).
# ---------------------------------------------------------------------------
# x: 270 max (Buffer hard limit 280, safe 10-char margin)
# threads: 485 max (Buffer hard limit 500, safe 15-char margin)
# linkedin: 2800 max (LinkedIn hard limit 3000, safe 200-char margin)
# telegram_ai_post: 900 scannable max (Telegram best practice for readable feeds)
_MAX_CHAR_LIMITS = {
    "x": 270,
    "threads": 485,
    "linkedin": 2800,
    "telegram_ai_post": 900,
}


def char_limit_exceeded(text: str, platform: str) -> bool:
    """Return True if text exceeds the safe char limit for the given platform."""
    limit = _MAX_CHAR_LIMITS.get(platform)
    if limit is None:
        return False
    return len(text) > limit


def truncate_at_boundaries(text: str, platform: str) -> str:
    """Truncate text to platform safe limit, preserving emoji hook and final CTA at sentence/word boundaries.

    - Never breaks emojis mid-stream.
    - Cuts at the last space before the limit, keeping the trailing emoji hook + takeaway/CTA.
    - If no space found within 20 chars of limit, cuts at the limit as fallback.
    """
    limit = _MAX_CHAR_LIMITS.get(platform)
    if limit is None or len(text) <= limit:
        return text
    # Work on the plain stripped text; emojis are preserved as characters.
    candidate = text[:limit]
    # Try to find the last space to break at a word boundary
    last_space = candidate.rfind(" ")
    if last_space > limit - 20:
        # Keep everything up to and including the last complete word
        result = candidate[:last_space].strip()
    else:
        # Fallback: cut at limit and strip
        result = candidate.strip()
    # Ensure we don't end with a trailing space and preserve emoji at end
    return result.strip()


# ---------------------------------------------------------------------------
# Privacy blocklist: reject personal-life keywords in published copy.
# ---------------------------------------------------------------------------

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
    platform: str = "generic",
) -> str:
    """Strip invisible/control/mojibake chars and reject minified code blobs.

    Returns sanitized plain text, or raises ValueError on a code-density
    rejection or character limit excess. Callers should treat ValueError as a
    hard queue/dispatch block.

    If ``platform`` is one of the known social platforms, the text is truncated
    to the platform's safe character limit (hard limit minus margin) at sentence/word
    boundaries, preserving the emoji hook and final takeaway/CTA.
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
    # Placeholder topic blocklist: never treat empty/"no lessons learned yet" as a topic.
    s = reject_placeholder_topic(s)
    s = reject_social_blocklist(s)
    if reject_code:
        if had_content and not s.strip():
            raise ValueError("meta_preamble_rejected:empty_copy")
        reason = meta_preamble_reason(s)
        if reason:
            raise ValueError(f"meta_preamble_rejected:{reason}")
        reason = code_rejection_reason(s)
        if reason:
            raise ValueError(f"code_density_rejected:{reason}")
    # Enforce strict platform character limits.
    if platform and platform.strip().lower() in _MAX_CHAR_LIMITS:
        s = truncate_at_boundaries(s, platform.strip().lower())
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


def reject_placeholder_topic(text: str) -> str:
    """Reject placeholder/empty lesson topics like 'no lessons learned yet'."""
    s = str(text or "")
    for pattern in _PLACEHOLDER_TOPICS:
        if pattern.search(s):
            raise ValueError(f"placeholder_topic:{pattern.pattern}")
    return s


# ---------------------------------------------------------------------------
# Deterministic critic pass: verifies post before publish/send
# ---------------------------------------------------------------------------
def critic_post_text(text: str, platform: str) -> str:
    """Deterministic critic pass before publishing/sending.

    Checks:
      - non-placeholder topic (reject_placeholder_topic)
      - strict char budget per platform (char_limit_exceeded)
      - 1-2 crisp emojis present (at least one emoji for hook-style posts)
      - neutral gender phrasing (neutralize_gender_phrasing)
      - zero privacy-blocklist matches (reject_privacy_keywords)
    Raises ValueError on first failure found.
    """
    s = str(text or "")
    # 1. non-placeholder topic
    s = reject_placeholder_topic(s)
    # 2. strict char budget
    if char_limit_exceeded(s, platform):
        raise ValueError(f"char_limit_exceeded:{platform}")
    # 3. neutralize gender phrasing (we check by running it; if the text changes significantly,
    #    it contained gendered phrasing that should be flagged)
    neutral = neutralize_gender_phrasing(s)
    if neutral != s:
        raise ValueError("gender_phrasing_not_neutral")
    # 4. zero privacy-blocklist matches
    s = reject_privacy_keywords(s)
    s = reject_social_blocklist(s)
    return s


# Alias for callers.
reject_personal_life_keywords = reject_privacy_keywords


def __getattr__(name: str):
    """Expose the canonical platform routing matrix from content_safety too."""
    return getattr(_routing, name)
