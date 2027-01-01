#!/usr/bin/env python3
"""Fetch job alerts + priority emails into local state files.

Stdlib-only. Designed for GitHub Actions (headless) and local runs.
- Reads IMAP inbox (optional) for unread messages in Job-Alerts / Priority-Tasks labels.
- Reads config-driven sources from data/job-sources.json (fallback: feeds.txt).
  Supports RSS/Atom, public JSON feeds, and Telegram public web previews (https://t.me/s/<channel>).
  Optional MTProto/Telethon reader is GATED behind ENABLE_TG_CHANNEL_SCRAPER=false (default off),
  never runs in the bot webhook, and is skipped unless explicitly enabled locally with deps/session.
- Hard-drops non-job items (security alerts/codes/receipts/newsletters/promos) before scoring/writing.
- Dedupes jobs by canonical URL and normalized title/source before writing data/job-tracker.csv.
- Scores real postings against: Next.js/React/TS/Supabase, AI/RAG/annotation, QA/mobile testing,
  Python automation, video/editing. For score >= 7 drafts a grounded proposal (real repo/profile facts only)
  and sends a Telegram HQ preview with inline Approve/Skip buttons. Never auto-submits applications.
- Writes priority task summaries to data/daily_emails.json.

Env (all optional; missing values cause a graceful warning + skip):
  IMAP_HOST, IMAP_USER, IMAP_PASS, IMAP_MAILBOX (default: INBOX)
  JOB_LABELS (comma list, default: "Job-Alerts")
  PRIORITY_LABELS (comma list, default: "Priority-Tasks")
  FEEDS_FILE (default: feeds.txt)                       # legacy fallback when no job-sources.json
  JOB_SOURCES_FILE (default: data/job-sources.json)     # local config; example is committed
  JOB_TRACKER (default: data/job-tracker.csv)
  DAILY_EMAILS_JSON (default: data/daily_emails.json)
  MAX_ITEMS (default: 40)
  ENABLE_TG_CHANNEL_SCRAPER (default: false)            # MTProto/Telethon gate; ToS/account risk
  TELEGRAM_HQ_CHAT_ID (optional; falls back to TELEGRAM_CHAT_ID)
"""
from __future__ import annotations

import copy
import csv
import email
import hashlib
import imaplib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.header import decode_header, make_header
from html import unescape
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    import eat_schedule as eat
except Exception:  # pragma: no cover - defensive fallback if imported oddly
    eat = None

try:
    import publish_ledger as pl
except ImportError:  # imported as part of the scripts package
    try:
        from scripts import publish_ledger as pl
    except Exception:  # pragma: no cover
        pl = None

ROOT = Path(__file__).resolve().parents[1]
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
DAILY_EMAILS_JSON = ROOT / os.getenv("DAILY_EMAILS_JSON", "data/daily_emails.json")
FEEDS_FILE = ROOT / os.getenv("FEEDS_FILE", "feeds.txt")
MAX_ITEMS = int(os.getenv("MAX_ITEMS", "40"))

JOB_LABELS = [s.strip() for s in os.getenv("JOB_LABELS", "Job-Alerts").split(",") if s.strip()]
PRIORITY_LABELS = [s.strip() for s in os.getenv("PRIORITY_LABELS", "Priority-Tasks").split(",") if s.strip()]

JOB_HEADERS = [
    "Date","Skill Track","Platform","Job Title","Job URL","Description",
    "Match Score","Missing Requirements","Tailored Cover Letter","Status"
]


def log(msg: str) -> None:
    print(f"[fetch_inputs] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[fetch_inputs][WARN] {msg}", file=sys.stderr, flush=True)


_LAST_PREVIEW_SEND_MONO = 0.0
PREVIEW_SEND_SPACING_SECONDS = 1.0

_LAST_SELECTED_DOMAIN = None


def _pace_preview_send() -> None:
    """Light ~1s spacing between outbound Telegram preview requests."""
    global _LAST_PREVIEW_SEND_MONO
    if PREVIEW_SEND_SPACING_SECONDS <= 0:
        return
    now = time.monotonic()
    if _LAST_PREVIEW_SEND_MONO:
        wait = PREVIEW_SEND_SPACING_SECONDS - (now - _LAST_PREVIEW_SEND_MONO)
        if wait > 0:
            time.sleep(wait)
    _LAST_PREVIEW_SEND_MONO = time.monotonic()


def now_date() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv_rows(path: Path, rows: list[dict[str, str]], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in headers})


def existing_job_urls(rows: Iterable[dict[str, str]]) -> set[str]:
    urls = set()
    for r in rows:
        u = (r.get("Job URL") or "").strip()
        if u:
            urls.add(normalize_url(u))
    return urls


JOB_SOURCES_FILE = ROOT / os.getenv("JOB_SOURCES_FILE", "data/job-sources.json")
JOB_SOURCES_EXAMPLE_FILE = JOB_SOURCES_FILE.with_name("job-sources.example.json")
PROFILE_FACTS_FILE = ROOT / os.getenv("PROFILE_FACTS_FILE", "scripts/profile_facts.json")
MIN_SCORE_FOR_DRAFT = int(os.getenv("MIN_SCORE_FOR_DRAFT", "7"))
TELEGRAM_CHANNEL_CURSOR_DEFAULT = "data/.telegram_channel_cursor.json"
SOURCE_HEALTH_FILE = ROOT / os.getenv("SOURCE_HEALTH_FILE", "data/source_health.json")
SOURCE_HEALTH_STATUSES = ("ok", "empty", "auth_err", "parse_err")
GMAIL_BUCKETS = ("MONEY_CLIENT", "INTERVIEW_INVITE", "LEARNING_GRANT", "NOISE_DROP")

SOURCE_HEALTH_COUNTS: dict[str, int] = {s: 0 for s in SOURCE_HEALTH_STATUSES}
SOURCE_HEALTH_SOURCES: list[dict] = []


def reset_source_health() -> None:
    global SOURCE_HEALTH_COUNTS, SOURCE_HEALTH_SOURCES
    SOURCE_HEALTH_COUNTS = {s: 0 for s in SOURCE_HEALTH_STATUSES}
    SOURCE_HEALTH_SOURCES = []


def record_source_health(source_id: str, status: str, items: int = 0, reason: str = "") -> None:
    """Record one source's health and emit a compact machine-readable log line."""
    if status not in SOURCE_HEALTH_STATUSES:
        status = "parse_err"
    SOURCE_HEALTH_COUNTS[status] = SOURCE_HEALTH_COUNTS.get(status, 0) + 1
    entry = {"id": str(source_id or "(unnamed)")[:120], "status": status, "items": int(items or 0)}
    if reason:
        entry["reason"] = str(reason)[:180]
    SOURCE_HEALTH_SOURCES.append(entry)
    tail = f" reason={entry['reason']}" if reason else ""
    log(f"[source-health] status={status} source={entry['id']} items={entry['items']}{tail}")


def source_error_status(exc: Exception) -> tuple[str, str]:
    """Map a source exception to one of the four health states + short reason."""
    import urllib.error
    if isinstance(exc, urllib.error.HTTPError) and exc.code in {401, 403, 407}:
        return "auth_err", f"HTTP {exc.code} {getattr(exc, 'reason', '')}".strip()
    if isinstance(exc, (ValueError, ET.ParseError, UnicodeError)) or "json" in type(exc).__name__.lower():
        return "parse_err", f"{type(exc).__name__}: {str(exc)[:120]}"
    if isinstance(exc, urllib.error.HTTPError):
        return "parse_err", f"HTTP {exc.code} {getattr(exc, 'reason', '')}".strip()
    return "parse_err", f"{type(exc).__name__}: {str(exc)[:120]}"


def source_health_summary() -> dict:
    counts = {s: int(SOURCE_HEALTH_COUNTS.get(s, 0)) for s in SOURCE_HEALTH_STATUSES}
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "sources": list(SOURCE_HEALTH_SOURCES),
    }


def save_source_health(path: Path | None = None) -> dict:
    summary = source_health_summary()
    target = path or SOURCE_HEALTH_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        warn(f"Could not write source health {target}: {e}")
    c = summary["counts"]
    log(
        "[source-health] summary "
        + " ".join(f"{k}={c[k]}" for k in SOURCE_HEALTH_STATUSES)
    )
    return summary

