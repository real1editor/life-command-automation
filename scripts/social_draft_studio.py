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

ROOT = Path(__file__).resolve().parents[1]
SOCIAL_CHANNELS_FILE = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")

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
            warn(f"Skipping non-external feed source: {url!r}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (life-agent)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            root = ET.fromstring(raw)
            # _feed_entries is defined later; expose it via __getattr__ fallback
            from . import platform_routing as routing
            items = root.findall(".//item")
            if items:
                entries = items
            else:
                ATOM_NS = "{http://www.w3.org/2005/Atom}"
                entries = root.findall(f".//{ATOM_NS}entry") or root.findall(".//entry")
            for item in entries[:5]:
                title = item.findtext("title") or item.findtext(f"{ATOM_NS}title") or ""
                link = ""
                # Try to find the first link element with an href attribute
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
            warn(f"Feed unavailable {url}: {e}")
    return signals


def load_config() -> dict:
    path = SOCIAL_CHANNELS_FILE
    if not path.exists():
        # CI has no local social-channels.json (gitignored); fall back to the
        # committed example so channel/feed settings stay config-driven.
        example = path.with_name("social-channels.example.json")
        if not example.exists():
            return {}
        path = example
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception as e:
        warn(f"Could not read {path}: {e}")
        return {}


def main() -> int:
    cfg = load_config()
    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    if not defaults.get("draft_only", True) or not defaults.get("never_auto_publish", True):
        warn("Config requests publishing; Batch 2 is draft-only. Forcing draft-only.")
    niche = cfg.get("niche") if isinstance(cfg.get("niche"), dict) else {}
    keywords = [str(k) for k in (niche.get("keywords") or [])]
    tone = str(niche.get("tone") or "practical, honest, builder-focused")
    sources = cfg.get("sources") if isinstance(cfg.get("sources"), dict) else {}
    # Only external public tech feeds/doc feeds are ingested; internal activity
    # logs, focus reports, and other private state keys are never read here.
    feeds = []
    for source_key in ("niche_feeds", "release_feeds", "doc_feeds"):
        feeds += [str(u) for u in (sources.get(source_key) or [])]
    feeds = [u for u in feeds if is_external_http_url(u)]

    signals = read_feed_signals(feeds)
    if not signals:
        log("No grounded external tech signals found; nothing drafted.")
        return 0

    rows = []
    fieldnames: list[str] = []
    if CONTENT_QUEUE.exists():
        with CONTENT_QUEUE.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
            if reader.fieldnames:
                fieldnames = list(reader.fieldnames)
    for h in HEADERS:
        if h not in fieldnames:
            fieldnames.append(h)
    existing_topics = {(r.get("Topic or Certificate") or "").strip().lower() for r in rows}

    max_posts = int(os.getenv("MAX_POSTS_PER_RUN") or defaults.get("max_posts_per_run") or 1)
    tracks = [t for t in ["ai-ml-data", "fullstack-web", "python-automation", "qa-testing", "video-editing"]]
    candidates = list(signals)
    added = 0
    for track in tracks:
        if added >= max_posts or not candidates:
            break
        # Pick an unused signal; skip any whose topic already exists, removing
        # skipped signals from candidates so later tracks get a distinct topic.
        chosen = None
        while candidates:
            signal = pick_topic(candidates, keywords)
            topic = clean(signal.get("text") or "small shipped step", 140)
            candidates = [s for s in candidates if s is not signal]
            if topic.lower() in existing_topics:
                continue
            # Hard gates: never ingest private/internal/test/fallback content.
            if safety.is_social_blocked(topic) or safety.is_social_blocked(signal.get("url") or ""):
                warn(f"Rejected blocked feed signal for {track}: {topic[:80]}")
                continue
            # Hard gate: never insert minified JS/code blobs into the queue.
            if safety.is_code_blob(signal.get("text") or ""):
                warn(f"Rejected minified/code-like feed signal for {track}: {topic[:80]}")
                continue
            try:
                topic = safety.sanitize_post_text(topic, max_len=200)
            except ValueError as e:
                warn(f"Rejected signal for {track}: {e}")
                continue
            chosen = (signal, topic)
            break
        if chosen is None:
            break
        signal, topic = chosen
        ref = signal.get("url") or ""
        if ref and not is_external_http_url(ref):
            ref = ""
        drafts = draft_from_signal(signal, track, tone, ref)
        if any(safety.is_code_blob(v) for v in drafts.values()):
            warn(f"Rejected generated drafts for {track}; code-density gate tripped.")
            continue
        rows.append({
            "Date": now_date(),
            "Skill Track": track,
            "Topic or Certificate": topic,
            "Reference URL": ref,
            **drafts,
            "Buffer Status": "NotQueued",
            "Status": "Drafted",
        })
        existing_topics.add(topic.lower())
        added += 1

    if added:
        CONTENT_QUEUE.parent.mkdir(parents=True, exist_ok=True)
        with CONTENT_QUEUE.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({h: (r.get(h) or "") for h in fieldnames})
    log(f"Drafted {added} grounded social row(s) (draft-only; never published).")
    return 0


def read_feed_signals(feeds: list[str], timeout: int = 12) -> list[dict[str, str]]:
    """Read public external tech RSS/Atom feeds/docs only."""
    signals: list[dict[str, str]] = []
    for url in feeds[:10]:
        if not is_external_http_url(url):
            warn(f"Skipping non-external feed source: {url!r}")
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (life-agent)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            root = ET.fromstring(raw)
            items = root.findall(".//item")
            if items:
                entries = items
            else:
                ATOM_NS = "{http://www.w3.org/2005/Atom}"
                entries = root.findall(f".//{ATOM_NS}entry") or root.findall(".//entry")
            for item in entries[:5]:
                title = item.findtext("title") or item.findtext(f"{ATOM_NS}title") or ""
                link = ""
                # Try to find the first link element with an href attribute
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
            warn(f"Feed unavailable {url}: {e}")
    return signals


def pick_topic(signals: list[dict[str, str]], keywords: list[str]) -> dict[str, str]:
    """Pick a grounded external signal that overlaps niche keywords."""
    kw = [k.lower() for k in keywords]
    for s in signals:
        text = (s.get("text") or "").lower()
        if any(k in text for k in kw):
            return s
    return signals[0] if signals else {"kind": "feed", "text": "small shipped step", "url": ""}


def now_date() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def log(msg: str) -> None:
    print(f"[social-studio] {msg}", flush=True)


def __getattr__(name: str):
    """Expose the canonical platform routing matrix on this module too."""
    return getattr(routing, name)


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


def draft_from_signal(signal: dict[str, str], track: str, tone: str, ref: str) -> dict[str, str]:
    kind = _classify_signal_kind(signal)
    topic = clean(signal.get("text") or "small shipped step", 180)
    link = ref or (signal.get("url") or "")

    def _safe(target: str, value: str) -> str:
        profile = routing.platform_format_channel(target, "buffer_draft")
        cleaned = safety.strip_boilerplate(safety.sanitize_post_text(value, reject_code=True))
        return format_for_channel(cleaned, profile)

    if kind in (SIGNAL_KIND_INCOME_GIGS, SIGNAL_KIND_MONETIZATION):
        # Generate platform-native copy for each target.
        # LinkedIn: technical consulting / productization framing (never hype).
        li_topic = (
            "Technical consulting & system productization opportunity"
            if kind == SIGNAL_KIND_INCOME_GIGS
            else "Grounded physical business / operator idea"
        )
        li = (
            f"{li_topic}: {_TECH_CONSULTING_FRAMING}\n\n"
            f"Frame gig/remote-work signals as engineering consulting or "
            f"system productization—focus on measurable outcomes, not hype.\n\n"
            f"Hashtags: #engineering #consulting #productized"
        )

        # Threads: conversational multi-line with crisp hooks.
        threads = _monetization_copy(topic, "threads")

        # X: punchy single-idea hook, zero raw markdown.
        x = _monetization_copy(topic, "x")

        # Telegram (@as_hakimo): concise builder-first takeaway with emoji +
        # engagement question for scannability, neutral gender phrasing.
        tg = _crisp_emoji(
            f"{topic}: {_FREELANCE_REMOTE_FRAMING}\nProof / source: {link or 'tracked build note'}",
            style="hook",
            max_count=1,
        ) + f"\n💭 What gig experience has shaped your view?"

        # Facebook: grounded physical business/operator ideas with neutral gender.
        facebook = _monetization_copy(topic, "facebook")

        # YouTube Shorts hook/outline still use the generic domain angle.
        angle = domain_angle(track, topic)
        link_line = f"\nReference: {link}" if link else ""
        inline_link = f" {link}" if link else ""
        video_pillars = routing.platform_emphasis("tiktok")
        shorts_hook = f"{topic}: the practical takeaway from building this capability."
        shorts_outline = (
            f"0-2s hook: {topic} | 2-20s: 3 concrete takeaways from this public tech update "
            f"| 20-30s: one next step and follow CTA."
        )
        long_hook = f"{topic} - a practical {track} explainer from the skill journey."
        long_outline = (
            f"1) Context: {topic}\n"
            f"2) How this capability was built for {track} work\n"
            f"3) Practical walkthrough and example\n"
            f"4) Next step + CTA"
        )

        # TikTok: hook + spoken script format (ready-to-paste, no guidelines).
        tiktok = (
            f"Hook: {topic} — the gig opportunity that changed everything.\n"
            f"Spoken script: share a quick win from your setup, the tool/workflow "
            f"that made it possible, and one concrete next step the viewer can try "
            f"today. Keep it under 60 seconds. 🎯"
        )

        # YouTube Shorts hook/outline still use the generic domain angle.
        # Enhance with title + 45-60s script format.
        shorts_hook_enhanced = f"{topic} — 45-second skill snapshot"
        shorts_outline_enhanced = (
            f"0-15s: Introduce {topic} and the gig/remote-work angle. "
            f"15-35s: Share 2-3 concrete takeaways from your setup. "
            f"35-45s: One immediate next step the viewer can try."
        )
        long_hook_enhanced = f"{topic} — a practical gig explanation"
        long_outline_enhanced = (
            f"Title: {topic}\n"
            f"Description: Share a practical lesson from your gig/remote-work setup—"
            f"tools, workflow, or a niche that pays. Keep it grounded, no hype. "
            f"Highlight one concrete next step for readers exploring similar work."
        )

        # Instagram: slide-by-slide carousel copy + caption format.
        ig = (
            f"{topic}\n"
            f"Carousel slide 1: The gig opportunity at a glance.\n"
            f"Carousel slide 2: Key tools/workflows that made it work.\n"
            f"Carousel slide 3: One concrete takeaway the viewer can apply.\n"
            f"Caption: {topic} — share your setup, tools, or a niche that pays. "
            f"Keep it grounded, no hype. #buildinpublic"
        )

        return {
            key: safety.strip_boilerplate(value)
            for key, value in {
                "LinkedIn Draft": li,
                "X Draft": x,
                "Threads Draft": threads,
                "IG_TikTok Caption": ig,
                "TikTok Caption": tiktok,
                "Instagram Caption": ig,
                "Facebook Caption": facebook,
                "Telegram Text": tg,
                "YouTube Shorts Hook": _safe("youtube_shorts", shorts_hook_enhanced),
                "YouTube Shorts Outline": _safe("youtube_shorts", shorts_outline_enhanced),
                "YouTube Long-Form Hook": _safe("youtube_long", long_hook_enhanced),
                "YouTube Long-Form Outline": _safe("youtube_long", long_outline_enhanced),
            }.items()
        }

    if kind == SIGNAL_KIND_EXPERIENCE_SHARING:
        # Experience-sharing signal: skill/workflow narratives grounded in public tech.
        # Routes primarily to tiktok, youtube_shorts, youtube_long, threads, telegram_ai_post.
        # LinkedIn stays technical/engineering lessons only; x stays minimal/concise.
        angle = domain_angle(track, topic)
        link_line = f"\nReference: {link}" if link else ""
        inline_link = f" {link}" if link else ""

        # TikTok: hook + spoken script format (ready-to-paste, no guidelines).
        tiktok_text = (
            f"Hook: {topic} — the skill workflow that changed everything.\n"
            f"Spoken script: share a quick win from your setup, the tool/workflow "
            f"that made it possible, and one concrete next step the viewer can try "
            f"today. Keep it under 60 seconds. 🎯"
        )

        # YouTube Shorts: title + 45-60s script format (ready-to-paste).
        shorts_hook = f"{topic} — 45-second skill snapshot"
        shorts_outline = (
            f"0-15s: Introduce {topic} and the skill/workflow angle. "
            f"15-35s: Share 2-3 concrete takeaways from your setup. "
            f"35-45s: One immediate next step the viewer can try."
        )
        # YouTube Long-Form: title + description format (ready-to-paste).
        long_hook = f"{topic} — a practical skill journey explainer"
        long_outline = (
            f"Title: {topic}\n"
            f"Description: Share a practical walkthrough and example from the skill journey—"
            f"key takeaways and one clear next step for readers."
        )

        # Threads: conversational multi-line with crisp emoji hook.
        threads_line = f"{angle['emoji']} {topic} - {angle['threads_insight']}"
        threads = (_crisp_emoji(threads_line, style="hook", max_count=1) + " ").strip() + inline_link if inline_link else _crisp_emoji(threads_line, style="hook", max_count=1)

        # Telegram (@as_hakimo): concise builder-first takeaway with emoji + engagement question.
        tg_base = f"{angle['emoji']} {topic}\nBuilder takeaway: {angle['telegram_takeaway']}\nProof / source: {link or 'tracked build note'}"
        engagement = f"💭 What skill pattern has shaped your view?"
        tg = _crisp_emoji(tg_base, style="hook", max_count=1) + "\n" + engagement
        # Deterministic critic pass before queue insertion
        try:
            safety.critic_post_text(tg, "telegram_ai_post")
        except ValueError as e:
            warn(f"Critic rejected telegram_ai_post draft: {e}")
        tg = f"Visual: {_VISUAL_SPECS.get('telegram_ai_post', 'Visual: proof screenshot')}\n{tg}"

        # Instagram: optional community tech breakdown (only if explicitly requested).
        ig = (
            f"{angle['emoji']} {topic}\n"
            f"Carousel slide 1: The skill workflow at a glance.\n"
            f"Carousel slide 2: Key tools/workflows that made it work.\n"
            f"Carousel slide 3: One concrete takeaway the viewer can apply.\n"
            f"Caption: {topic} — share your setup, tools, or a skill pattern. "
            f"Keep it grounded, no hype. #buildinpublic"
        )

        # Facebook: optional community tech breakdown (only if explicitly requested).
        facebook = (
            f"{angle['emoji']} {topic}\n"
            f"{angle['short_takeaway']} Community tech breakdown with a visual snapshot."
            f"{inline_link} #buildinpublic"
        )

        # Build draft dict with platform-key Draft format matching test expectations.
        # Only include experience_sharing target platforms; omit linkedin/x to enforce
        # the "linkedin = technical/engineering lessons only; x = minimal/concise" policy.
        return {
            "tiktok Draft": _safe("tiktok", tiktok_text),
            "youtube_shorts Draft": _safe("youtube_shorts", shorts_hook),
            "youtube_long Draft": _safe("youtube_long", long_hook),
            "threads Draft": _safe("threads", threads),
            "telegram_ai_post Draft": _safe("telegram_ai_post", tg),
        }

    # Generic (engineering) signal path – unchanged behaviour below.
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
        warn(f"Critic rejected telegram_ai_post draft: {e}")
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