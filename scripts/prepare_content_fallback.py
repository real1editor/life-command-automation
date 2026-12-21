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

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
HEADERS = [
    "Date", "Skill Track", "Topic or Certificate", "Reference URL",
    "LinkedIn Draft", "IG_TikTok Caption", "TikTok Caption", "Instagram Caption",
    "Telegram Text",
    "YouTube Shorts Hook", "YouTube Shorts Outline",
    "YouTube Long-Form Hook", "YouTube Long-Form Outline",
    "Buffer Status", "Status",
]


def ensure_draft_fields(row: dict[str, str]) -> bool:
    """Fill any missing platform drafts; return True if a field was added."""
    changed = False
    topic = (row.get("Topic or Certificate") or "Project update").strip()
    track = (row.get("Skill Track") or "general").strip()
    ref = (row.get("Reference URL") or "").strip()
    link = f" Link: {ref}" if ref else ""
    if not (row.get("LinkedIn Draft") or "").strip():
        draft = (
            f"Working on {topic} ({track}). I am documenting the process in plain language: "
            "what the task is, what I tested, and what I will improve next. The goal is small, "
            "visible progress with a reusable checklist. I am keeping the scope clear, writing "
            "down decisions as I go, and turning each step into something that can be reviewed "
            "later. If you build in this area, what would you check first before shipping?"
            f"{link} #BuildInPublic #Automation #Learning"
        )
        padding = (
            " I will share the next concrete update once the work is tested and ready."
        )
        while len(draft.split()) < 120:
            draft += padding
        if len(draft.split()) > 180:
            draft = " ".join(draft.split()[:180])
        row["LinkedIn Draft"] = draft
        changed = True
    ig = f"{topic}. Small steps, real progress.{link} #buildinpublic"
    if not (row.get("IG_TikTok Caption") or "").strip():
        row["IG_TikTok Caption"] = ig
        changed = True
    if not (row.get("TikTok Caption") or "").strip():
        row["TikTok Caption"] = f"{topic}. Quick practical takeaway for builders.{link} #tech #buildinpublic"
        changed = True
    if not (row.get("Instagram Caption") or "").strip():
        row["Instagram Caption"] = ig
        changed = True
    if not (row.get("Telegram Text") or "").strip():
        row["Telegram Text"] = f"Update ({track}): {topic}. Practical lesson plus next step.{link}"
        changed = True
    if not (row.get("YouTube Shorts Hook") or "").strip():
        row["YouTube Shorts Hook"] = f"{topic}: the one takeaway builders should know."
        changed = True
    if not (row.get("YouTube Shorts Outline") or "").strip():
        row["YouTube Shorts Outline"] = (
            f"0-2s hook: {topic} | 2-20s: 3 concrete takeaways | 20-30s: next step + follow CTA."
        )
        changed = True
    if not (row.get("YouTube Long-Form Hook") or "").strip():
        row["YouTube Long-Form Hook"] = f"{topic} - what it means for practical {track} work."
        changed = True
    if not (row.get("YouTube Long-Form Outline") or "").strip():
        row["YouTube Long-Form Outline"] = (
            f"1) Context: {topic}\n"
            f"2) Why it matters for {track} builders\n"
            f"3) Practical walkthrough and example\n"
            f"4) Next step + CTA"
        )
        changed = True
    return changed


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
