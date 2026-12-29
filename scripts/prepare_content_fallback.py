#!/usr/bin/env python3
"""Draft Pending content rows without an LLM.

Privacy wall: this script only reads/writes data/content-queue.csv. It NEVER reads
private email digests, job-tracker data, activity logs, reports, calendars,
schedule/focus state, or other personal state. Public drafts are formatted from
the queued external tech topic/track/reference with full platform coverage
(LinkedIn, TikTok, Instagram, Telegram, YouTube Shorts, YouTube Long-Form).

Deterministic fallback drafts are ready for HQ preview (Status=Ready).
Buffer failures or draft-only mode do not prevent these rows from being previewed:
if every row was already drafted in Buffer, the newest grounded row is promoted to
Ready for HQ review (Buffer Status keeps its post IDs so Buffer will not duplicate).
"""
from __future__ import annotations

import csv
import os
from pathlib import Path

import content_safety as safety
import social_draft_studio as sds
from content_safety import format_for_channel

try:
    from . import platform_routing as routing
except ImportError:
    import platform_routing as routing

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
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


def __getattr__(name: str):
    return getattr(routing, name)


def ensure_draft_fields(row: dict[str, str]) -> bool:
    """Fill any missing platform drafts with distinct, domain-authentic copy."""
    changed = False
    topic = (row.get("Topic or Certificate") or "Project update").strip()
    # Reject placeholder/empty topics so they never propagate to social posts.
    try:
        safety.reject_placeholder_topic(topic)
    except ValueError:
        # Replace with a grounded seed topic based on the skill track.
        topic = _seed_topic_from_track((row.get("Skill Track") or "general").strip())
    track = (row.get("Skill Track") or "general").strip()
    ref = (row.get("Reference URL") or "").strip()
    base = sds.draft_from_signal({"kind": "feed", "text": topic, "url": ref}, track, "", ref)
    dest_map = {
        "LinkedIn Draft": "linkedin",
        "X Draft": "x",
        "Threads Draft": "threads",
        "IG_TikTok Caption": "tiktok",
        "TikTok Caption": "tiktok",
        "Instagram Caption": "instagram",
        "Facebook Caption": "facebook",
        "Telegram Text": "telegram_ai_post",
        "YouTube Shorts Hook": "youtube_shorts",
        "YouTube Shorts Outline": "youtube_shorts",
        "YouTube Long-Form Hook": "youtube_long",
        "YouTube Long-Form Outline": "youtube_long",
    }
    for field, value in base.items():
        if not (row.get(field) or "").strip():
            row[field] = value
            changed = True
    # Sanitize and format every draft field before queue insertion.
    for field, dest in dest_map.items():
        existing = (row.get(field) or "").strip()
        if existing:
            try:
                clean = safety.sanitize_post_text(existing, reject_code=True)
            except ValueError:
                clean = base.get(field, "")
                changed = True
            profile = routing.platform_format_channel(dest, "buffer_draft")
            clean = format_for_channel(clean, profile)
            if clean != existing:
                row[field] = clean
                changed = True
    if safety.is_code_blob(topic):
        angle = sds.domain_angle(track, topic)
        row["Topic or Certificate"] = f"{topic[:60]} ({angle['domain']})"
        changed = True
    return changed


def _seed_topic_from_track(track: str) -> str:
    """Return a grounded seed topic for a given skill track when the original topic is a placeholder."""
    seeds = {
        "ai-ml-data": "AI/ML evaluation: write a small eval set and check failure modes",
        "fullstack-web": "full-stack web delivery: ship the smallest routed change behind one build-and-smoke check",
        "python-automation": "Python automation: key every step by stable state, then test replay after partial failure",
        "qa-testing": "QA and reliability engineering: reproduce a minimal failure case with expected vs actual",
        "experience-sharing": "skill & workflow experience sharing: share a reproducible skill pattern from your setup",
        # Non-private skill & workflow experience sharing tracks.
        "ece-computer-systems": "ECE & computer systems: share a hardware/systems architecture lesson from your work",
        "ai-ml-agentic": "AI/ML & agentic workflows: share an agentic workflow pattern or tool you've built",
        "full-stack-automation": "Full-Stack & automation: share a full-stack delivery takeaway or automation script",
        "freelance-gig": "Freelance/Gig & practical tech opportunities: share a freelance lesson or gig insight",
        "workflow-experience": "Skill & workflow experience sharing: share a practical workflow that helped you",
    }
    track_lower = track.lower().strip()
    if track_lower in seeds:
        return seeds[track_lower]
    # Default grounded seed for any unknown track.
    return "independent skill & workflow narrative: share a practical lesson from your setup"


def main() -> int:
    if not QUEUE.exists():
        print("[content-fallback] no content queue")
        return 0
    with QUEUE.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        fieldnames = list(reader.fieldnames or [])
    for h in HEADERS:
        if h not in fieldnames:
            fieldnames.append(h)
    changed = 0
    for row in rows:
        if (row.get("Status") or "").strip().lower() != "pending":
            continue
        ensure_draft_fields(row)
        row["Status"] = "Ready"
        bs = (row.get("Buffer Status") or "").strip()
        if not bs or bs.lower() == "notqueued":
            row["Buffer Status"] = "NotQueued"
        changed += 1

    # If OpenCode produced no Ready row and there was no Pending row (for example
    # Buffer is in draft-only mode and moved everything to DraftedInBuffer, or the
    # drafts were only Status=Drafted), promote the newest grounded row so HQ always
    # has at least one Ready card to review. Buffer Status is preserved.
    if changed == 0:
        has_ready = any(
            (r.get("Status") or "").strip().lower() in {"ready", "approved"}
            and (
                (r.get("Telegram Text") or "").strip()
                or (r.get("IG_TikTok Caption") or "").strip()
                or (r.get("YouTube Shorts Hook") or "").strip()
            )
            for r in rows
        )
        if not has_ready:
            candidates = [
                (idx, r)
                for idx, r in enumerate(rows)
                if (r.get("Status") or "").strip().lower() in {"drafted", "draftedinbuffer"}
                and (r.get("Topic or Certificate") or "").strip().lower() != "example"
            ]
            if candidates:
                candidates.sort(
                    key=lambda pair: ((pair[1].get("Date") or "").strip(), pair[0]),
                    reverse=True,
                )
                newest = candidates[0][1]
                ensure_draft_fields(newest)
                newest["Status"] = "Ready"
                bs = (newest.get("Buffer Status") or "").strip()
                if not bs or bs.lower() == "notqueued":
                    newest["Buffer Status"] = "NotQueued"
                changed += 1
    if changed:
        with QUEUE.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({h: (row.get(h) or "") for h in fieldnames})
    print(f"[content-fallback] ready_rows={changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
