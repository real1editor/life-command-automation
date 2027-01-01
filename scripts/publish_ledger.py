#!/usr/bin/env python3
"""Closed-loop publish ledger (Milestone 4).

Appends structured outcome records to ``data/publish-ledger.jsonl``:
  - ``publish``  : a post/delivery was created/sent successfully
  - ``skip``     : an item was intentionally not dispatched (dedupe, cap, empty)
  - ``block``    : a dispatch was refused/blocked (safety gate, API failure, routing guard)
  - ``command``  : a bot command OS command was parsed/dispatched/rejected

Every record is one JSON object per line (JSONL) with a stable schema:

  {"ts": <iso-8601 UTC>, "type": <publish|skip|block|command>,
   "source": <module that recorded it>, "subject": <id>, "status": <ok|error|skipped|blocked>, "detail": <optional>}

The ledger is append-only and never overwrites existing Buffer drafts/state.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
_default_ledger = ROOT / "data" / "publish-ledger.jsonl"
# data/publish-ledger.jsonl by default; PUBLISH_LEDGER_FILE overrides (tests).
LEDGER_FILE = Path(os.getenv("PUBLISH_LEDGER_FILE") or _default_ledger)

# Alias for callers that prefer the explicit name.
PUBLISH_LEDGER_FILE = LEDGER_FILE

# Outcome kinds
PUBLISH = "publish"
SKIP = "skip"
BLOCK = "block"
COMMAND = "command"

# Status values
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_SKIPPED = "skipped"
STATUS_BLOCKED = "blocked"

# Published items are suppressed for 30 days across runs.
PUBLISH_TTL_DAYS = 30
PUBLIC_CHANNEL_ALIASES = {
    "@as_hakimo",
    "as_hakimo",
    "-1006031780707",
    "telegram_ai_post",
    "telegram_public",
    "public_channel",
}


def normalize_url(url: str) -> str:
    """Canonical URL used for publish dedupe (mirrors fetch_inputs.normalize_url)."""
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
        drop_exact = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"}
        kept = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            low = key.lower()
            if low in drop_exact or low.startswith("utm_"):
                continue
            kept.append((key, value))
        query = urlencode(sorted(kept))
        return urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        cleaned = re.sub(r"#.*$", "", raw)
        cleaned = re.sub(r"[?&](utm_[^=]+=[^&]+&?)+", "", cleaned)
        return cleaned.rstrip("/")


def normalize_title(title: str) -> str:
    """Normalize a topic/title for cross-run duplicate matching."""
    text = (title or "").strip().lower()
    text = re.sub(r"[^a-z0-9\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def topic_hash(title: str) -> str:
    norm = normalize_title(title)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def content_hash_for(title: str = "", text: str = "", url: str = "") -> str:
    raw = f"{normalize_title(title)}|{(text or '').strip()}|{normalize_url(url)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fingerprints(url: str = "", title: str = "", text: str = "") -> dict[str, str]:
    """Return canonical URL, normalized title, topic hash, and content hash."""
    canon_url = normalize_url(url)
    norm_title = normalize_title(title)
    return {
        "url": canon_url,
        "canonical_url": canon_url,
        "normalized_title": norm_title,
        "topic_hash": topic_hash(norm_title),
        "content_hash": content_hash_for(title=title, text=text, url=url),
    }


def _parse_ts(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _channel_matches(entry: dict, channel: str | None) -> bool:
    if not channel:
        return True
    requested = str(channel).strip().lower()
    recorded = str(
        entry.get("channel") or entry.get("handle") or entry.get("platform") or ""
    ).strip().lower()
    if not recorded or recorded == requested:
        return True
    if requested in PUBLIC_CHANNEL_ALIASES:
        return recorded in PUBLIC_CHANNEL_ALIASES
    return False


def _enrich_extra(extra: dict) -> dict:
    enriched = dict(extra)
    raw_url = enriched.get("url") or enriched.get("reference_url") or enriched.get("canonical_url") or ""
    canon_url = normalize_url(str(raw_url)) if raw_url else ""
    if canon_url:
        enriched["url"] = canon_url
        enriched["canonical_url"] = canon_url
    raw_title = (
        enriched.get("title")
        or enriched.get("topic")
        or enriched.get("normalized_title")
        or ""
    )
    norm_title = normalize_title(str(raw_title)) if raw_title else ""
    if norm_title:
        enriched.setdefault("title", str(raw_title))
        enriched["normalized_title"] = norm_title
        enriched["topic_hash"] = enriched.get("topic_hash") or topic_hash(norm_title)
    elif not enriched.get("topic_hash") and enriched.get("normalized_title"):
        enriched["topic_hash"] = topic_hash(str(enriched["normalized_title"]))
    text = enriched.pop("text", None)
    if text is None:
        text = enriched.pop("content", None)
    if not enriched.get("content_hash") and (canon_url or norm_title or text):
        enriched["content_hash"] = content_hash_for(
            title=str(raw_title or ""), text=str(text or ""), url=str(raw_url or "")
        )
    return enriched


def _channel_strict_match(entry: dict, channel: str | None) -> bool:
    """Strict channel match for pacing (ignores unrelated/untagged publishes)."""
    if not channel:
        return True
    requested = str(channel).strip().lower()
    recorded = str(
        entry.get("channel") or entry.get("handle") or entry.get("platform") or ""
    ).strip().lower()
    if not recorded:
        return False
    if requested in PUBLIC_CHANNEL_ALIASES:
        return recorded in PUBLIC_CHANNEL_ALIASES
    return recorded == requested


def last_publish_at(
    channel: str | None = None,
    *,
    now: datetime | None = None,
) -> datetime | None:
    """Return the most recent successful publish timestamp (UTC) for a channel."""
    latest: datetime | None = None
    for entry in read_ledger():
        if str(entry.get("type") or "").lower() != PUBLISH:
            continue
        status = str(entry.get("status") or "").lower()
        if status and status not in {"ok", "success"}:
            continue
        if not _channel_strict_match(entry, channel):
            continue
        ts = _parse_ts(entry.get("ts"))
        if ts is None:
            continue
        if now is not None:
            now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
            if ts > now_utc.astimezone(timezone.utc):
                # Ignore future-dated records when an explicit clock is supplied.
                continue
        if latest is None or ts > latest:
            latest = ts
    return latest


def recent_publish_index(
    days: int = PUBLISH_TTL_DAYS,
    now: datetime | None = None,
    channel: str | None = None,
) -> dict[str, set[str]]:
    """Return fingerprints published successfully within the TTL window."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now.astimezone(timezone.utc) - timedelta(days=max(0, int(days)))
    index: dict[str, set[str]] = {
        "urls": set(),
        "titles": set(),
        "topic_hashes": set(),
        "content_hashes": set(),
        "subjects": set(),
    }
    for entry in read_ledger():
        if str(entry.get("type") or "").lower() != PUBLISH:
            continue
        status = str(entry.get("status") or "").lower()
        if status and status not in {"ok", "success"}:
            continue
        ts = _parse_ts(entry.get("ts"))
        if ts is not None and ts < cutoff:
            continue
        if not _channel_matches(entry, channel):
            continue
        for key in ("canonical_url", "url", "reference_url"):
            cu = normalize_url(str(entry.get(key) or ""))
            if cu:
                index["urls"].add(cu)
        norm_title = normalize_title(
            str(entry.get("normalized_title") or entry.get("title") or entry.get("topic") or "")
        )
        if norm_title:
            index["titles"].add(norm_title)
            index["topic_hashes"].add(topic_hash(norm_title))
        th = str(entry.get("topic_hash") or "").strip()
        if th:
            index["topic_hashes"].add(th)
        ch = str(entry.get("content_hash") or "").strip()
        if ch:
            index["content_hashes"].add(ch)
        subject = str(entry.get("subject") or "").strip()
        if subject:
            index["subjects"].add(subject)
    return index