BATCH2_TRACKS = ["fullstack-web", "ai-ml-data", "qa-testing", "python-automation", "video-editing"]
TRACK_LABELS = {
    "fullstack-web": "Next.js/React/TypeScript/Supabase",
    "ai-ml-data": "AI/RAG/annotation",
    "qa-testing": "QA/mobile testing",
    "python-automation": "Python automation",
    "video-editing": "video/editing",
}
TRACK_KEYWORDS = {
    "fullstack-web": ["next.js", "nextjs", "react", "typescript", "frontend", "full stack", "fullstack", "supabase", "postgres", "tailwind", "api", "dashboard", "web app"],
    "ai-ml-data": ["machine learning", "ml", "llm", "rag", "ai agent", "prompt", "nlp", "annotation", "data labeling", "pandas", "computer vision", "evaluation"],
    "qa-testing": ["qa", "tester", "test case", "manual testing", "mobile testing", "bug report", "regression", "usability", "quality assurance", "android", "ios"],
    "python-automation": ["python", "automation", "script", "scraper", "selenium", "playwright", "bot", "etl", "workflow", "api integration", "csv", "cron"],
    "video-editing": ["video editor", "video editing", "shorts", "reels", "tiktok", "youtube", "capcut", "premiere", "after effects", "motion graphics", "faceless"],
}
# Backward-compatible aliases for old rows/config hints.
TRACK_ALIASES = {
    "general-gigs": "python-automation",
    "ai-ml": "ai-ml-data",
    "qa": "qa-testing",
    "fullstack": "fullstack-web",
    "video": "video-editing",
}

DEFAULT_JOB_SOURCES = {
    "version": 1,
    "defaults": {"enabled": True, "max_items": MAX_ITEMS, "timeout_seconds": 20, "user_agent": "Mozilla/5.0 (life-agent)"},
    "prefilter": {
        "enabled": True,
        "deny_title_regex": [
            r"(?i)\b(verify your (new )?device|security alert|one[- ]time code|password reset|2fa|two[- ]step verification)\b",
            r"(?i)\b(receipt|invoice|payment confirmation|order confirmation|shipping confirmation)\b",
            r"(?i)\b(newsletter|digest|webinar|sale|promo|giveaway|discount|unsubscribe)\b",
        ],
        "deny_text_contains": ["unsubscribe", "view in browser", "manage preferences", "privacy policy"],
        "allow_job_hints": ["hiring", "job", "role", "contract", "freelance", "remote", "apply", "engineer", "developer", "designer", "tester", "qa", "editor", "python", "react"],
    },
    "scoring": {"min_score_for_draft": MIN_SCORE_FOR_DRAFT},
    "sources": [],
}


def resolve_job_sources_path() -> Path | None:
    """Prefer local gitignored config; fall back to example schema in CI."""
    for path in (JOB_SOURCES_FILE, JOB_SOURCES_EXAMPLE_FILE):
        try:
            if path.exists():
                return path
        except Exception:
            continue
    return None


def load_job_sources_config() -> dict:
    path = resolve_job_sources_path()
    if path is None:
        return copy.deepcopy(DEFAULT_JOB_SOURCES)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = copy.deepcopy(DEFAULT_JOB_SOURCES)
            merged.update(data)
            # Keep nested fallbacks when a config omits optional sub-keys.
            for key in ("defaults", "prefilter", "scoring"):
                if isinstance(data.get(key), dict):
                    base = copy.deepcopy(DEFAULT_JOB_SOURCES.get(key) or {})
                    base.update(data[key])
                    merged[key] = base
            return merged
    except Exception as e:
        warn(f"Could not read {path}: {e}. Using defaults/feeds.txt fallback.")
    return copy.deepcopy(DEFAULT_JOB_SOURCES)


def normalize_track(track: str) -> str:
    t = (track or "").strip().lower()
    t = TRACK_ALIASES.get(t, t)
    return t if t in BATCH2_TRACKS else ""


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        scheme = (parts.scheme or "https").lower()
        netloc = parts.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        path = re.sub(r"/+", "/", parts.path or "/").rstrip("/") or "/"
        # drop tracking params and fragments; keep stable params
        drop_prefixes = ("utm_",)
        drop_exact = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"}
        kept = []
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            lk = k.lower()
            if lk in drop_exact or any(lk.startswith(p) for p in drop_prefixes):
                continue
            kept.append((k, v))
        query = urlencode(sorted(kept))
        return urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        cleaned = re.sub(r"#.*$", "", raw)
        cleaned = re.sub(r"[?&](utm_[^=]+=[^&]+&?)+", "", cleaned)
        return cleaned.rstrip("/")


