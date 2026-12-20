#!/usr/bin/env python3
"""Trend-aware social draft studio (Batch 3, draft-only).

Grounds drafts in:
  - niche RSS/Atom feeds from data/social-channels.json
  - latest reports/*.md (focus check-ins / weekly reviews)
  - data/activity-log.csv (recent Done/Partial work)

Writes grounded drafts to data/content-queue.csv with Status=Drafted.
NEVER publishes. HQ preview is sent separately via send_telegram.py --mode content.

Env:
  SOCIAL_CHANNELS_FILE (default: data/social-channels.json)
  CONTENT_QUEUE        (default: data/content-queue.csv)
  REPORTS_DIR          (default: reports)
  MAX_POSTS_PER_RUN    (default: 1; from config defaults if absent)
"""
from __future__ import annotations

import csv
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOCIAL_CHANNELS_FILE = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
REPORTS_DIR = ROOT / os.getenv("REPORTS_DIR", "reports")

HEADERS = [
    "Date", "Skill Track", "Topic or Certificate", "Reference URL",
    "LinkedIn Draft", "IG_TikTok Caption", "Telegram Text",
    "Buffer Status", "Status",
]

CONTENT_HEADERS = HEADERS


def log(msg: str) -> None:
    print(f"[social-studio] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[social-studio][WARN] {msg}", flush=True)


def now_date() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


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


def clean(s: str, limit: int = 300) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


ATOM_NS = "{http://www.w3.org/2005/Atom}"


def _feed_entries(root: ET.Element) -> list[ET.Element]:
    """Return RSS <item> or Atom <entry> elements (release feeds are usually Atom)."""
    items = root.findall(".//item")
    if items:
        return items
    entries = root.findall(f".//{ATOM_NS}entry") or root.findall(".//entry")
    return entries


def _entry_title(entry: ET.Element) -> str:
    return clean(entry.findtext("title") or entry.findtext(f"{ATOM_NS}title") or "", 180)


def _entry_link(entry: ET.Element) -> str:
    link = (entry.findtext("link") or "").strip()
    if link:
        return link
    for node in entry.findall(f"{ATOM_NS}link") or entry.findall("link"):
        href = (node.get("href") or "").strip()
        if href:
            return href
    return ""


def read_feed_signals(feeds: list[str], timeout: int = 12) -> list[dict[str, str]]:
    signals: list[dict[str, str]] = []
    for url in feeds[:8]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (life-agent)"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            root = ET.fromstring(raw)
            for item in _feed_entries(root)[:5]:
                title = _entry_title(item)
                link = _entry_link(item)
                if title:
                    signals.append({"kind": "feed", "text": title, "url": link})
        except Exception as e:
            warn(f"Feed unavailable {url}: {e}")
    return signals


def read_report_signals(limit: int = 3, reports_dir: str | None = None) -> list[dict[str, str]]:
    base = REPORTS_DIR
    if reports_dir:
        p = Path(reports_dir)
        base = p if p.is_absolute() else (ROOT / p)
    if not base.exists():
        return []
    files = sorted(base.glob("*.md"), reverse=True)[:limit]
    out: list[dict[str, str]] = []
    for p in files:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip().lstrip("-* ").strip()
            if s and not s.startswith("#") and len(s) >= 16:
                out.append({"kind": "report", "text": clean(s, 180), "url": ""})
                if len(out) >= 12:
                    return out
    return out


def read_activity_signals(path: str = "data/activity-log.csv", limit: int = 5) -> list[dict[str, str]]:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return []
    out: list[dict[str, str]] = []
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # Most recent work first: the log is append-only, so reading forward would
    # ground drafts in the oldest rows.
    rows.sort(key=lambda r: (r.get("Date") or "").strip(), reverse=True)
    for row in rows:
        status = (row.get("Status (Done/Partial/Dropped/Missed)") or "").strip().lower()
        if status not in {"done", "partial"}:
            continue
        task = clean(row.get("Planned_Task") or "", 140)
        outcome = clean(row.get("Actual_Outcome") or "", 140)
        if task:
            out.append({"kind": "activity", "text": f"{task}: {outcome}".strip(": "), "url": ""})
            if len(out) >= limit:
                break
    return out


def pick_topic(signals: list[dict[str, str]], keywords: list[str]) -> dict[str, str]:
    """Pick a grounded signal that overlaps niche keywords; prefer activity/report over feed."""
    order = {"activity": 0, "report": 1, "feed": 2}
    ranked = sorted(signals, key=lambda s: order.get(s.get("kind", "feed"), 3))
    kw = [k.lower() for k in keywords]
    for s in ranked:
        text = s["text"].lower()
        if any(k in text for k in kw):
            return s
    return ranked[0] if ranked else {"kind": "none", "text": "small shipped step", "url": ""}


def draft_from_signal(signal: dict[str, str], track: str, tone: str, ref: str) -> dict[str, str]:
    topic = clean(signal.get("text") or "small shipped step", 180)
    source = signal.get("kind", "work log")
    link = ref or (signal.get("url") or "")
    link_line = f" Reference: {link}" if link else ""
    li = (
        f"Small, real progress on {topic}. This came from my {source}, not a recycled trend. "
        "I kept the scope tight, wrote down what I tested, and left a clear next step so the work "
        "can be reviewed instead of just announced. If you build in this area, what would you check "
        "first before shipping? #BuildInPublic #Automation" + link_line
    )
    ig = f"{topic}. Real work, small steps. #buildinpublic" + link_line
    tg = f"Update ({track}): {topic}. Grounded in {source}; next step is a small tested milestone." + link_line
    return {
        "LinkedIn Draft": li.strip(),
        "IG_TikTok Caption": ig.strip(),
        "Telegram Text": tg.strip(),
    }


def main() -> int:
    cfg = load_config()
    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    if not defaults.get("draft_only", True) or not defaults.get("never_auto_publish", True):
        warn("Config requests publishing; Batch 2 is draft-only. Forcing draft-only.")
    niche = cfg.get("niche") if isinstance(cfg.get("niche"), dict) else {}
    keywords = [str(k) for k in (niche.get("keywords") or [])]
    tone = str(niche.get("tone") or "practical, honest, builder-focused")
    sources = cfg.get("sources") if isinstance(cfg.get("sources"), dict) else {}
    feeds = [str(u) for u in (sources.get("niche_feeds") or [])]
    # Curated release/trend feeds (Atom: GitHub releases, project changelogs) add
    # current niche signal without drowning out real build proof.
    feeds += [str(u) for u in (sources.get("release_feeds") or [])]
    activity_path = str(sources.get("activity_log") or "data/activity-log.csv")

    signals = read_feed_signals(feeds)
    signals += read_report_signals(reports_dir=str(sources.get("reports_dir") or "") or None)
    signals += read_activity_signals(activity_path)
    if not signals:
        log("No grounded signals found; nothing drafted.")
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
            chosen = (signal, topic)
            break
        if chosen is None:
            break
        signal, topic = chosen
        ref = signal.get("url") or ""
        drafts = draft_from_signal(signal, track, tone, ref)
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


if __name__ == "__main__":
    raise SystemExit(main())