def is_recently_published(
    *,
    url: str = "",
    title: str = "",
    content_hash: str = "",
    topic_hash: str = "",
    channel: str | None = None,
    days: int = PUBLISH_TTL_DAYS,
    now: datetime | None = None,
) -> bool:
    """True when URL/title-topic-hash/content-hash was published within TTL."""
    index = recent_publish_index(days=days, now=now, channel=channel)
    canon_url = normalize_url(url)
    norm_title = normalize_title(title)
    th = topic_hash or (globals()["topic_hash"](norm_title) if norm_title else "")
    return bool(
        (canon_url and canon_url in index["urls"])
        or (norm_title and norm_title in index["titles"])
        or (th and th in index["topic_hashes"])
        or (content_hash and content_hash in index["content_hashes"])
    )


def ledger_path() -> Path:
    """Return the ledger file path (PUBLISH_LEDGER_FILE override or default)."""
    override = os.getenv("PUBLISH_LEDGER_FILE")
    if override:
        return Path(override)
    return _default_ledger


def record_outcome(kind: str, source: str, subject: str, status: str, detail: str | None = None, **extra) -> dict:
    """Append one structured outcome record to the ledger."""
    entry: dict = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": kind,
        "source": source,
        "subject": subject,
        "status": status,
        "detail": detail,
    }
    for key, value in _enrich_extra(extra).items():
        entry[key] = value
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def record_publish(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(PUBLISH, source, subject, STATUS_OK, detail, **extra)


def record_skip(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(SKIP, source, subject, STATUS_SKIPPED, detail, **extra)


def record_block(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(BLOCK, source, subject, STATUS_BLOCKED, detail, **extra)


def record_command(subject: str, status: str = STATUS_OK, detail: str | None = None, source: str = "bot_command_os", **extra) -> dict:
    return record_outcome(COMMAND, source, subject, status, detail, **extra)


def read_ledger() -> list[dict]:
    """Read all ledger records (missing file -> empty list)."""
    path = ledger_path()
    if not path.exists():
        return []
    entries: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def summarize_ledger() -> dict:
    """Return counts per type/status for the dead-letter summary."""
    summary: dict = {"total": 0, "by_type": {}, "by_status": {}}
    for entry in read_ledger():
        summary["total"] += 1
        t = str(entry.get("type") or "unknown")
        s = str(entry.get("status") or "unknown")
        summary["by_type"][t] = summary["by_type"].get(t, 0) + 1
        summary["by_status"][s] = summary["by_status"].get(s, 0) + 1
    return summary
