#!/usr/bin/env python3
"""Public, trend-aware social draft studio (Batch 3, draft-only).

Privacy wall: public drafts are grounded STRICTLY in external public tech
feeds/docs configured in data/social-channels.json:
  - sources.niche_feeds  (HN/tech news RSS/Atom)
  - sources.release_feeds (project release Atom feeds)
  - optional sources.doc_feeds (external public tech docs/changelogs)

This script NEVER reads private email digests, job-tracker data, activity logs,
reports, calendars, schedule/focus state, or any other personal/private state. Writes grounded drafts to data/content-queue.csv with Status=Drafted.
NEVER publishes. HQ preview is sent separately via send_telegram.py --mode content.

Env:
  SOCIAL_CHANNELS_FILE (default: data/social-channels.json)
  CONTENT_QUEUE        (default: data/content-queue.csv)
  MAX_POSTS_PER_RUN    (default: 1; from config defaults if absent)
"""
from __future__ import annotations

import csv
import json
import os
import re
import string
import warnings
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import content_safety as safety
from content_safety import format_for_channel

try:
    from . import platform_routing as routing
except ImportError:
    import platform_routing as routing

try:
    import publish_ledger as pl
except ImportError:  # imported as part of the scripts package
    try:
        from . import publish_ledger as pl
    except Exception:  # pragma: no cover
        pl = None

ROOT = Path(__file__).resolve().parents[1]
SOCIAL_CHANNELS_FILE = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
SAMPLE_DIR = ROOT / "prompts" / "samples"

HEADERS = [
    "Date", "Skill Track", "Topic or Certificate", "Reference URL",
    "LinkedIn Draft", "X Draft", "Threads Draft",
    "IG_TikTok Caption", "TikTok Caption", "Instagram Caption",
    "Facebook Caption",
    "Telegram Text",
    "YouTube Shorts Hook", "YouTube Shorts Outline",
    "YouTube Long-Form Hook", "YouTube Long-Form Outline",
    "Buffer Status", "Status",
]

CONTENT_HEADERS = HEADERS


# ──────────────────────────────────────────────────────────────────────
# Sample file mapping: each platform has its own template with $-placeholders
# ──────────────────────────────────────────────────────────────────────
SAMPLE_FILES = {
    "linkedin": SAMPLE_DIR / "linkedin.md",
    "x": SAMPLE_DIR / "x.md",
    "threads": SAMPLE_DIR / "threads.md",
    "telegram_ai_post": SAMPLE_DIR / "telegram.md",
    "tiktok": SAMPLE_DIR / "tiktok.md",
    "youtube_shorts": SAMPLE_DIR / "youtube_shorts.md",
    "youtube_long": SAMPLE_DIR / "youtube_long.md",
    "instagram": SAMPLE_DIR / "instagram.md",
    "facebook": SAMPLE_DIR / "facebook.md",
}


def _load_sample_template(platform: str) -> str:
    """Load the template string for a given platform from its sample file.

    Returns only the content after the "## Template" marker, excluding
    the "## Anti-boilerplate Rules" section so those rules don't bleed
    into generated output.
    """
    sample_path = SAMPLE_FILES.get(platform)
    if not sample_path or not sample_path.exists():
        return ""
    text = sample_path.read_text(encoding="utf-8")
    # Extract only the Template section, skipping Anti-boilerplate Rules
    if "## Template" in text:
        _, _, template_section = text.partition("## Template")
        # Further strip the Anti-boilerplate Rules section if it follows
        if "## Anti-boilerplate Rules" in template_section:
            template_section = template_section[:template_section.index("## Anti-boilerplate Rules")]
        return template_section.strip()
    # Fallback: return the whole file if no Template marker (backward compat)
    return text.strip()


def _fill_template(template: str, **kwargs) -> str:
    """Fill a template string using string.Template $-placeholders."""
    if not template:
        return ""
    t = string.Template(template)
    return t.substitute(**kwargs)


