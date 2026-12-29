#!/usr/bin/env python3
"""Canonical platform routing, skill-pillar matrix, and copy-only draft contract.

Single source of truth for Milestone 1:
  - Buffer auto lane: ``linkedin``, ``threads``, ``x``
  - Telegram approval lane: ``telegram_ai_post`` (``@as_hakimo``, approved via Social HQ)
  - Social HQ manual copy-paste lane: ``tiktok``, ``youtube_shorts``, ``youtube_long``,
    ``instagram``, ``facebook``

The module is stdlib-only so drafts, fallbacks, dispatch, formatters, and tests can
share the same routing and copy-only rules without circular imports.
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------------------
# Canonical lanes
# ---------------------------------------------------------------------------
LANE_BUFFER = "buffer"
LANE_BUFFER_AUTO = LANE_BUFFER
LANE_TELEGRAM_APPROVAL = "telegram_approval"
LANE_SOCIAL_HQ_MANUAL = "social_hq_manual"

LANE_LABELS = {
    LANE_BUFFER: "Buffer auto lane",
    LANE_TELEGRAM_APPROVAL: "Telegram approval lane",
    LANE_SOCIAL_HQ_MANUAL: "Social HQ manual copy-paste lane",
}

# ---------------------------------------------------------------------------
# Signal kinds and their default platform lanes
# ---------------------------------------------------------------------------
SIGNAL_KIND_ENGINEERING = "engineering"
SIGNAL_KIND_INCOME_GIGS = "income_gigs"
SIGNAL_KIND_MONETIZATION = "monetization"
SIGNAL_KIND_EXPERIENCE_SHARING = "experience_sharing"

SIGNAL_KINDS = {
    SIGNAL_KIND_ENGINEERING,
    SIGNAL_KIND_INCOME_GIGS,
    SIGNAL_KIND_MONETIZATION,
    SIGNAL_KIND_EXPERIENCE_SHARING,
}

# Default platform targets per signal kind (ordered by relevance).
# - income_gigs/monetization: primarily threads, x, telegram_ai_post, facebook
# - engineering: primarily linkedin, threads, x (core engineering feed)
# - experience_sharing: primarily tiktok, youtube_shorts, youtube_long, threads, telegram_ai_post
SIGNAL_KIND_DEFAULT_PLATFORMS = {
    SIGNAL_KIND_ENGINEERING: ("linkedin", "threads", "x"),
    SIGNAL_KIND_INCOME_GIGS: ("threads", "x", "telegram_ai_post", "facebook"),
    SIGNAL_KIND_MONETIZATION: ("threads", "x", "telegram_ai_post", "facebook"),
    SIGNAL_KIND_EXPERIENCE_SHARING: (
        "tiktok",
        "youtube_shorts",
        "youtube_long",
        "threads",
        "telegram_ai_post",
    ),
}

LANE_ALIASES = {
    "buffer": LANE_BUFFER,
    "buffer_auto": LANE_BUFFER,
    "buffer-auto": LANE_BUFFER,
    "buffer auto": LANE_BUFFER,
    "telegram": LANE_TELEGRAM_APPROVAL,
    "telegram_approval": LANE_TELEGRAM_APPROVAL,
    "telegram-approval": LANE_TELEGRAM_APPROVAL,
    "telegram approval": LANE_TELEGRAM_APPROVAL,
    "social_hq": LANE_SOCIAL_HQ_MANUAL,
    "social_hq_manual": LANE_SOCIAL_HQ_MANUAL,
    "social-hq-manual": LANE_SOCIAL_HQ_MANUAL,
    "social hq manual": LANE_SOCIAL_HQ_MANUAL,
    "manual": LANE_SOCIAL_HQ_MANUAL,
    "manual_copy_paste": LANE_SOCIAL_HQ_MANUAL,
}

INSA_POSITIONING = "INSA - Software Development & Emerging Technologiesgrave"

# ---------------------------------------------------------------------------
# Strict platform character limits (Buffer + LinkedIn margins).
# Used by content_safety.py sanitize_post_text() and downstream dispatch.
# ---------------------------------------------------------------------------
# x: 270 max (Buffer hard limit 280, safe 10-char margin)
# threads: 485 max (Buffer hard limit 500, safe 15-char margin)
# linkedin: 2800 max (LinkedIn hard limit 3000, safe 200-char margin)
# telegram_ai_post: 900 scannable max (Telegram best practice for readable feeds)
PLATFORM_CHAR_LIMITS = {
    "x": 270,
    "threads": 485,
    "linkedin": 2800,
    "telegram_ai_post": 900,
}

_LINKEDIN_PILLARS = [
    "ECE/Computer Engineering",
    "AI/ML/DL",
    "networking",
    "systems architecture",
]
_TELEGRAM_PILLARS = [
    "AI tooling",
    "agentic workflows",
    "practical tech drops",
]
_VIDEO_PILLARS = [
    "skill-journey storytelling",
    "how you built your capabilities",
    "micro/long explainers",
]
_VISUAL_COMMUNITY_PILLARS = [
    "visual carousels/snapshots",
    "accessible community tech breakdowns",
]

# ---------------------------------------------------------------------------
# Canonical platform matrix
# ---------------------------------------------------------------------------
PLATFORM_ROUTING = {
    "linkedin": {
        "platform": "linkedin",
        "display_name": "LinkedIn",
        "lane": LANE_BUFFER,
        "lane_id": "buffer_auto",
        "lane_label": LANE_LABELS[LANE_BUFFER],
        "channel": "buffer",
        "buffer_platform": "linkedin",
        "format_channel": "linkedin",
        "queue_field": "LinkedIn Draft",
        "queue_fields": ["LinkedIn Draft"],
        "pillars": list(_LINKEDIN_PILLARS),
        "skill_pillars": list(_LINKEDIN_PILLARS),
        "topic_emphasis": "ECE/Computer Engineering, AI/ML/DL, networking, and systems architecture",
        "skill_emphasis": "ECE/Computer Engineering, AI/ML/DL, networking, and systems architecture",
        "positioning": INSA_POSITIONING,
        "notes": (
            "Keep INSA positioned as Software Development & Emerging Technologies "
            "graduation, not an active cybersecurity role. "
            "When a signal is about monetization/gigs/business, frame it strictly "
            "around technical consulting, system productization, or engineering economics—"
            "never hype."
        ),
    },
    "threads": {
        "platform": "threads",
        "display_name": "Threads",
        "lane": LANE_BUFFER,
        "lane_id": "buffer_auto",
        "lane_label": LANE_LABELS[LANE_BUFFER],
        "channel": "buffer",
        "buffer_platform": "threads",
        "format_channel": "threads",
        "queue_field": "Threads Draft",
        "queue_fields": ["Threads Draft"],
        "pillars": [
            "AI/ML/DL",
            "systems architecture",
            "skill-journey storytelling",
            "practical engineering takeaways",
        ],
        "skill_pillars": [
            "AI/ML/DL",
            "systems architecture",
            "skill-journey storytelling",
            "practical engineering takeaways",
        ],
        "topic_emphasis": "AI/ML/DL, systems architecture, and practical engineering takeaways",
        "skill_emphasis": "AI/ML/DL, systems architecture, and practical engineering takeaways",
    },
    "x": {
        "platform": "x",
        "display_name": "X",
        "lane": LANE_BUFFER,
        "lane_id": "buffer_auto",
        "lane_label": LANE_LABELS[LANE_BUFFER],
        "channel": "buffer",
        "buffer_platform": "x",
        "format_channel": "x",
        "queue_field": "X Draft",
        "queue_fields": ["X Draft"],
        "pillars": [
            "AI tooling",
            "agentic workflows",
            "systems architecture",
            "practical tech drops",
        ],
        "skill_pillars": [
            "AI tooling",
            "agentic workflows",
            "systems architecture",
            "practical tech drops",
        ],
        "topic_emphasis": "AI tooling, agentic workflows, systems architecture, and practical tech drops",
        "skill_emphasis": "AI tooling, agentic workflows, systems architecture, and practical tech drops",
    },
    "telegram_ai_post": {
        "platform": "telegram_ai_post",
        "display_name": "Telegram AI Post (@as_hakimo)",
        "lane": LANE_TELEGRAM_APPROVAL,
        "lane_id": "telegram_approval",
        "lane_label": LANE_LABELS[LANE_TELEGRAM_APPROVAL],
        "channel": "telegram_public",
        "channel_handle": "@as_hakimo",
        "handle": "@as_hakimo",
        "approval_via": "Social HQ",
        "approval_channel": "Social HQ",
        "requires_approval": True,
        "format_channel": "telegram_public",
        "queue_field": "Telegram Text",
        "queue_fields": ["Telegram Text"],
        "pillars": list(_TELEGRAM_PILLARS),
        "skill_pillars": list(_TELEGRAM_PILLARS),
        "topic_emphasis": "AI tooling, agentic workflows, and practical tech drops",
        "skill_emphasis": "AI tooling, agentic workflows, and practical tech drops",
    },
    "tiktok": {
        "platform": "tiktok",
        "display_name": "TikTok",
        "lane": LANE_SOCIAL_HQ_MANUAL,
        "lane_id": "social_hq_manual",
        "lane_label": LANE_LABELS[LANE_SOCIAL_HQ_MANUAL],
        "channel": "social_hq_manual",
        "manual_copy_paste": True,
        "approval_via": "Social HQ",
        "format_channel": "buffer_draft",
        "queue_field": "TikTok Caption",
        "queue_fields": ["TikTok Caption"],
        "pillars": list(_VIDEO_PILLARS),
        "skill_pillars": list(_VIDEO_PILLARS),
        "topic_emphasis": "skill-journey storytelling, how you built your capabilities, and micro/long explainers",
        "skill_emphasis": "skill-journey storytelling, how you built your capabilities, and micro/long explainers",
    },
    "youtube_shorts": {
        "platform": "youtube_shorts",
        "display_name": "YouTube Shorts",
        "lane": LANE_SOCIAL_HQ_MANUAL,
        "lane_id": "social_hq_manual",
        "lane_label": LANE_LABELS[LANE_SOCIAL_HQ_MANUAL],
        "channel": "social_hq_manual",
        "manual_copy_paste": True,
        "approval_via": "Social HQ",
        "format_channel": "buffer_draft",
        "queue_field": "YouTube Shorts Hook",
        "queue_fields": ["YouTube Shorts Hook", "YouTube Shorts Outline"],
        "pillars": list(_VIDEO_PILLARS),
        "skill_pillars": list(_VIDEO_PILLARS),
        "topic_emphasis": "skill-journey storytelling, how you built your capabilities, and micro/long explainers",
        "skill_emphasis": "skill-journey storytelling, how you built your capabilities, and micro/long explainers",
    },
    "youtube_long": {
        "platform": "youtube_long",
        "display_name": "YouTube Long-Form",
        "lane": LANE_SOCIAL_HQ_MANUAL,
        "lane_id": "social_hq_manual",
        "lane_label": LANE_LABELS[LANE_SOCIAL_HQ_MANUAL],
        "channel": "social_hq_manual",
        "manual_copy_paste": True,
        "approval_via": "Social HQ",
        "format_channel": "buffer_draft",
        "queue_field": "YouTube Long-Form Hook",
        "queue_fields": ["YouTube Long-Form Hook", "YouTube Long-Form Outline"],
        "pillars": list(_VIDEO_PILLARS),
        "skill_pillars": list(_VIDEO_PILLARS),
        "topic_emphasis": "skill-journey storytelling, how you built your capabilities, and long explainers",
        "skill_emphasis": "skill-journey storytelling, how you built your capabilities, and long explainers",
    },
    "instagram": {
        "platform": "instagram",
        "display_name": "Instagram",
        "lane": LANE_SOCIAL_HQ_MANUAL,
        "lane_id": "social_hq_manual",
        "lane_label": LANE_LABELS[LANE_SOCIAL_HQ_MANUAL],
        "channel": "social_hq_manual",
        "manual_copy_paste": True,
        "approval_via": "Social HQ",
        "format_channel": "buffer_draft",
        "queue_field": "Instagram Caption",
        "queue_fields": ["Instagram Caption"],
        "pillars": list(_VISUAL_COMMUNITY_PILLARS),
        "skill_pillars": list(_VISUAL_COMMUNITY_PILLARS),
        "topic_emphasis": "visual carousels/snapshots and accessible community tech breakdowns",
        "skill_emphasis": "visual carousels/snapshots and accessible community tech breakdowns",
    },
    "facebook": {
        "platform": "facebook",
        "display_name": "Facebook",
        "lane": LANE_SOCIAL_HQ_MANUAL,
        "lane_id": "social_hq_manual",
        "lane_label": LANE_LABELS[LANE_SOCIAL_HQ_MANUAL],
        "channel": "social_hq_manual",
        "manual_copy_paste": True,
        "approval_via": "Social HQ",
        "format_channel": "buffer_draft",
        "queue_field": "Facebook Caption",
        "queue_fields": ["Facebook Caption"],
        "pillars": list(_VISUAL_COMMUNITY_PILLARS),
        "skill_pillars": list(_VISUAL_COMMUNITY_PILLARS),
        "topic_emphasis": "visual carousels/snapshots and accessible community tech breakdowns; grounded physical business/operator ideas",
        "skill_emphasis": "visual carousels/snapshots and accessible community tech breakdowns; grounded physical business/operator ideas",
    },
}

PLATFORM_ORDER = (
    "linkedin",
    "threads",
    "x",
    "telegram_ai_post",
    "tiktok",
    "youtube_shorts",
    "youtube_long",
    "instagram",
    "facebook",
)

PLATFORM_MATRIX = PLATFORM_ROUTING
PLATFORM_CONFIG = PLATFORM_ROUTING

PLATFORM_ALIASES = {
    "linkedin": "linkedin",
    "li": "linkedin",
    "threads": "threads",
    "th": "threads",
    "x": "x",
    "twitter": "x",
    "telegram_ai_post": "telegram_ai_post",
    "telegram": "telegram_ai_post",
    "tg": "telegram_ai_post",
    "telegram_public": "telegram_ai_post",
    "telegram_channel": "telegram_ai_post",
    "@as_hakimo": "telegram_ai_post",
    "as_hakimo": "telegram_ai_post",
    "ai_post": "telegram_ai_post",
    "ai_post_channel": "telegram_ai_post",
    "tiktok": "tiktok",
    "tik_tok": "tiktok",
    "youtube_shorts": "youtube_shorts",
    "youtube_shorts_hook": "youtube_shorts",
    "yt_shorts": "youtube_shorts",
    "shorts": "youtube_shorts",
    "youtube_long": "youtube_long",
    "youtube_long_form": "youtube_long",
    "youtube_longform": "youtube_long",
    "yt_long": "youtube_long",
    "instagram": "instagram",
    "ig": "instagram",
    "facebook": "facebook",
    "fb": "facebook",
}

BUFFER_AUTO_PLATFORMS = tuple(
    p for p in PLATFORM_ORDER if PLATFORM_ROUTING[p]["lane"] == LANE_BUFFER
)
TELEGRAM_APPROVAL_PLATFORMS = tuple(
    p for p in PLATFORM_ORDER if PLATFORM_ROUTING[p]["lane"] == LANE_TELEGRAM_APPROVAL
)
SOCIAL_HQ_MANUAL_PLATFORMS = tuple(
    p for p in PLATFORM_ORDER if PLATFORM_ROUTING[p]["lane"] == LANE_SOCIAL_HQ_MANUAL
)

# Common aliases used by callers/tests.
BUFFER_PLATFORMS = BUFFER_AUTO_PLATFORMS
TELEGRAM_PLATFORMS = TELEGRAM_APPROVAL_PLATFORMS
SOCIAL_HQ_PLATFORMS = SOCIAL_HQ_MANUAL_PLATFORMS
SOCIAL_HQ_MANUAL_TARGETS = SOCIAL_HQ_MANUAL_PLATFORMS

LANE_TARGETS = {
    LANE_BUFFER: BUFFER_AUTO_PLATFORMS,
    LANE_TELEGRAM_APPROVAL: TELEGRAM_APPROVAL_PLATFORMS,
    LANE_SOCIAL_HQ_MANUAL: SOCIAL_HQ_MANUAL_PLATFORMS,
}
LANES = tuple(LANE_TARGETS)

SKILL_PILLARS = {p: list(PLATFORM_ROUTING[p]["skill_pillars"]) for p in PLATFORM_ORDER}
PLATFORM_SKILL_PILLARS = SKILL_PILLARS
PLATFORM_EMPHASIS = {p: PLATFORM_ROUTING[p]["skill_emphasis"] for p in PLATFORM_ORDER}


def normalize_platform(platform: object) -> str:
    """Return the canonical target key for a platform name/alias."""
    key = str(platform or "").strip().lower().replace("-", "_").replace(" ", "_")
    key = re.sub(r"_+", "_", key).strip("_")
    return PLATFORM_ALIASES.get(key, key)


def get_platform_config(platform: object) -> dict | None:
    return PLATFORM_ROUTING.get(normalize_platform(platform))


def require_platform_config(platform: object) -> dict:
    cfg = get_platform_config(platform)
    if cfg is None:
        raise KeyError(f"Unknown platform target: {platform!r}")
    return cfg


def platform_config(platform: object) -> dict | None:
    return get_platform_config(platform)


def normalize_lane(lane: object) -> str | None:
    key = str(lane or "").strip().lower().replace("-", "_").replace(" ", "_")
    return LANE_ALIASES.get(key)


def classify_platform(platform: object) -> str | None:
    cfg = get_platform_config(platform)
    return cfg["lane"] if cfg else None


def classify_lane(platform: object) -> str | None:
    return classify_platform(platform)


def platform_lane(platform: object) -> str | None:
    return classify_platform(platform)


def routing_lane(platform: object) -> str | None:
    return classify_platform(platform)


def is_supported_platform(platform: object) -> bool:
    return get_platform_config(platform) is not None


def is_buffer_lane(platform: object) -> bool:
    return classify_platform(platform) == LANE_BUFFER


def is_buffer_auto(platform: object) -> bool:
    return is_buffer_lane(platform)


def is_telegram_approval_lane(platform: object) -> bool:
    return classify_platform(platform) == LANE_TELEGRAM_APPROVAL


def is_social_hq_manual_lane(platform: object) -> bool:
    return classify_platform(platform) == LANE_SOCIAL_HQ_MANUAL


def platforms_for_lane(lane: object) -> tuple[str, ...]:
    key = normalize_lane(lane)
    return LANE_TARGETS.get(key or "", ())


def platform_pillars(platform: object) -> list[str]:
    cfg = get_platform_config(platform)
    return list(cfg["skill_pillars"]) if cfg else []


def platform_skill_pillars(platform: object) -> list[str]:
    return platform_pillars(platform)


def platform_emphasis(platform: object) -> str:
    cfg = get_platform_config(platform)
    return cfg["skill_emphasis"] if cfg else ""


def platform_queue_fields(platform: object) -> list[str]:
    cfg = get_platform_config(platform)
    return list(cfg["queue_fields"]) if cfg else []


def platform_format_channel(platform: object, default: str = "buffer_draft") -> str:
    cfg = get_platform_config(platform)
    return cfg["format_channel"] if cfg else default


def all_platforms() -> tuple[str, ...]:
    return PLATFORM_ORDER


def route_signal_by_kind(signal_kind: str) -> tuple[str, ...]:
    """Return the default platform targets for a given signal kind."""
    return SIGNAL_KIND_DEFAULT_PLATFORMS.get(
        signal_kind, ("linkedin", "threads", "x")
    )


def is_income_gigs_signal(signal: object) -> bool:
    """Check if a signal dict carries an income_gigs or monetization kind."""
    return bool(signal and isinstance(signal, dict)) and signal.get("kind") in {
        SIGNAL_KIND_INCOME_GIGS,
        SIGNAL_KIND_MONETIZATION,
    }


def is_engineering_signal(signal: object) -> bool:
    """Check if a signal dict carries an engineering kind."""
    return bool(signal and isinstance(signal, dict)) and signal.get("kind") == SIGNAL_KIND_ENGINEERING


# ---------------------------------------------------------------------------
# Copy-only output contract
# ---------------------------------------------------------------------------
_PREAMBLE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:sure|certainly|of course|absolutely|okay|ok)[\s,!.:-]+)?"
    r"(?:here(?:'s|’s| is| are)|below(?: is| are)|this is|the following is|"
    r"i(?:'ve| have) (?:drafted|created|written|prepared))\b"
    r"(?:\s+(?:a|an|the|your|my|some|short|quick|ready|copy[- ]only))?"
    r"[^:\n]{0,200}?"
    r"\b(?:guide|framework|rubric|guidelines?|template|draft|post|caption|script|"
    r"outline|checklist|breakdown|plan|copy)\b[^:\n]*",
    re.IGNORECASE,
)

_META_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*"
    r"(?:rubric|evaluation criteria|scoring criteria|grading criteria|guidelines?|"
    r"instructions?|constraints?|framework|meta(?: notes?)?|why this works|"
    r"explanation|rationale|quality checklist|copy checklist|checklist|"
    r"content guidelines?|posting guidelines?|formatting guidelines?|"
    r"notes? for (?:you|posting))"
    r"\s*(?:\*\*)?\s*[:\-]?\s*",
    re.IGNORECASE,
)

_META_STRONG_RE = re.compile(
    r"\b(?:rubric|evaluation criteria|scoring criteria|grading criteria|"
    r"copy checklist|quality checklist|posting guidelines|content guidelines|"
    r"here(?:'s| is) a guide|here(?:'s| is) a framework|"
    r"here(?:'s| is) the framework|here(?:'s| is) the rubric)\b",
    re.IGNORECASE,
)

_COPY_LABEL_RE = re.compile(
    r"^\s*(?:draft|post|caption|copy|body|final copy|message|"
    r"telegram(?: post| text)?|linkedin(?: post)?|tiktok(?: caption)?|"
    r"instagram(?: caption)?|facebook(?: caption)?|youtube(?: script| outline)?)"
    r"\s*[:\-]\s*",
    re.IGNORECASE,
)

_GUIDELINE_SENTENCE_RE = re.compile(
    r"^\s*(?:[-*•]\s*|\d+[.)]\s*)?"
    r"(?:you should|you must|make sure to|be sure to|"
    r"avoid (?:using|posting|writing)|"
    r"use (?:a|an) [\w\- ]{1,30} tone|"
    r"keep (?:it|this|the post|captions?|copy) (?:under|between|to|short)|"
    r"include (?:a|an|one|three|at least) (?:hook|cta|call to action|hashtag|takeaway)|"
    r"limit (?:it|this|the post|captions?)? ?to|"
    r"do not use|don't use|never use|"
    r"start with a hook|end with a (?:clear )?(?:cta|call to action))\b",
    re.IGNORECASE,
)

_META_CLOSING_RE = re.compile(
    r"^\s*(?:i hope this helps|hope this helps|let me know if|feel free to|"
    r"would you like me to|happy to (?:adjust|revise|rewrite)|"
    r"this (?:draft|post|caption|copy) (?:is|was|uses|follows|includes)|"
    r"if you want,? i can)\b.*$",
    re.IGNORECASE,
)

_INSA_CYBER_RE = re.compile(
    r"\bINSA\b[^.\n]{0,120}\b(?:cybersecurity|cyber security|cyber-security)\b[^.\n]{0,120}",
    re.IGNORECASE,
)

_GENDER_REPLACEMENTS = (
    (re.compile(r"\bhe/she\b", re.IGNORECASE), "they"),
    (re.compile(r"\bs/he\b", re.IGNORECASE), "they"),
    (re.compile(r"\bhe or she\b", re.IGNORECASE), "they"),
    (re.compile(r"\bhim/her\b", re.IGNORECASE), "them"),
    (re.compile(r"\bhim or her\b", re.IGNORECASE), "them"),
    (re.compile(r"\bhis/her\b", re.IGNORECASE), "their"),
    (re.compile(r"\bhis or her\b", re.IGNORECASE), "their"),
    (re.compile(r"\bhimself/herself\b", re.IGNORECASE), "themselves"),
    (re.compile(r"\bherself/himself\b", re.IGNORECASE), "themselves"),
    (re.compile(r"\bhimself or herself\b", re.IGNORECASE), "themselves"),
)


def neutralize_gender_phrasing(text: str) -> str:
    """Normalize explicit gendered slash/compound phrasing to neutral wording."""
    s = str(text or "")
    for pattern, replacement in _GENDER_REPLACEMENTS:
        s = pattern.sub(replacement, s)
    return s


def normalize_insa_positioning(text: str) -> str:
    """Keep INSA framed as Software Development & Emerging Technologies graduation."""
    s = str(text or "")
    if "INSA" not in s and "insa" not in s.lower():
        return s
    return _INSA_CYBER_RE.sub(INSA_POSITIONING, s)


def _looks_substantive(value: str) -> bool:
    stripped = re.sub(r"[\s\-–—:;,.!?]+", "", value or "")
    return len(stripped) >= 3


def _strip_leading_meta(lines: list[str]) -> list[str]:
    lines = list(lines)
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            lines.pop(idx)
            continue
        preamble = _PREAMBLE_PREFIX_RE.match(line)
        if preamble:
            tail = line[preamble.end():].lstrip(" \t:–—-").strip()
            if tail and _looks_substantive(tail) and not _GUIDELINE_SENTENCE_RE.match(tail):
                lines[idx] = tail
                idx += 1
            else:
                lines.pop(idx)
            continue
        if _META_HEADING_RE.match(line):
            lines.pop(idx)
            continue
        label = _COPY_LABEL_RE.match(line)
        if label:
            tail = line[label.end():].strip()
            if tail:
                lines[idx] = tail
                idx += 1
            else:
                lines.pop(idx)
            continue
        break
    return lines


def meta_preamble_reason(text: str) -> str | None:
    """Return a deterministic reason when text contains meta/guideline framing."""
    s = str(text or "")
    if not s.strip():
        return None
    if _PREAMBLE_PREFIX_RE.search(s):
        return "meta_preamble"
    if _META_STRONG_RE.search(s):
        return "meta_guideline"
    for line in s.splitlines():
        if _META_HEADING_RE.match(line):
            return "rubric_or_guideline_heading"
        if _GUIDELINE_SENTENCE_RE.match(line):
            return "guideline_language"
    return None


def contains_meta_preamble(text: str) -> bool:
    return meta_preamble_reason(text) is not None


def is_meta_preamble(text: str) -> bool:
    return contains_meta_preamble(text)


def strip_meta_preamble(text: str) -> str:
    """Strip meta preambles/rubrics/framework framing into ready-to-publish copy."""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not s.strip():
        return ""
    s = normalize_insa_positioning(neutralize_gender_phrasing(s))
    lines = _strip_leading_meta(s.split("\n"))

    out: list[str] = []
    in_meta_block = False
    for line in lines:
        if _META_HEADING_RE.match(line):
            in_meta_block = True
            continue
        if in_meta_block:
            stripped = line.strip()
            if (
                not stripped
                or stripped.startswith(("-", "*", "•"))
                or re.match(r"^\d+[.)]\s+", stripped)
                or _GUIDELINE_SENTENCE_RE.match(line)
            ):
                continue
            in_meta_block = False
        if _META_CLOSING_RE.match(line):
            # Closing assistant/meta chatter is never part of publishable copy.
            continue
        if _GUIDELINE_SENTENCE_RE.match(line):
            continue
        out.append(line)

    # Also remove trailing copy labels that survived on a later line.
    while out and not out[-1].strip():
        out.pop()
    result = "\n".join(out)
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


# Friendly aliases for callers/tests.
strip_meta_framing = strip_meta_preamble
strip_meta = strip_meta_preamble
clean_copy_only = strip_meta_preamble
sanitize_copy_only = strip_meta_preamble
to_copy_only = strip_meta_preamble
copy_only_text = strip_meta_preamble


def enforce_copy_only(text: str) -> str:
    """Strip allowed framing, then reject if guideline/meta text still remains."""
    cleaned = strip_meta_preamble(text)
    if not cleaned:
        raise ValueError("meta_preamble_rejected:empty_copy")
    reason = meta_preamble_reason(cleaned)
    if reason:
        raise ValueError(f"meta_preamble_rejected:{reason}")
    return cleaned


def validate_copy_only(text: str) -> str:
    """Strictly reject meta-preamble/rubric/guideline text; return clean copy."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("empty_copy")
    reason = meta_preamble_reason(raw)
    if reason:
        raise ValueError(f"meta_preamble_rejected:{reason}")
    cleaned = strip_meta_preamble(raw)
    if not cleaned:
        raise ValueError("meta_preamble_rejected:empty_copy")
    return cleaned


def reject_meta_preamble(text: str) -> str:
    return validate_copy_only(text)


def copy_only_rejection_reason(text: str) -> str | None:
    raw = str(text or "").strip()
    if not raw:
        return "empty_copy"
    reason = meta_preamble_reason(raw)
    if reason:
        return reason
    if not strip_meta_preamble(raw):
        return "empty_copy"
    return None


__all__ = [name for name in globals() if not name.startswith("_")]