def normalize_title_key(title: str) -> str:
    t = clean_text(title, 300).lower()
    t = re.sub(r"[^a-z0-9\s]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def dedupe_key(url: str, title: str = "", source: str = "") -> str:
    nu = normalize_url(url)
    if nu:
        return f"url:{nu}"
    return f"title:{normalize_title_key(title)}|source:{(source or '').strip().lower()}"


_HTML_BLOCK_RE = re.compile(r"(?is)<(style|script)\b[^>]*>.*?</\1\s*>")
_HTML_OPEN_BLOCK_RE = re.compile(r"(?is)<(style|script)\b[^>]*>.*$")
_HTML_COMMENT_RE = re.compile(r"(?s)<!--.*?-->")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_INVISIBLE_RE = re.compile(r"[\u00ad\u200b-\u200f\u2060\ufeff]")


def clean_text(s: str, limit: int = 500) -> str:
    """Strip style/script blocks, tags, entities, and invisible padding."""
    text = _HTML_BLOCK_RE.sub(" ", s or "")
    # Unclosed <style>/<script> blocks would otherwise leak CSS/JS as body text.
    text = _HTML_OPEN_BLOCK_RE.sub(" ", text)
    text = _HTML_COMMENT_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = unescape(text)
    text = _INVISIBLE_RE.sub("", text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def extract_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        parts = []
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            if ctype == "text/plain":
                try:
                    parts.append(part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace"))
                except Exception:
                    pass
        if parts:
            return "\n".join(parts)
        # fallback to html
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                try:
                    return clean_text(part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace"), 2000)
                except Exception:
                    pass
        return ""
    try:
        payload = msg.get_payload(decode=True)
        if payload is None:
            raw = msg.get_payload()
            return raw if isinstance(raw, str) else ""
        return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
    except Exception:
        return ""


def extract_urls(text: str) -> list[str]:
    urls = re.findall(r"https?://[^\s\"'<>]+", text or "")
    # de-dupe preserve order
    seen, out = set(), []
    for u in urls:
        u = u.rstrip(").,;]")
        nu = normalize_url(u)
        if nu not in seen:
            seen.add(nu)
            out.append(u)
    return out


def guess_platform(text: str, url: str) -> str:
    hay = f"{text} {url}".lower()
    for name in ["upwork", "freelancer", "fiverr", "linkedin", "indeed", "remoteok", "weworkremotely", "wellfound", "telegram"]:
        if name in hay:
            return name.capitalize() if name != "linkedin" else "LinkedIn"
    return "Other"


def classify_track(text: str) -> str:
    t = (text or "").lower()
    best_track, best_score = "python-automation", 0
    for track in BATCH2_TRACKS:
        score = sum(1 for kw in TRACK_KEYWORDS.get(track, []) if kw in t)
        if score > best_score:
            best_track, best_score = track, score
    # Slightly bias generic "python developer" toward python-automation unless web/AI/QA/video clearly wins.
    if best_score == 0 and "python" in t:
        return "python-automation"
    return best_track


def non_job_reason(row: dict[str, str], config: dict | None = None) -> str | None:
    cfg = (config or {}).get("prefilter") if isinstance((config or {}).get("prefilter"), dict) else DEFAULT_JOB_SOURCES["prefilter"]
    if not cfg.get("enabled", True):
        return None
    title = clean_text(row.get("Job Title") or "", 300)
    desc = clean_text(row.get("Description") or "", 2000)
    url = (row.get("Job URL") or "").strip()
    hay = f"{title}\n{desc}\n{url}".strip()
    low = hay.lower()
    if not title and not desc:
        return "empty-item"
    if cfg.get("require_url_for_feed_items") and not url:
        return "missing-url"
    for pat in cfg.get("deny_title_regex") or []:
        try:
            if re.search(pat, title) or re.search(pat, hay):
                return "non-job-keyword"
        except re.error:
            continue
    for needle in cfg.get("deny_text_contains") or []:
        if needle.lower() in low:
            return "non-job-text"
    # If it's clearly promotional/transactional and has no job hints, drop.
    hints = [h.lower() for h in (cfg.get("allow_job_hints") or [])]
    has_hint = any(h in low for h in hints)
    promo_signals = ["limited time", "offer", "discount", "sale", "webinar", "newsletter", "receipt", "invoice", "verify", "security alert"]
    promo = sum(1 for s in promo_signals if s in low)
    if promo >= 2 and not has_hint:
        return "promo-or-transactional"
    # Very short / no-context items without URL and no job hint are junk.
    if len(title) < 8 and not url and not has_hint:
        return "too-vague"
    return None


GMAIL_NOISE_RE = re.compile(
    r"(?i)\b("
    r"receipt|invoice|payment confirmation|order confirmation|shipping confirmation|payout statement|"
    r"transaction confirmation|verify your (new )?device|security alert|one[- ]time (code|password)|"
    r"password reset|2fa|two[- ]step verification|verification code|sign[- ]in attempt|new login|"
    r"suspicious sign[- ]?in|newsletter|unsubscribe|view in browser|manage preferences|webinar|"
    r"giveaway|discount|promo code|sale ends|limited time offer|daily digest|weekly digest"
    r")\b"
)
GMAIL_MONEY_STRONG_RE = re.compile(
    r"(?i)("
    r"telega\.io|@sarfzmp|\bsarfzmp\b|\bcontract\b|\bproposal\b|\bclient\b|\bquote\b|"
    r"\bnew order\b|\border received\b|\bproject brief\b|\bedge ?program\b|edgeprogram|"
    r"randd-group|\br&d group\b|\bprotrack\b|\bpaid task\b|\bscope of work\b|\bnew assignment\b"
    r")"
)
# Trading-voucher promos and generic marketing/newsletter onboarding often say
# "Dear Client" or "client channels", which must never be treated as MONEY_CLIENT.
GMAIL_PROMO_NOISE_RE = re.compile(
    r"(?i)("
    r"trading vouchers?|stock trading is now open|23-hour (us )?stock|"
    r"\bcfds?\b|\bxtrend\b|afa regional sponsor|broker(age)?|"
    r"registered on the website|registration was successful|welcome to [a-z0-9 ._-]{1,40}!"
    r"|channel groups are how you stay organized|how to keep every client|"
    r"marketing newsletter|newsletter|unsubscribe|manage preferences|view in browser"
    r"|customer\.io|utm_campaign="
    r")"
)
GMAIL_MONEY_RE = re.compile(
    r"(?i)("
    r"telega\.io|@sarfzmp|\bsarfzmp\b|\bcontract\b|\bfreelance\b|\bproposal\b|\bclient\b|"
    r"\bquote\b|\bnew order\b|\border received\b|\bproject brief\b|\bupwork\b|\bfiverr\b|"
    r"\bfreelancer\b|\bedge ?program\b|edgeprogram|randd-group|\br&d group\b|\bprotrack\b|"
    r"\bpaid task\b|\bscope of work\b|\bnew assignment\b"
    r")"
)
GMAIL_INTERVIEW_RE = re.compile(
    r"(?i)\b("
    r"interview|assessment|coding (test|challenge)|take[- ]home|hackerrank|codility|"
    r"technical screen|schedule (a )?(call|interview)|interview invitation|"
    r"invitation to interview|next steps?|candidate (portal|profile)|offer letter|job invite"
    r")\b"
)
GMAIL_LEARNING_RE = re.compile(
    r"(?i)\b("
    r"certification|certificate|scholarship|\bgrant\b|fellowship|ambassador|mentorship|"
    r"bootcamp|training program|course|learning|workshop|free class"
    r")\b"
)
GMAIL_URGENT_RE = re.compile(
    r"(?i)\b(urgent|asap|deadline|expires? (today|tomorrow|within 24)|within 24 hours|"
    r"today|tomorrow|final reminder|action required)\b"
)
# Marketing / lifecycle drip signals (course-platform re-engagement nudges,
# webinar/podcast promos, generic university degree ads). These never outrank
# a real scholarship/grant/fellowship opportunity.
GMAIL_PROMO_RE = re.compile(
    r"(?i)("
    r"\b\d{1,2}%\s*off\b|\bpromo(tion(al)?)?\b|\bdiscount\b|\bsale\b|\boffer\b|"
    r"\bwebinar\b|\bpodcast\b|\bepisode\b|\bebook\b|\bdownload (now|dossier)\b|"
    r"\benrol(l)? now\b|\bupgrade\b|\bsubscribe\b|\blimited[- ]time\b|\bspecial\b|"
    r"\bmaster['’]?s\b|\bbachelor['’]?s\b|\bdegree\b|\buniversity\b|\bfaculty\b|"
    r"\badmissions?\b|\bapply now\b"
    r")"
)
GMAIL_LEARNING_STRONG_RE = re.compile(
    r"(?i)\b("
    r"scholarship|fellowship|\bgrant\b|fully[- ]funded|tuition|bursary|stipend|"
    r"mentorship|ambassador|eligib(le|ility)|application deadline|"
    r"admitted|acceptance"
    r")\b"
)
GMAIL_LEARNING_DRIP_RE = re.compile(
    r"(?i)("
    r"spend (friday|the weekend) with you|your course wants|"
    r"guess you['’]?re ignoring|we['’]?ll stop these emails|"
    r"got a (minute|little free time)|turn it into a learning moment|"
    r"pick up a new hobby|binge[- ]watch|strengthen your cv|"
    r"wondering how credible|wonder no more|still (thinking|interested)|"
    r"don['’]?t you\?|come back|miss you"
    r")"
)
# Senders whose "learning" branding is lifecycle marketing unless paired with
# a concrete scholarship/grant/fellowship signal.
GMAIL_LEARNING_MARKETING_SENDER_RE = re.compile(
    r"(?i)\b(alison|elearning industry|tech global university|techtitute)\b"
)


def _gmail_text(item: dict | str) -> str:
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item or "")
    parts = [
        item.get("from"), item.get("sender"), item.get("subject"), item.get("snippet"),
        item.get("body"), item.get("text"),
    ]
    return "\n".join(str(p) for p in parts if p)


def classify_gmail_item(item: dict | str) -> str:
    """Strictly bucket a Gmail/priority item into one of the four buckets."""
    text = clean_text(_gmail_text(item), 4000)
    subject = clean_text(str(item.get("subject") or ""), 300) if isinstance(item, dict) else text[:200]
    sender = clean_text(str(item.get("from") or ""), 200) if isinstance(item, dict) else ""
    # Receipts / security / newsletters / promos are dropped before alerting,
    # except an explicit new-order/client-request message that merely contains
    # a noisy word (e.g. "New order on Telega.io for @sarfzmp").
    # Trading-voucher promos and generic registration/marketing newsletters are
    # hard-dropped even when they address the recipient as "Dear Client".
    strong_scope = subject + "\n" + sender
    real_client_scope = re.compile(
        r"(?i)(new order|order received|project brief|contract|proposal|"
        r"paid task|scope of work|new assignment|telega\.io|@sarfzmp|edge ?program|"
        r"randd-group|r&d group|protrack)"
    )
    if GMAIL_PROMO_NOISE_RE.search(text) and not real_client_scope.search(strong_scope):
        return "NOISE_DROP"
    if GMAIL_NOISE_RE.search(text):
        if GMAIL_MONEY_STRONG_RE.search(strong_scope) and real_client_scope.search(strong_scope):
            return "MONEY_CLIENT"
        return "NOISE_DROP"
    if GMAIL_MONEY_STRONG_RE.search(text):
        return "MONEY_CLIENT"
    if GMAIL_INTERVIEW_RE.search(text):
        return "INTERVIEW_INVITE"
    if GMAIL_MONEY_RE.search(text):
        return "MONEY_CLIENT"
    learning = GMAIL_LEARNING_RE.search(text)
    strong_learning = GMAIL_LEARNING_STRONG_RE.search(text)
    if learning or strong_learning:
        # Re-engagement drips and generic degree/podcast/webinar marketing are
        # promo noise unless backed by a concrete scholarship/grant signal.
        if GMAIL_LEARNING_DRIP_RE.search(text):
            return "NOISE_DROP"
        if not strong_learning and GMAIL_LEARNING_MARKETING_SENDER_RE.search(sender or subject):
            return "NOISE_DROP"
        if GMAIL_PROMO_RE.search(text) and not strong_learning:
            return "NOISE_DROP"
        return "LEARNING_GRANT"
    # Unknown priority items are treated as noise so they never ping the user.
    return "NOISE_DROP"


def gmail_is_urgent(item: dict, bucket: str | None = None) -> bool:
    """Urgent Gmail triggers for flash alerts: money/client or interview items."""
    b = bucket or item.get("bucket") or classify_gmail_item(item)
    if b in {"MONEY_CLIENT", "INTERVIEW_INVITE"}:
        return True
    return False


def enrich_gmail_item(item: dict) -> dict:
    out = dict(item) if isinstance(item, dict) else {"subject": str(item)}
    bucket = classify_gmail_item(out)
    out["bucket"] = bucket
    out["urgent"] = gmail_is_urgent(out, bucket)
    return out


def triage_gmail_items(items: Iterable[dict]) -> dict[str, list[dict]]:
    """Bucket all Gmail items; NOISE_DROP is separated and never alerted."""
    buckets: dict[str, list[dict]] = {b: [] for b in GMAIL_BUCKETS}
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        item = enrich_gmail_item(raw)
        buckets[item["bucket"]].append(item)
    return buckets


def load_profile_facts() -> dict[str, list[str]]:
    facts: dict[str, list[str]] = {}
    # Prefer explicit facts file if present.
    if PROFILE_FACTS_FILE.exists():
        try:
            obj = json.loads(PROFILE_FACTS_FILE.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                for k, v in obj.items():
                    tk = normalize_track(k) or k
                    if isinstance(v, list):
                        facts[tk] = [str(x).strip() for x in v if str(x).strip()]
                return facts
        except Exception as e:
            warn(f"Could not read {PROFILE_FACTS_FILE}: {e}")
    # Fallback: extract concrete bullets/lines from profiles (no invention).
    for track in BATCH2_TRACKS:
        p = ROOT / "profiles" / f"{track}.md"
        if not p.exists() and track == "python-automation":
            p = ROOT / "profiles" / "general-gigs.md"
        items: list[str] = []
        if p.exists():
            for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip().lstrip("-* ").strip()
                if not line or line.startswith("#"):
                    continue
                if any(x in line.lower() for x in ["replace with", "example", "add more", "no fake"]):
                    continue
                if len(line) >= 20:
                    items.append(clean_text(line, 140))
                if len(items) >= 8:
                    break
        if items:
            facts[track] = items
    return facts


def score_job(row: dict[str, str]) -> tuple[int, str, str]:
    """Deterministic multi-skill score (1-10), missing reqs, suggested track."""
    title = clean_text(row.get("Job Title") or "", 200)
    desc = clean_text(row.get("Description") or "", 1500)
    text = f"{title} {desc}".lower()
    # hard non-job guard
    reason = non_job_reason(row)
    if reason:
        return 1, f"Non-job/low-signal ({reason})", normalize_track(row.get("Skill Track") or "") or "python-automation"

    scores: dict[str, int] = {}
    for track in BATCH2_TRACKS:
        kws = TRACK_KEYWORDS.get(track, [])
        hits = sum(1 for kw in kws if kw in text)
        # small boost for explicit stack phrases
        bonus = 0
        if track == "fullstack-web" and any(k in text for k in ["next.js", "react", "typescript", "supabase"]):
            bonus += 2
        if track == "ai-ml-data" and any(k in text for k in ["rag", "llm", "annotation", "prompt"]):
            bonus += 2
        if track == "qa-testing" and any(k in text for k in ["test cases", "manual testing", "mobile testing", "qa"]):
            bonus += 2
        if track == "python-automation" and any(k in text for k in ["python", "automation", "script", "scraper"]):
            bonus += 2
        if track == "video-editing" and any(k in text for k in ["video editing", "reels", "shorts", "premiere", "capcut"]):
            bonus += 2
        scores[track] = hits + bonus

    suggested = max(scores, key=lambda k: (scores[k], -BATCH2_TRACKS.index(k)))
    chosen = normalize_track(row.get("Skill Track") or "") or suggested
    chosen_score = scores.get(chosen, 0)
    best = scores.get(suggested, 0)

    if best <= 0:
        return 2, "No clear skill-keyword match; needs manual review", chosen
    # Map hits to 1-10. Conservative.
    if chosen_score >= 8:
        score = 9
    elif chosen_score >= 6:
        score = 8
    elif chosen_score >= 4:
        score = 7
    elif chosen_score >= 3:
        score = 6
    elif chosen_score >= 2:
        score = 5
    else:
        score = 4
    # Penalize vague/short descriptions
    if len(desc) < 60:
        score = max(1, score - 2)
    if not (row.get("Job URL") or "").strip():
        score = max(1, score - 1)
    score = max(1, min(10, score))

    missing = []
    if len(desc) < 60:
        missing.append("unclear scope/requirements")
    if not (row.get("Job URL") or "").strip():
        missing.append("missing canonical URL")
    # track-specific gap hints only when signal missing
    must_have = {
        "fullstack-web": ["react/next.js", "typescript", "supabase/postgres"],
        "ai-ml-data": ["llm/rag or data task", "evaluation criteria"],
        "qa-testing": ["test scope/platform", "bug-report format"],
        "python-automation": ["python stack", "automation target"],
        "video-editing": ["editing style/format", "tool/channel requirements"],
    }
    for req in must_have.get(chosen, []):
        req_parts = [p for p in re.split(r"/| or ", req) if p.strip()]
        if not any(p.lower() in text for p in req_parts):
            # only report as missing when not evidenced in posting
            pass
    if suggested != chosen and best > chosen_score + 1:
        missing.append(f"Suggested track: {suggested}")
    if score < 7 and not missing:
        missing.append("Needs manual review for exact stack/scope fit")
    return score, (", ".join(missing) if missing else "None"), suggested


def build_grounded_proposal(row: dict[str, str], profile_facts: dict[str, list[str]]) -> str:
    track = normalize_track(row.get("Skill Track") or "") or "python-automation"
    facts = profile_facts.get(track) or profile_facts.get("general-gigs") or []
    title = clean_text(row.get("Job Title") or "this role", 120)
    company = clean_text(row.get("Platform") or "your team", 60)
    # Use only real facts; if none, be honest and generic without inventing.
    fact_lines = []
    for f in facts[:3]:
        # keep factual, short
        fact_lines.append(f"- {clean_text(f, 120)}")
    if not fact_lines:
        fact_lines.append("- I can share relevant repo/work samples on request (no inflated claims).")
    opener = f"Hi {company} team, I’m applying for {title}. I can help with the listed {TRACK_LABELS.get(track, track)} needs based on the real work I’ve documented below."
    evidence = "Relevant evidence (from my tracked profile):\n" + "\n".join(fact_lines)
    approach = "How I’d start: confirm the exact scope, deliver a small first milestone, and share progress in short updates so you can review early."
    close = "If this fits, what is the first task you want done this week?"
    proposal = "\n\n".join([opener, evidence, approach, close])
    # keep within 150-200 words-ish by trimming/expanding conservatively
    words = proposal.split()
    if len(words) > 200:
        proposal = " ".join(words[:200])
    if len(words) < 120:
        proposal += " I’ll keep communication clear, stick to the agreed scope, and only claim experience I can show from my actual project/profile records."
    return proposal.strip()


def send_job_preview(
    row: dict[str, str],
    item_id: str,
    *,
    disable_notification: bool = False,
    now=None,
) -> bool:
    # Hard night mute: never ping Telegram 20:00-05:00 EAT.
    if eat is not None and eat.quiet_hours_blocked(now):
        log("Job preview suppressed during night mute (20:00-05:00 EAT); queued for morning package.")
        return False
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_HQ_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        warn("No TELEGRAM_BOT_TOKEN/TELEGRAM_HQ_CHAT_ID/TELEGRAM_CHAT_ID; printing job preview.")
        print("----- JOB PREVIEW -----")
        print(row.get("Job Title", ""))
        print(row.get("Job URL", ""))
        print(row.get("Tailored Cover Letter", ""))
        print("-----------------------")
        return False
    title = (row.get("Job Title") or "").strip()
    url = (row.get("Job URL") or "").strip() or "(no url)"
    track = (row.get("Skill Track") or "").strip()
    score = (row.get("Match Score") or "").strip()
    missing = (row.get("Missing Requirements") or "None").strip()
    proposal = (row.get("Tailored Cover Letter") or "").strip()
    text = (
        f"JOB PROPOSAL PREVIEW (score {score}/10)\n"
        f"Track: {track}\n"
        f"Title: {title}\n"
        f"URL: {url}\n"
        f"Missing: {missing}\n\n"
        f"Draft (review before sending; no auto-submit):\n{proposal[:2800]}"
    )
    payload = {
        "chat_id": chat_id,
        "text": text[:3900],
        "disable_web_page_preview": "true",
        "reply_markup": json.dumps({"inline_keyboard": [[
            {"text": "✅ Approve draft", "callback_data": f"job:approve:{item_id}"},
            {"text": "⏭ Skip", "callback_data": f"job:skip:{item_id}"},
        ]]}, ensure_ascii=False),
    }
    if disable_notification:
        payload["disable_notification"] = "true"
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        # Pace Telegram sends (~1s) to avoid hitting API burst limits.
        _pace_preview_send()
        with urllib.request.urlopen(req, timeout=20) as resp:
            ok = 200 <= resp.status < 300
            if not ok:
                warn(f"Telegram preview non-2xx: {resp.status}")
            return ok
    except Exception as e:
        warn(f"Failed to send Telegram job preview: {e}")
        return False


def fetch_imap_jobs_and_priority() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    host = os.getenv("IMAP_HOST")
    user = os.getenv("IMAP_USER")
    password = os.getenv("IMAP_PASS")
    mailbox = os.getenv("IMAP_MAILBOX", "INBOX")
    if not (host and user and password):
        warn("IMAP env vars not fully set (IMAP_HOST/IMAP_USER/IMAP_PASS). Skipping email fetch.")
        return [], []

    jobs: list[dict[str, str]] = []
    priority: list[dict[str, str]] = []
    try:
        M = imaplib.IMAP4_SSL(host)
        M.login(user, password)
    except Exception as e:
        status, reason = source_error_status(e)
        if "auth" in reason.lower() or "login" in reason.lower():
            status = "auth_err"
        warn(f"IMAP login failed: {e}")
        record_source_health("imap", status, 0, reason)
        return [], []
    record_source_health("imap", "ok", 0)

    def scan_labels(labels: list[str], kind: str):
        for label in labels:
            # try label as mailbox/label; fallback to INBOX search by header/subject
            selected = False
            for mbox in [label, mailbox]:
                try:
                    typ, _ = M.select(f'"{mbox}"' if " " in mbox else mbox, readonly=True)
                    if typ == "OK":
                        selected = True
                        break
                except Exception:
                    continue
            if not selected:
                warn(f"Could not select mailbox/label '{label}'.")
                continue
            try:
                typ, data = M.search(None, "UNSEEN")
                if typ != "OK":
                    continue
                ids = (data[0] or b"").split()[-MAX_ITEMS:]
                for msg_id in ids:
                    typ, msg_data = M.fetch(msg_id, "(RFC822)")
                    if typ != "OK" or not msg_data or not msg_data[0]:
                        continue
                    raw = msg_data[0][1]
                    msg = email.message_from_bytes(raw)
                    subject = decode_mime(msg.get("Subject"))
                    sender = decode_mime(msg.get("From"))
                    body = extract_body(msg)
                    text = f"{subject}\n{body}"
                    urls = extract_urls(text)
                    if kind == "job":
                        url = urls[0] if urls else ""
                        jobs.append({
                            "Date": now_date(),
                            "Skill Track": classify_track(text),
                            "Platform": guess_platform(f"{sender} {subject}", url),
                            "Job Title": clean_text(subject, 140) or "(no subject)",
                            "Job URL": url,
                            "Description": clean_text(body or subject, 500),
                            "Match Score": "",
                            "Missing Requirements": "",
                            "Tailored Cover Letter": "",
                            "Status": "New",
                        })
                    else:
                        item = {
                            "id": msg_id.decode(errors="ignore"),
                            "from": clean_text(sender, 120),
                            "subject": clean_text(subject, 180),
                            "snippet": clean_text(body or subject, 300),
                            "suggested_action": "",
                            "received_at": decode_mime(msg.get("Date")),
                        }
                        enriched = enrich_gmail_item(item)
                        if enriched["bucket"] == "NOISE_DROP":
                            log(f"NOISE_DROP gmail item dropped before alerting: {item['subject'][:80]}")
                            continue
                        priority.append(enriched)
            except Exception as e:
                warn(f"Error scanning '{label}': {e}")

    try:
        scan_labels(JOB_LABELS, "job")
        scan_labels(PRIORITY_LABELS, "priority")
        M.logout()
    except Exception as e:
        warn(f"IMAP session error: {e}")
    return jobs, priority


def parse_feed(url: str, timeout: int = 20, user_agent: str = "Mozilla/5.0 (life-agent)") -> list[dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        ctype = (resp.headers.get("content-type") or "").lower()
    text = data.decode("utf-8", errors="replace")
    if re.search(r"(?i)https?://(?:www\.)?t\.me/(?:s/)?[A-Za-z0-9_]+", url or "") or "tgme_widget_message" in text:
        return parse_telegram_preview(url, text)
    if "xml" not in ctype and not text.lstrip().startswith("<?xml") and "<rss" not in text[:500].lower() and "<feed" not in text[:500].lower():
        return parse_telegram_preview(url, text)
    root = ET.fromstring(data)
    items: list[dict[str, str]] = []
    # RSS
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        items.append({"title": title, "url": link, "desc": desc})
    # Atom
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//a:entry", ns):
        title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        link_el = entry.find("a:link[@rel='alternate']", ns) or entry.find("a:link", ns)
        link = (link_el.get("href") if link_el is not None else "").strip()
        desc = (entry.findtext("a:summary", default="", namespaces=ns) or entry.findtext("a:content", default="", namespaces=ns) or "").strip()
        items.append({"title": title, "url": link, "desc": desc})
    return items


def parse_json_feed(url: str, field_map: dict | None = None, timeout: int = 20, user_agent: str = "Mozilla/5.0 (life-agent)") -> list[dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    fm = field_map or {}
    items = data
    items_path = (fm.get("items_path") or "").strip()
    if items_path:
        cur = data
        for part in items_path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                cur = None
                break
        items = cur
    if isinstance(items, dict):
        # common shapes: {"items":[...]} or {"jobs":[...]}
        for k in ["items", "jobs", "data", "results"]:
            if isinstance(items.get(k), list):
                items = items.get(k)
                break
    if not isinstance(items, list):
        return []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        title = str(it.get(fm.get("title", "title")) or it.get("position") or it.get("name") or "").strip()
        link = str(it.get(fm.get("url", "url")) or it.get("link") or it.get("apply_url") or "").strip()
        desc = str(it.get(fm.get("description", "description")) or it.get("body") or it.get("text") or "").strip()
        company = str(it.get(fm.get("company", "company")) or "").strip()
        if company and company.lower() not in title.lower():
            title = f"{title} at {company}".strip()
        out.append({"title": title, "url": link, "desc": desc})
    return out


TELEGRAM_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")


def extract_telegram_handle(value: str) -> str:
    """Normalize '@handle', 'handle', or t.me/s/<handle> URL to a handle."""
    raw = (value or "").strip()
    if not raw:
        return ""
    m = re.search(r"(?i)(?:https?://)?(?:www\.)?t\.me/(?:s/)?([A-Za-z0-9_]+)", raw)
    if m:
        return m.group(1)
    raw = raw.lstrip("@").strip("/")
    return raw if TELEGRAM_HANDLE_RE.fullmatch(raw) else ""


def telegram_channel_url(handle: str) -> str:
    h = extract_telegram_handle(handle)
    return f"https://t.me/s/{h}" if h else ""


def _html_to_text(fragment: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>", "\n", fragment or "")
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = unescape(s)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def parse_telegram_preview(channel_url: str, html: str, max_items: int | None = None) -> list[dict[str, str]]:
    """Parse public https://t.me/s/<channel> preview HTML into job-like items.

    Uses message containers keyed by data-post="<channel>/<id>" so each message
    gets its stable permalink (safe cross-run dedupe) and its own text block.
    """
    html = html or ""
    limit = int(max_items or MAX_ITEMS or 40)
    channel_handle = extract_telegram_handle(channel_url) or ""
    matches = list(re.finditer(r'data-post="([A-Za-z0-9_]+)/(\d+)"', html))
    items: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    if matches:
        for idx, m in enumerate(matches):
            if len(items) >= limit:
                break
            post_channel = m.group(1)
            msg_id = m.group(2)
            key = f"{post_channel.lower()}/{msg_id}"
            if key in seen_ids:
                continue
            seen_ids.add(key)
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(html)
            segment = html[start:end]
            block_m = re.search(
                r'<div[^>]+class="[^"]*tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
                segment,
                flags=re.S | re.I,
            )
            text = _html_to_text(block_m.group(1)) if block_m else ""
            # Some posts put text in a span or have nested anchors after a <br>.
            if not text:
                continue
            ext_links = []
            for href in re.findall(r'href="(https?://[^"]+)"', segment):
                h = unescape(href).strip()
                if "t.me/" in h or "telegram.me/" in h or "telegram.org/" in h:
                    continue
                if h not in text and h not in ext_links:
                    ext_links.append(h)
            desc = text[:600]
            if ext_links:
                desc = (desc + "\nLinks: " + " ".join(ext_links[:3]))[:800]
            first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), text)
            title = clean_text(first_line, 140)
            handle = post_channel or channel_handle
            url = f"https://t.me/{handle}/{msg_id}" if handle else channel_url
            items.append({"title": title, "url": url, "desc": clean_text(desc, 600)})
    if items:
        return items
    # Fallback for minimal/legacy fixtures without data-post markers.
    blocks = re.findall(r'<div[^>]+class="[^"]*tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', html, flags=re.S | re.I)
    links = re.findall(r'href="(https://t\.me/[^"/]+/\d+)"', html)
    base = f"https://t.me/{channel_handle}" if channel_handle else (channel_url or "").rstrip("/")
    for idx, block in enumerate(blocks[:limit]):
        text = _html_to_text(block)
        if not text:
            continue
        url = links[idx] if idx < len(links) else (f"{base}/{idx + 1}" if base else channel_url)
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), text)
        items.append({
            "title": clean_text(first_line, 140),
            "url": url,
            "desc": clean_text(text, 600),
        })
    return items


def dedupe_telegram_channels(channels: Iterable) -> list[dict]:
    """Normalize and dedupe Tier-1 public channels by handle (case-insensitive)."""
    out: list[dict] = []
    seen: set[str] = set()
    for raw in channels or []:
        if isinstance(raw, str):
            handle = extract_telegram_handle(raw)
            entry = {"handle": handle} if handle else {}
        elif isinstance(raw, dict):
            entry = dict(raw)
            handle = extract_telegram_handle(
                raw.get("handle") or raw.get("channel") or raw.get("url") or raw.get("id") or ""
            )
        else:
            continue
        if not handle:
            continue
        if entry.get("enabled") is False:
            continue
        key = handle.lower()
        if key in seen:
            continue
        seen.add(key)
        entry["handle"] = handle
        entry["id"] = str(entry.get("id") or f"tg-{handle}")
        entry["url"] = str(entry.get("url") or telegram_channel_url(handle))
        entry.setdefault("platform", "Telegram")
        out.append(entry)
    return out


def select_rotating_telegram_channels(
    channels: Iterable,
    cursor: int = 0,
    max_channels_per_run: int = 12,
) -> tuple[list[dict], int]:
    """Return a bounded rotating batch and the next cursor index."""
    unique = dedupe_telegram_channels(channels)
    if not unique:
        return [], 0
    try:
        cursor_i = int(cursor or 0)
    except Exception:
        cursor_i = 0
    try:
        cap = int(max_channels_per_run or 12)
    except Exception:
        cap = 12
    cap = max(1, min(cap, len(unique)))
    start = cursor_i % len(unique)
    batch = [unique[(start + i) % len(unique)] for i in range(cap)]
    next_cursor = (start + cap) % len(unique)
    return batch, next_cursor


def load_telegram_cursor(path: Path) -> dict:
    try:
        if path.exists():
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                return obj
    except Exception as e:
        warn(f"Could not read telegram cursor {path}: {e}")
    return {}


def save_telegram_cursor(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        warn(f"Could not write telegram cursor {path}: {e}")


def source_to_rows(source: dict, defaults: dict) -> list[dict[str, str]]:
    stype = (source.get("type") or "rss").strip().lower()
    sid = (source.get("id") or source.get("url") or stype).strip()
    enabled = source.get("enabled", defaults.get("enabled", True))
    if not enabled:
        log(f"Source skipped (disabled): {sid}")
        return []
    max_items = int(source.get("max_items") or defaults.get("max_items") or MAX_ITEMS)
    timeout = int(source.get("timeout_seconds") or defaults.get("timeout_seconds") or 20)
    ua = str(source.get("user_agent") or defaults.get("user_agent") or "Mozilla/5.0 (life-agent)")
    platform_hint = (source.get("platform") or defaults.get("platform") or "auto").strip()
    track_hint = normalize_track(source.get("track_hint") or defaults.get("track_hint") or "")

    # MTProto/Telethon is optional and must be explicitly gated. Never used in webhook.
    if stype in {"telegram_mtproto", "mtproto", "telethon"}:
        gate = os.getenv("ENABLE_TG_CHANNEL_SCRAPER", "false").strip().lower() == "true"
        if not gate:
            log(f"Source skipped (ENABLE_TG_CHANNEL_SCRAPER=false): {sid}")
            return []
        warn(
            f"MTProto source '{sid}' enabled by env gate. This uses a user session (ToS/account risk). "
            "Run only in a trusted local/isolated job, never in bot webhook. Skipping (reader not bundled)."
        )
        return []

    url = (source.get("url") or "").strip()
    if stype in {"telegram_public", "telegram"}:
        handle = extract_telegram_handle(source.get("handle") or source.get("channel") or url)
        if handle and not re.search(r"(?i)t\.me/s/", url or ""):
            url = telegram_channel_url(handle)
    try:
        if stype in {"rss", "atom"}:
            items = parse_feed(url, timeout=timeout, user_agent=ua)
        elif stype in {"json", "json_feed"}:
            items = parse_json_feed(url, field_map=source.get("field_map") if isinstance(source.get("field_map"), dict) else {}, timeout=timeout, user_agent=ua)
        elif stype in {"telegram_public", "telegram"}:
            items = parse_feed(url, timeout=timeout, user_agent=ua)
        else:
            warn(f"Unknown source type '{stype}' for {sid}; skipping.")
            record_source_health(sid, "parse_err", 0, f"unknown_source_type:{stype}")
            return []
    except Exception as e:
        status, reason = source_error_status(e)
        warn(f"Source failed {sid} ({stype}): {e}")
        record_source_health(sid, status, 0, reason)
        return []

    rows = []
    for it in items[:max_items]:
        title = clean_text(it.get("title") or "Job item", 140)
        link = (it.get("url") or "").strip()
        desc = clean_text(it.get("desc") or title, 500)
        text = f"{title} {desc}"
        row = {
            "Date": now_date(),
            "Skill Track": track_hint or classify_track(text),
            "Platform": (platform_hint if platform_hint.lower() != "auto" else guess_platform(text, link)),
            "Job Title": title,
            "Job URL": link,
            "Description": desc,
            "Match Score": "",
            "Missing Requirements": "",
            "Tailored Cover Letter": "",
            "Status": "New",
        }
        rows.append(row)
    log(f"Source ok: {sid} ({len(rows)} items)")
    record_source_health(sid, "ok" if rows else "empty", len(rows))
    return rows


def fetch_telegram_channel_batch(
    config: dict | None = None,
    defaults: dict | None = None,
    *,
    cursor_path: Path | None = None,
    sleep_fn=None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Fetch a bounded rotating batch of Tier-1 public Telegram channels."""
    cfg = config if isinstance(config, dict) else load_job_sources_config()
    defaults = defaults if isinstance(defaults, dict) else DEFAULT_JOB_SOURCES["defaults"]
    tc = cfg.get("telegram_channels") if isinstance(cfg.get("telegram_channels"), dict) else {}
    if not tc or not tc.get("enabled", True):
        return [], []
    channels = tc.get("channels") if isinstance(tc.get("channels"), list) else []
    max_per_run = int(tc.get("max_channels_per_run") or 12)
    path = cursor_path or (ROOT / str(tc.get("cursor_file") or TELEGRAM_CHANNEL_CURSOR_DEFAULT))
    cursor_state = load_telegram_cursor(path)
    batch, next_cursor = select_rotating_telegram_channels(
        channels, cursor=cursor_state.get("index", 0), max_channels_per_run=max_per_run
    )
    if not batch:
        return [], []
    try:
        delay = float(tc.get("request_delay_seconds") or 0)
    except Exception:
        delay = 0.0
    jobs: list[dict[str, str]] = []
    handles: list[str] = []
    for idx, ch in enumerate(batch):
        handle = ch["handle"]
        handles.append(handle)
        src = {
            "id": ch.get("id") or f"tg-{handle}",
            "type": "telegram_public",
            "enabled": True,
            "url": ch.get("url") or telegram_channel_url(handle),
            "handle": handle,
            "platform": ch.get("platform") or "Telegram",
            "track_hint": ch.get("track_hint") or "auto",
            "max_items": ch.get("max_items"),
            "timeout_seconds": ch.get("timeout_seconds"),
        }
        try:
            jobs.extend(source_to_rows(src, defaults))
        except Exception as e:
            warn(f"Telegram channel failed {handle}: {e}")
        if delay > 0 and idx < len(batch) - 1:
            (sleep_fn or time.sleep)(delay)
    save_telegram_cursor(path, {
        "index": next_cursor,
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "last_handles": handles,
        "total_unique_channels": len(dedupe_telegram_channels(channels)),
        "max_channels_per_run": max_per_run,
    })
    log(f"Telegram Tier-1 batch: {len(handles)}/{len(dedupe_telegram_channels(channels))} channels (next cursor {next_cursor})")
    return jobs, handles


def _source_domain(url: str) -> str:
    """Extract the root domain from a URL for back-to-back dedup."""
    try:
        parsed = urllib.parse.urlparse(url)
        netloc = (parsed.netloc or "").lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc
    except Exception:
        return ""


def fetch_feed_jobs() -> list[dict[str, str]]:
    """Load from local/example job-sources config; fallback to feeds.txt."""
    global _LAST_SELECTED_DOMAIN
    config = load_job_sources_config()
    defaults = config.get("defaults") if isinstance(config.get("defaults"), dict) else DEFAULT_JOB_SOURCES["defaults"]
    sources = config.get("sources") if isinstance(config.get("sources"), list) else None
    config_path = resolve_job_sources_path()

    jobs: list[dict[str, str]] = []
    if sources is not None and config_path is not None:
        for src in sources:
            if isinstance(src, dict):
                url = (src.get("url") or "").strip()
                domain = _source_domain(url)
                # Skip if same domain as the previously selected one
                if domain and domain == _LAST_SELECTED_DOMAIN:
                    log(f"Skipping same-domain source (back-to-back): {domain}")
                    continue
                _LAST_SELECTED_DOMAIN = domain
                jobs.extend(source_to_rows(src, defaults))
        tg_jobs, _handles = fetch_telegram_channel_batch(config, defaults)
        jobs.extend(tg_jobs)
        save_source_health()
        return jobs

    # legacy fallback
    if not FEEDS_FILE.exists():
        warn(f"Feeds file not found: {FEEDS_FILE}. Skipping feeds.")
        return []
    for raw in FEEDS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        domain = _source_domain(line)
        # Skip if same domain as the previously selected one
        if domain and domain == _LAST_SELECTED_DOMAIN:
            log(f"Skipping same-domain source (back-to-back): {domain}")
            continue
        _LAST_SELECTED_DOMAIN = domain
        jobs.extend(source_to_rows({"id": line, "type": "rss", "enabled": True, "url": line}, defaults))
    return jobs


def existing_dedupe_keys(rows: Iterable[dict[str, str]]) -> set[str]:
    keys: set[str] = set()
    for r in rows:
        url = (r.get("Job URL") or "").strip()
        title = (r.get("Job Title") or "").strip()
        source = (r.get("Platform") or "").strip()
        keys.add(dedupe_key(url, title, source))
        # also add URL-only key for backward compat
        nu = normalize_url(url)
        if nu:
            keys.add("url:" + nu)
    return keys


def _published_and_queued_fingerprints() -> dict[str, set[str]]:
    """Recent publish-ledger + content-queue fingerprints for ingestion dedupe."""
    index: dict[str, set[str]] = {
        "urls": set(),
        "titles": set(),
        "topic_hashes": set(),
        "content_hashes": set(),
    }
    if pl is not None:
        try:
            recent = pl.recent_publish_index(days=pl.PUBLISH_TTL_DAYS)
            for key in index:
                index[key] |= set(recent.get(key, set()))
        except Exception as e:
            warn(f"Could not read publish ledger for dedupe: {e}")
    try:
        for row in read_csv_rows(CONTENT_QUEUE):
            if pl is not None:
                fp = pl.fingerprints(
                    url=row.get("Reference URL") or "",
                    title=row.get("Topic or Certificate") or "",
                    text=row.get("Telegram Text") or "",
                )
            else:
                fp = {
                    "url": normalize_url(row.get("Reference URL") or ""),
                    "normalized_title": normalize_title_key(row.get("Topic or Certificate") or ""),
                    "topic_hash": "",
                    "content_hash": "",
                }
            if fp.get("url"):
                index["urls"].add(fp["url"])
            if fp.get("normalized_title"):
                index["titles"].add(fp["normalized_title"])
            if fp.get("topic_hash"):
                index["topic_hashes"].add(fp["topic_hash"])
            if fp.get("content_hash"):
                index["content_hashes"].add(fp["content_hash"])
    except Exception as e:
        warn(f"Could not read content queue for dedupe: {e}")
    return index


def merge_new_jobs(existing: list[dict[str, str]], incoming: list[dict[str, str]]) -> tuple[list[dict[str, str]], int]:
    seen = existing_dedupe_keys(existing)
    published = _published_and_queued_fingerprints()
    added = 0
    for row in incoming:
        url = normalize_url(row.get("Job URL") or "")
        title = clean_text(row.get("Job Title") or "", 140)
        source = (row.get("Platform") or "").strip()
        key = dedupe_key(url, title, source)
        url_key = f"url:{url}" if url else ""
        if key in seen or (url_key and url_key in seen):
            continue
        # secondary normalized title+source guard
        norm_title = normalize_title_key(title)
        title_key = f"title:{norm_title}|source:{source.lower()}"
        if norm_title and title_key in seen:
            continue
        # Dedupe incoming feed/social items against recent published ledger + content queue.
        if pl is not None:
            fp = pl.fingerprints(url=url, title=title, text="")
        else:
            fp = {
                "url": url,
                "normalized_title": norm_title,
                "topic_hash": "",
                "content_hash": "",
            }
        if fp.get("url") and fp["url"] in published["urls"]:
            continue
        if fp.get("normalized_title") and (
            fp["normalized_title"] in published["titles"]
            or (fp.get("topic_hash") and fp["topic_hash"] in published["topic_hashes"])
        ):
            continue
        if fp.get("content_hash") and fp["content_hash"] in published["content_hashes"]:
            continue
        seen.add(key)
        if url_key:
            seen.add(url_key)
        seen.add(title_key)
        for bucket, value in (
            ("urls", fp.get("url")),
            ("titles", fp.get("normalized_title")),
            ("topic_hashes", fp.get("topic_hash")),
            ("content_hashes", fp.get("content_hash")),
        ):
            if value:
                published[bucket].add(value)
        row["Job URL"] = url or (row.get("Job URL") or "").strip()
        row["Job Title"] = title or (row.get("Job Title") or "(no title)")
        existing.append(row)
        added += 1
    return existing, added


def load_daily_emails() -> list[dict[str, str]]:
    if not DAILY_EMAILS_JSON.exists():
        return []
    try:
        data = json.loads(DAILY_EMAILS_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as e:
        warn(f"Could not read {DAILY_EMAILS_JSON}: {e}. Starting fresh.")
        return []


def save_daily_emails(items: list[dict[str, str]]) -> None:
    DAILY_EMAILS_JSON.parent.mkdir(parents=True, exist_ok=True)
    DAILY_EMAILS_JSON.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    log("Starting fetch")
    reset_source_health()
    config = load_job_sources_config()
    existing = read_csv_rows(JOB_TRACKER)
    # ensure headers exist
    if not existing and not JOB_TRACKER.exists():
        write_csv_rows(JOB_TRACKER, [], JOB_HEADERS)
        existing = []

    imap_jobs, priority = fetch_imap_jobs_and_priority()
    feed_jobs = fetch_feed_jobs()
    raw_new = (imap_jobs + feed_jobs)[:MAX_ITEMS * 2]

    # Hard prefilter before scoring/writing.
    filtered: list[dict[str, str]] = []
    dropped = 0
    for row in raw_new:
        reason = non_job_reason(row, config)
        if reason:
            dropped += 1
            log(f"Dropped non-job ({reason}): {(row.get('Job Title') or '')[:80]}")
            continue
        filtered.append(row)
    if dropped:
        log(f"Prefilter dropped {dropped} non-job item(s) before scoring/writing.")

    # Deduplicate incoming against itself too.
    deduped_incoming: list[dict[str, str]] = []
    seen_local: set[str] = set()
    for row in filtered:
        key = dedupe_key(row.get("Job URL") or "", row.get("Job Title") or "", row.get("Platform") or "")
        if key in seen_local:
            continue
        seen_local.add(key)
        deduped_incoming.append(row)

    merged, added = merge_new_jobs(existing, deduped_incoming)

    # Multi-skill scoring + grounded proposal for NEW real postings (score >= threshold).
    profile_facts = load_profile_facts()
    state_path = ROOT / "data/.telegram_state.json"
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    job_action_map = state.get("job_action_map") if isinstance(state.get("job_action_map"), dict) else {}
    alerted = set(state.get("alerted_jobs", [])) if isinstance(state.get("alerted_jobs"), list) else set()
    overnight_jobs = state.get("overnight_jobs") if isinstance(state.get("overnight_jobs"), list) else []
    overnight_keys = {str(x.get("key") or "") for x in overnight_jobs if isinstance(x, dict)}
    previews_sent = 0
    run_mode = (os.getenv("RUN_MODE") or "").strip().lower()
    quiet_blocked = bool(eat and eat.is_night_mute())
    allow_immediate = os.getenv("ALLOW_IMMEDIATE_JOB_PREVIEWS", "false").strip().lower() in {"1", "true", "yes"}
    defer_previews = (not allow_immediate) or bool(run_mode) or quiet_blocked
    min_score = int(((config.get("scoring") or {}).get("min_score_for_draft")) or MIN_SCORE_FOR_DRAFT)
    for r in merged:
        status = (r.get("Status") or "").strip().lower()
        if status not in {"new", ""}:
            continue
        if (r.get("Status") or "").strip() == "Example":
            continue
        # never score non-jobs that might already be present
        reason = non_job_reason(r, config)
        if reason:
            r["Status"] = "IgnoredNonJob"
            r["Match Score"] = "1"
            r["Missing Requirements"] = f"Non-job/low-signal ({reason})"
            continue
        score, missing, suggested = score_job(r)
        r["Match Score"] = str(score)
        r["Missing Requirements"] = missing or "None"
        suggested_norm = normalize_track(suggested)
        cur_norm = normalize_track(r.get("Skill Track") or "")
        r["Skill Track"] = cur_norm or suggested_norm or "python-automation"
        if score >= min_score:
            # Draft proposal grounded in real profile facts only. Never auto-submit.
            proposal = build_grounded_proposal(r, profile_facts)
            r["Tailored Cover Letter"] = proposal
            r["Status"] = "Drafted"
            key = dedupe_key(r.get("Job URL") or "", r.get("Job Title") or "", r.get("Platform") or "")
            legacy_key = (r.get("Job URL") or "").strip() or f"{(r.get('Platform') or '').strip()}|{(r.get('Job Title') or '').strip()}"
            item_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
            job_action_map[item_id] = {
                "key": key,
                "legacy_key": legacy_key,
                "url": (r.get("Job URL") or "").strip(),
                "title": (r.get("Job Title") or "").strip()[:120],
                "platform": (r.get("Platform") or "").strip()[:60],
                "track": (r.get("Skill Track") or "").strip()[:60],
            }
            if key in alerted or legacy_key in alerted:
                continue
            if defer_previews:
                # Morning/flash pipeline sends its own gated cards; night mute queues for 05:00 EAT.
                if quiet_blocked and key not in overnight_keys:
                    overnight_jobs.append({
                        "key": key,
                        "item_id": item_id,
                        "title": (r.get("Job Title") or "").strip()[:140],
                        "url": (r.get("Job URL") or "").strip(),
                        "platform": (r.get("Platform") or "").strip()[:60],
                        "score": score,
                        "queued_at": datetime.now(timezone.utc).isoformat(),
                    })
                    overnight_keys.add(key)
                continue
            if send_job_preview(r, item_id):
                previews_sent += 1
                alerted.add(key)
                alerted.add(legacy_key)
        else:
            r["Status"] = "Scored"

    # normalize rows to headers
    for r in merged:
        for h in JOB_HEADERS:
            r.setdefault(h, "")
    write_csv_rows(JOB_TRACKER, merged, JOB_HEADERS)
    log(f"Job tracker updated: +{added} new rows (total {len(merged)})")

    # persist job action map for callback handler (approve/skip) and dedupe keys
    state["job_action_map"] = {k: v for k, v in list(job_action_map.items())[-500:]}
    state["alerted_jobs"] = sorted([a for a in alerted if a])[-500:]
    state["overnight_jobs"] = overnight_jobs[-100:]
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log(f"Telegram job action map updated ({len(state['job_action_map'])} ids). Previews sent: {previews_sent}")
    except Exception as e:
        warn(f"Could not write {state_path}: {e}")

    existing_emails = load_daily_emails()
    # dedupe by subject+from+snippet
    seen = {((e.get('from',''), e.get('subject',''), e.get('snippet',''))) for e in existing_emails}
    new_priority = []
    dropped_noise = 0
    bucket_counts = {b: 0 for b in GMAIL_BUCKETS}
    for p in priority:
        enriched = enrich_gmail_item(p)
        bucket = enriched["bucket"]
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        if bucket == "NOISE_DROP":
            dropped_noise += 1
            continue
        key = (enriched.get('from',''), enriched.get('subject',''), enriched.get('snippet',''))
        if key in seen:
            continue
        seen.add(key)
        new_priority.append(enriched)
    combined = (existing_emails + new_priority)[-MAX_ITEMS:]
    save_daily_emails(combined)
    log(f"Daily emails updated: +{len(new_priority)} (total {len(combined)}) | buckets={bucket_counts} noise_dropped={dropped_noise}")

    save_source_health()
    log("Done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