def clean(s: str, limit: int = 300) -> str:
    s = safety.strip_boilerplate(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def domain_angle(track: str, topic: str) -> dict[str, str]:
    """Deterministic, domain-authentic engineering angle for a track + topic."""
    import hashlib
    key = (track or "general").strip().lower()
    TRACK_DOMAINS = {
        "ai-ml-data": {
            "domain": "AI/ML evaluation",
            "constraint": "eval coverage and regression checks",
            "takeaway": "Write a small eval set first and check the failure mode before changing the prompt or model.",
            "telegram_takeaway": "Pin a small eval set and check regression before swapping models.",
            "x_insight": "Pin a small eval set before swapping models",
            "threads_insight": "the constraint is eval coverage - test one regression slice first",
            "short_takeaway": "One eval slice, one measurable check.",
            "emoji": "\U0001f4e1",
            "hashtags": "#AIEngineering #SystemsEngineering #Automation",
        },
        "fullstack-web": {
            "domain": "full-stack web delivery",
            "constraint": "build/render paths and dependency churn",
            "takeaway": "Ship the smallest routed change behind one build-and-smoke check rather than bundling refactors.",
            "telegram_takeaway": "Verify the build and one user path before widening the change.",
            "x_insight": "Smoke the build and one user path before shipping more",
            "threads_insight": "the constraint is the render path - verify one routed flow end to end",
            "short_takeaway": "Build check, then one real user path.",
            "emoji": "\U0001f4e1\ufe0f",
            "hashtags": "#SystemsEngineering #Automation #AIEngineering",
        },
        "python-automation": {
            "domain": "Python automation",
            "constraint": "idempotency keys and partial-failure retries",
            "takeaway": "Key every step by stable state, then test a replay after a partial failure before adding more triggers.",
            "telegram_takeaway": "Use a stable state key and test replay after a partial failure.",
            "x_insight": "Stable state keys beat clever retries in automation",
            "threads_insight": "the constraint is replay safety - verify dedupe before adding triggers",
            "short_takeaway": "Idempotency first, then scale the trigger.",
            "emoji": "\U0001f4e1",
            "hashtags": "#Automation #SystemsEngineering #AIEngineering",
        },
        "qa-testing": {
            "domain": "QA and reliability engineering",
            "constraint": "reproducible failure cases and clean expected-vs-actual",
            "takeaway": "Reduce the report to a minimal repro with expected vs actual so a fix can be verified without guesswork.",
            "telegram_takeaway": "Shrink the repro to one deterministic case with expected vs actual.",
            "x_insight": "A minimal reproducible case is worth ten vague bug reports",
            "threads_insight": "the constraint is reproducibility - capture expected vs actual first",
            "short_takeaway": "Reproduce cleanly, then fix.",
            "emoji": "\U0001f512",
            "hashtags": "#SystemsEngineering #Automation #AIEngineering",
        },
        "experience-sharing": {
            "domain": "independent skill & workflow narratives",
            "constraint": "keep stories grounded in public tech processes, not personal life",
            "takeaway": "Frame each story as a reproducible skill or workflow pattern others can emulate.",
            "telegram_takeaway": "Pin one skill pattern and its reproducible check.",
            "x_insight": "One skill pattern, one reproducible check",
            "threads_insight": "the constraint is keeping it public‑tech‑focused and concise",
            "short_takeaway": "One skill pattern, one reproducible check.",
            "emoji": "\U0001f4e1",
            "hashtags": "#SystemsEngineering #Automation #BuildInPublic",
        },
    }
    base = dict(TRACK_DOMAINS.get(key) or TRACK_DOMAINS["fullstack-web"])
    # Small deterministic rotation so repeated topics in one track vary honestly.
    digest = hashlib.sha256(f"{key}|{topic}".encode("utf-8")).digest()
    if digest[0] % 3 == 0:
        base["telegram_takeaway"] = base["telegram_takeaway"].rstrip(".") + " with a recorded check."
    return base


def is_external_http_url(url: str) -> bool:
    """Only public http(s) tech sources are allowed (never local/personal paths)."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def read_feed_signals(feeds: list[str], timeout: int = 12) -> list[dict[str, str]]:
    """Read public external tech RSS/Atom feeds/docs only."""
    signals: list[dict[str, str]] = []
    for url in feeds[:10]:
        if not is_external_http_url(url):
            warnings.warn(f"Skipping non-external feed source: {url!r}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (life-agent)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            root = ET.fromstring(raw)
            try:
                from . import platform_routing as routing
            except ImportError:
                import platform_routing as routing
            items = root.findall(".//item")
            if items:
                entries = items
            else:
                ATOM_NS = "{http://www.w3.org/2005/Atom}"
                entries = root.findall(f".//{ATOM_NS}entry") or root.findall(".//entry")
            for item in entries[:5]:
                title = item.findtext("title") or item.findtext(f"{ATOM_NS}title") or ""
                link = ""
                for ns in (ATOM_NS, ""):
                    for node in root.findall(f".//{ns}link") if ns else root.findall("link"):
                        href = (node.get("href") or "").strip()
                        if href:
                            link = href
                            break
                    if link:
                        break
                if title and link and is_external_http_url(link):
                    signals.append({"kind": "feed", "text": title, "url": link})
        except Exception as e:
            warnings.warn(f"Feed unavailable {url}: {e}")
    return signals


def load_config() -> dict:
    path = SOCIAL_CHANNELS_FILE
    if not path.exists():
        example = path.with_name("social-channels.example.json")
        if not example.exists():
            return {}
        path = example
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception as e:
        warnings.warn(f"Could not read {path}: {e}")
        return {}


def now_date() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def log(msg: str) -> None:
    print(f"[social-studio] {msg}", flush=True)


def _warn(msg: str) -> None:
    warnings.warn(msg)


SIGNAL_KIND_ENGINEERING = routing.SIGNAL_KIND_ENGINEERING
SIGNAL_KIND_INCOME_GIGS = routing.SIGNAL_KIND_INCOME_GIGS
SIGNAL_KIND_MONETIZATION = routing.SIGNAL_KIND_MONETIZATION
SIGNAL_KIND_EXPERIENCE_SHARING = routing.SIGNAL_KIND_EXPERIENCE_SHARING


# ---------------------------------------------------------------------------
# Visual specs per platform (1-line annotations for HQ preview display only).
# These are NOT embedded in the copy-paste caption body; they are display annotations
# for the Social HQ preview cards.
# ---------------------------------------------------------------------------
_VISUAL_SPECS = {
    "tiktok": "Visual: cropped tight proof screenshot, no stock art",
    "youtube_shorts": "Visual: title frame + 0-2s hook clip, speaker on left",
    "youtube_long": "Visual: multi-frame carousel with context/build/next-step slides",
    "instagram": "Visual: carousel slide 1-3 with key tool/workflow shots",
    "facebook": "Visual: grounded physical business/operator photo with overlay",
}

# Crisp emoji sets per platform style (1-2 emojis max, never spammy).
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


def _crisp_emoji(text: str, style: str = "hook", max_count: int = 2) -> str:
    """Add 1-2 crisp emojis to hook/bullet/CTA/poll text deterministically.

    Uses a SHA-256 hash of the text to pick emojis from _CRISPI_EMOJIS,
    so the result is consistent per content piece but varies across topics.
    Never adds more than ``max_count`` emojis; returns text unchanged if
    no suitable placement is found.
    """
    if not text or not text.strip():
        return text
    import hashlib
    hash_hex = hashlib.sha256(text.encode("utf-8")).hexdigest()
    # Weight depends on style; "hook" gets emojis most often, "poll" least.
    weights = {"hook": 0.9, "bullet": 0.7, "cta": 0.8, "poll": 0.6, "title": 0.5}
    weight = weights.get(style, 0.5)
    emoji_indices = []
    for i in range(len(_CRISPI_EMOJIS)):
        byte = int(hash_hex[i % len(hash_hex)], 16)
        if byte < int(256 * weight) and len(emoji_indices) < max_count:
            emoji_indices.append(i)
    if not emoji_indices:
        return text
    emojis = "".join(_CRISPI_EMOJIS[i] for i in emoji_indices)
    stripped = text.strip()
    # Prepend if starts with a letter (readable first), otherwise append.
    if stripped and stripped[0].isalpha():
        return f"{emojis} {text}"
    else:
        return f"{text} {emojis}"


_MONETIZATION_HASHTAGS = {
    "threads": "#freelance #remote #buildinpublic",
    "x": "#gig #freelance #earn",
    "telegram_ai_post": "#gig #freelance #buildinpublic",
    "facebook": "#smallbusiness #entrepreneur #buildinpublic",
}

_TECH_CONSULTING_FRAMING = (
    "Technical consulting opportunity: help clients optimize systems, "
    "reduce technical debt, or modernize legacy stacks. Focus on measurable "
    "outcomes and productized services rather than generic promises."
)

_FREELANCE_REMOTE_FRAMING = (
    "Freelance/remote work idea: share a practical lesson from your own "
    "setup—tools, workflow, or a niche that pays. Keep it grounded, no hype."
)

_PHYSICAL_BUSINESS_FRAMING = (
    "Grounded physical business/operator idea: a practical service or "
    "productization example from the trades or local commerce. Neutral, "
    "no get-rich-quick framing."
)


def _monetization_copy(topic: str, platform: str) -> str:
    """Return platform-native monetization / income-gigs copy.

    Uses neutral gender phrasing (no he/she/his/her) and 1 crisp emoji
    for hook visibility where appropriate. No meta-preambles or guidelines.
    """
    topic = safety.neutralize_gender_phrasing(topic)
    hashtags = _MONETIZATION_HASHTAGS.get(platform, "")
    emoji = _crisp_emoji(topic, style="hook", max_count=1)
    base = f"{emoji} {topic}".strip() if emoji else topic

    if platform == "threads":
        return f"{base}: {_FREELANCE_REMOTE_FRAMING}\n{hashtags}".strip()
    if platform == "x":
        return f"{base}: {_FREELANCE_REMOTE_FRAMING} {hashtags}".strip()
    if platform == "telegram_ai_post":
        engagement = f"💭 What gig experience has shaped your view?"
        return f"{base}: {_FREELANCE_REMOTE_FRAMING}\nProof / source: {hashtags}".strip() + "\n" + engagement
    if platform == "facebook":
        return f"{base}: {_PHYSICAL_BUSINESS_FRAMING}\n{hashtags}".strip()
    return topic


def _classify_signal_kind(signal: dict[str, str]) -> str:
    """Determine the signal kind from a signal dict."""
    if not isinstance(signal, dict):
        return "engineering"
    kind = signal.get("kind", "engineering")
    if kind in (SIGNAL_KIND_INCOME_GIGS, SIGNAL_KIND_MONETIZATION):
        return kind
    if kind == SIGNAL_KIND_EXPERIENCE_SHARING:
        return kind
    return "engineering"


def _strip_links(text: str) -> str:
    """Strip/http-remove URLs from text."""
    return re.sub(r"https?://\S+", "", text)


def _remove_update_track_prefix(text: str) -> str:
    """Remove 'Update (track):' prefixes from text."""
    return re.sub(r"^Update\s*\(\s*[^)]*\s*\):\s*", "", text, flags=re.IGNORECASE).strip()


def _strip_links_from_body(text: str, platform: str) -> str:
    """Strip links from X, Threads, Instagram, and Facebook post bodies."""
    platforms_with_link_stripping = {"x", "threads", "instagram", "facebook"}
    if platform in platforms_with_link_stripping:
        text = _strip_links(text)
    return text


def _remove_update_track_from_body(text: str, platform: str) -> str:
    """Remove 'Update (track):' prefixes from X, Threads, Instagram, Facebook bodies."""
    platforms_with_prefix_removal = {"x", "threads", "instagram", "facebook"}
    if platform in platforms_with_prefix_removal:
        text = _remove_update_track_prefix(text)
    return text


def extract_core_brief(signal: dict[str, str], track: str, tone: str) -> str:
    """Step A: Extract a clean, audience-focused Core Brief from the signal.

    The core brief is a neutral, concise description of the topic,
    stripped of all platform-specific formatting, meta-preambles,
    and reference links. It serves as the shared foundation for
    all platform-specific outputs.
    """
    topic = clean(signal.get("text") or "small shipped step", 180)
    # Neutral tone, audience-focused: strip meta-preambles, code, boilerplate
    brief = safety.sanitize_post_text(topic, reject_code=True)
    # Remove any remaining meta-preamble framing
    brief = safety.strip_meta_preamble(brief)
    # Neutral gender phrasing
    brief = safety.neutralize_gender_phrasing(brief)
    # Remove Update (track): prefixes
    brief = _remove_update_track_prefix(brief)
    # Strip to sensible length for a core brief
    brief = brief[:200].strip()
    return brief


def _generate_from_template(platform: str, core_brief: str, signal: dict[str, str],
                             track: str, tone: str, ref: str) -> str:
    """Step B: Generate platform output using that platform's sample template.

    Reads the platform's sample file, fills $-placeholders with platform-
    specific data, and returns the formatted output.
    """
    template = _load_sample_template(platform)
    if not template:
        # Fallback: return core brief cleaned
        return core_brief

    topic = (signal.get("text") or "small shipped step")
    link = ref or (signal.get("url") or "")
    topic_lower = topic.lower()

    # Platform-specific data for template filling
    emoji = _crisp_emoji(topic, style="hook", max_count=2)

    # x_insight and threads_insight come from domain_angle
    angle = domain_angle(track, topic)

    # Build keyword args for template substitution
    kwargs = {
        "core_brief": core_brief,
        "topic": topic,
        "topic_lower": topic_lower,
        "ref_link": link,
        "crisp_emoji": emoji,
        "x_insight": angle.get("x_insight", ""),
        "threads_insight": angle.get("threads_insight", ""),
        "short_takeaway": angle.get("short_takeaway", ""),
        "hashtags": angle.get("hashtags", ""),
        "emoji": emoji,
    }

    # Fill the template
    output = _fill_template(template, **kwargs)

    # Platform-specific post-processing
    # Strip links from X, Threads, Instagram, Facebook bodies
    output = _strip_links_from_body(output, platform)
    # Remove "Update (track):" prefixes
    output = _remove_update_track_from_body(output, platform)

    # Ensure no raw markdown artifacts remain
    for artifact in ("**", "__", "##", "`"):
        if artifact in output:
            output = output.replace(artifact, " ")

    # Collapse whitespace
        output = re.sub(r"\s+", " ", output).strip()

    return output


def draft_from_signal(signal: dict[str, str], track: str, tone: str, ref: str) -> dict[str, str]:
    kind = _classify_signal_kind(signal)
    topic = clean(signal.get("text") or "small shipped step", 180)
    link = ref or (signal.get("url") or "")

    def _safe(target: str, value: str) -> str:
        profile = routing.platform_format_channel(target, "buffer_draft")
        cleaned = safety.strip_boilerplate(safety.sanitize_post_text(value, reject_code=True))
        return format_for_channel(cleaned, profile)

    if kind in (SIGNAL_KIND_INCOME_GIGS, SIGNAL_KIND_MONETIZATION):
        # Step A: Extract clean core brief (audience-focused, neutral, no fluff)
        core_brief = extract_core_brief(signal, track, tone)

        # Step B: Generate each platform's output independently using its own sample file
        # LinkedIn: technical consulting/productization framing
        li = _generate_from_template("linkedin", core_brief, signal, track, tone, link)
        # LinkedIn specific: ensure technical consulting framing is present
        if "technical consulting" not in li.lower() and "productization" not in li.lower():
            li = (
                f"Technical consulting & system productization opportunity\n\n"
                f"Frame gig/remote-work signals as engineering consulting or "
                f"system productization—focus on measurable outcomes, not hype.\n\n"
                f"Hashtags: #engineering #consulting #productized"
            )

        # Threads: conversational multi-line with crisp hooks
        threads = _generate_from_template("threads", core_brief, signal, track, tone, link)

        # X: punchy single-idea hook, zero raw markdown, links stripped
        x = _generate_from_template("x", core_brief, signal, track, tone, link)

        # Telegram (@as_hakimo): concise builder-first takeaway with emoji + engagement question
        tg = _generate_from_template("telegram_ai_post", core_brief, signal, track, tone, link)

        # TikTok: hook + spoken script format (ready-to-paste, no guidelines)
        tiktok = _generate_from_template("tiktok", core_brief, signal, track, tone, link)

        # YouTube Shorts hook/outline
        shorts_hook = _generate_from_template("youtube_shorts", core_brief, signal, track, tone, link)
        shorts_outline = _generate_from_template("youtube_shorts", core_brief, signal, track, tone, link)

        # YouTube Long-Form hook/outline
        long_hook = _generate_from_template("youtube_long", core_brief, signal, track, tone, link)
        long_outline = _generate_from_template("youtube_long", core_brief, signal, track, tone, link)

        # Instagram: carousel + caption format, links stripped
        ig = _generate_from_template("instagram", core_brief, signal, track, tone, link)
        # Facebook: grounded physical business format, links stripped
        facebook = _generate_from_template("facebook", core_brief, signal, track, tone, link)

        return {
            key: _safe(key, value)
            for key, value in {
                "LinkedIn Draft": li,
                "X Draft": x,
                "Threads Draft": threads,
                "IG_TikTok Caption": ig,
                "TikTok Caption": tiktok,
                "Instagram Caption": ig,
                "Facebook Caption": facebook,
                "Telegram Text": tg,
                "YouTube Shorts Hook": shorts_hook,
                "YouTube Shorts Outline": shorts_outline,
                "YouTube Long-Form Hook": long_hook,
                "YouTube Long-Form Outline": long_outline,
            }.items()
        }

    if kind == SIGNAL_KIND_EXPERIENCE_SHARING:
        # Step A: Extract clean core brief
        core_brief = extract_core_brief(signal, track, tone)

        # Step B: Generate each platform's output using its own sample file
        # Only experience_sharing target platforms get drafts
        tiktok_text = _generate_from_template("tiktok", core_brief, signal, track, tone, link)
        youtube_shorts_hook = _generate_from_template("youtube_shorts", core_brief, signal, track, tone, link)
        youtube_long_hook = _generate_from_template("youtube_long", core_brief, signal, track, tone, link)
        threads_text = _generate_from_template("threads", core_brief, signal, track, tone, link)
        telegram_ai_post_text = _generate_from_template("telegram_ai_post", core_brief, signal, track, tone, link)

        # Deterministic critic pass for telegram
        try:
            safety.critic_post_text(telegram_ai_post_text, "telegram_ai_post")
        except ValueError as e:
            _warn(f"Critic rejected telegram_ai_post draft: {e}")
        telegram_ai_post_text = f"Visual: {_VISUAL_SPECS.get('telegram_ai_post', 'Visual: proof screenshot')}\n{telegram_ai_post_text}"

        # Instagram (experience sharing)
        ig = _generate_from_template("instagram", core_brief, signal, track, tone, link)

        # Facebook (experience sharing)
        facebook = _generate_from_template("facebook", core_brief, signal, track, tone, link)

        return {
            "tiktok Draft": _safe("tiktok", tiktok_text),
            "youtube_shorts Draft": _safe("youtube_shorts", youtube_shorts_hook),
            "youtube_long Draft": _safe("youtube_long", youtube_long_hook),
            "threads Draft": _safe("threads", threads_text),
            "telegram_ai_post Draft": _safe("telegram_ai_post", telegram_ai_post_text),
        }

    # Generic (engineering) signal path
    angle = domain_angle(track, topic)
    link_line = f"\nReference: {link}" if link else ""
    inline_link = f" {link}" if link else ""
    linkedin_pillars = routing.platform_emphasis("linkedin")
    video_pillars = routing.platform_emphasis("tiktok")
    visual_pillars = routing.platform_emphasis("instagram")

    # Telegram (@as_hakimo): concise, builder-first technical takeaway + proof/link,
    # 1 crisp emoji + optional engagement question/poll for scannability.
    tg_base = (
        f"{angle['emoji']} {topic}\n"
        f"Builder takeaway: {angle['telegram_takeaway']}\n"
        f"Proof / source: {link or 'tracked build note'}"
    )
    # Engagement question/poll prompt for @as_hakimo scannability.
    engagement = f"💭 What's your take on {topic.lower()}?"
    tg = _crisp_emoji(tg_base, style="hook", max_count=1) + "\n" + engagement
    # Deterministic critic pass before queue insertion
    try:
        safety.critic_post_text(tg, "telegram_ai_post")
    except ValueError as e:
        warnings.warn(f"Critic rejected telegram_ai_post draft: {e}")
    tg = f"Visual: {_VISUAL_SPECS.get('telegram_ai_post', 'Visual: proof screenshot')}\n{tg}"

    # LinkedIn: hook -> engineering context/constraint -> concrete takeaway + hashtags.
    li = (
        f"{topic}: what changes when you look at the engineering constraint instead of the headline.\n\n"
        f"In {angle['domain']} work, the hard part is rarely the feature itself - it is keeping "
        f"{angle['constraint']} predictable as the system grows. I treat {topic} as a signal to "
        f"check one narrow slice of that problem before widening scope, with a lens on "
        f"{linkedin_pillars}.\n\n"
        f"Concrete takeaway: {angle['takeaway']} That gives a reviewable artifact instead of a "
        f"claim, and makes the next failure easier to reproduce. What would you verify first in "
        f"your own stack?{link_line}\n"
        f"{angle['hashtags']}"
    )

    # X: punchy single-idea hook with 1 crisp emoji, zero raw markdown.
    x_line = f"{angle['emoji']} {topic}: {angle['x_insight']}"
    x = (_crisp_emoji(x_line, style="hook", max_count=1) + " ").strip() + inline_link if inline_link else _crisp_emoji(x_line, style="hook", max_count=1)

    # Threads: conversational multi-line with crisp emoji hook.
    threads_line = f"{angle['emoji']} {topic} - {angle['threads_insight']}"
    threads = (_crisp_emoji(threads_line, style="hook", max_count=1) + " ").strip() + inline_link if inline_link else _crisp_emoji(threads_line, style="hook", max_count=1)

    # Instagram/TikTok caption: carousel snapshot + accessible breakdown with emoji.
    ig = (
        f"{angle['emoji']} {topic}\n"
        f"{angle['short_takeaway']} Carousel snapshot + accessible breakdown "
        f"({visual_pillars}).{inline_link} #buildinpublic"
    )

    # Facebook: community tech breakdown with visual snapshot.
    facebook = (
        f"{angle['emoji']} {topic}\n"
        f"{angle['short_takeaway']} Community tech breakdown with a visual snapshot."
        f"{inline_link} #buildinpublic"
    )

    # TikTok: hook + quick explainer with emoji.
    tiktok = (
        f"{angle['emoji']} Skill journey: {topic}\n"
        f"{angle['short_takeaway']} How I built this capability - quick explainer "
        f"({video_pillars}).{inline_link} #buildinpublic"
    )
    shorts_hook = f"{topic}: the practical takeaway from building this capability."
    # YouTube Shorts: title + 45-60s script format (ready-to-paste).
    shorts_hook = f"{topic} — 45-second skill snapshot"
    shorts_outline = (
        f"0-15s: Introduce {topic} and the capability angle. "
        f"15-35s: Share 2-3 concrete takeaways from building it. "
        f"35-45s: One immediate next step the viewer can try."
    )
    # YouTube Long-Form: title + description format (ready-to-paste).
    long_hook = f"{topic} — a practical {track} explainer"
    long_outline = (
        f"Title: {topic}\n"
        f"Description: Share a practical walkthrough and example from the skill journey—"
        f"key takeaways and one clear next step for readers."
    )

    return {
        "LinkedIn Draft": _safe("linkedin", li),
        "X Draft": _safe("x", x),
        "Threads Draft": _safe("threads", threads),
        "IG_TikTok Caption": _safe("tiktok", ig),
        "TikTok Caption": _safe("tiktok", tiktok),
        "Instagram Caption": _safe("instagram", ig),
        "Facebook Caption": _safe("facebook", facebook),
        "Telegram Text": _safe("telegram_ai_post", tg),
        "YouTube Shorts Hook": _safe("youtube_shorts", shorts_hook),
        "YouTube Shorts Outline": _safe("youtube_shorts", shorts_outline),
        "YouTube Long-Form Hook": _safe("youtube_long", long_hook),
        "YouTube Long-Form Outline": _safe("youtube_long", long_outline),
    }


now_date = now_date  # noqa: F811 shadowed by local function


def main() -> None:
    """Main entry point: read public tech feeds and write grounded drafts to the content queue.

    Privacy wall: only uses external public tech feeds from SOCIAL_CHANNELS_FILE.
    Never reads private email digests, job-tracker data, activity logs, reports, or calendars.
    Writes grounded drafts to CONTENT_QUEUE with Status=Drafted.
    """
    config = load_config()
    niche_feeds = json.loads(
        json.dumps(config.get("sources", {}).get("niche_feeds", []))
    ) if isinstance(config.get("sources"), dict) else []
    release_feeds = json.loads(
        json.dumps(config.get("sources", {}).get("release_feeds", []))
    ) if isinstance(config.get("sources"), dict) else []
    all_feeds = niche_feeds + release_feeds

    signals = read_feed_signals(all_feeds)
    if not signals:
        log("No feed signals found.")
        return

    # Determine the track from the first signal's kind, default to "ai-ml-data"
    kind = _classify_signal_kind(signals[0])
    track_map = {
        "engineering": "ai-ml-data",
        "income_gigs": "fullstack-web",
        "monetization": "fullstack-web",
        "experience_sharing": "experience-sharing",
    }
    track = track_map.get(kind, "ai-ml-data")
    tone = "neutral"

    # Ensure output directories exist
    SOCIAL_CHANNELS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONTENT_QUEUE.parent.mkdir(parents=True, exist_ok=True)

    # Read existing content queue to preserve extra columns/fieldnames
    existing_rows: list[dict[str, str]] = []
    existing_fieldnames: list[str] = list(HEADERS)
    if CONTENT_QUEUE.exists():
        try:
            with open(CONTENT_QUEUE, "r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                existing_fieldnames = reader.fieldnames or list(HEADERS)
                existing_rows = list(reader)
        except Exception:
            existing_rows = []
            existing_fieldnames = list(HEADERS)

    # Build a set of existing Date+Topic keys to avoid duplicates
    existing_keys: set[str] = set()
    for row in existing_rows:
        date = row.get("Date", "")
        topic = row.get("Topic or Certificate", "")
        key = f"{date}|{topic}"
        existing_keys.add(key)

    # Process each signal and collect draft rows
    new_rows: list[dict[str, str]] = []
    for signal in signals:
        kind = _classify_signal_kind(signal)
        track = track_map.get(kind, "ai-ml-data")
        tone = "neutral"
        ref = signal.get("url", "")
        drafts = draft_from_signal(signal, track, tone, ref)

        # Build row dict with all header fields
        row: dict[str, str] = {}
        for field in existing_fieldnames:
            if field in drafts:
                row[field] = drafts[field]
            else:
                row[field] = ""

        # Status is always "Drafted" for new rows from the draft studio
        row["Status"] = "Drafted"

        # Preserve extra columns from existing rows
        for row_existing in existing_rows:
            for field in row_existing:
                if field not in existing_fieldnames and field not in row:
                    row[field] = row_existing[field]

        # Deduplicate: skip if same Date+Topic already exists
        date = row.get("Date", now_date())
        topic = row.get("Topic or Certificate", signal.get("text", "")[:80])
        key = f"{date}|{topic}"
        if key not in existing_keys:
            new_rows.append(row)
            existing_keys.add(key)

    # Combine existing + new rows, giving priority to new rows (last write wins)
    all_rows = existing_rows + new_rows

    # Write content queue CSV
    with open(CONTENT_QUEUE, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=existing_fieldnames)
        writer.writeheader()
        for row in all_rows:
            writer.writerow(row)

    log(f"Wrote {len(new_rows)} new draft(s) to content queue ({len(all_rows)} total rows).")


def __getattr__(name: str):
    """Expose the canonical platform routing matrix on this module too."""
    if name == "main":
        raise AttributeError(name)
    return getattr(routing, name)


SIGNAL_KIND_ENGINEERING = routing.SIGNAL_KIND_ENGINEERING
SIGNAL_KIND_INCOME_GIGS = routing.SIGNAL_KIND_INCOME_GIGS
SIGNAL_KIND_MONETIZATION = routing.SIGNAL_KIND_MONETIZATION
SIGNAL_KIND_EXPERIENCE_SHARING = routing.SIGNAL_KIND_EXPERIENCE_SHARING


# ---------------------------------------------------------------------------
# Copy-only output contract
# ---------------------------------------------------------------------------
_PREAMBLE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:sure|certainly|of course|absolutely|okay|ok)[\s,!.:-]+)?"
    r"(?:here(?:'s|' is| are)|below(?: is| are)|this is|the following is|"
    r"i(?:'ve| have) (?:drafted|created|written|prepared))\b"
    r"(?:\s+(?:a|an|the|your|my|some|short|quick|ready|copy[- ]only))?"
    r"[^:\n]{0,200}?"
    r"\b(?:guide|framework|rubric|guidelines?|template|draft|post|caption|script|"
    r"outline|checklist|breakdown|plan|copy)\b[^:\n]*",
    re.IGNORECASE,
)


_META_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*"
    r"(?:rubric|evaluation criteria|scoring criteria|grading criteria|"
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
    r"instagram(?: caption)?|facebook(?: caption)?|youtube(?: script| outline)?)"  # noqa: E501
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