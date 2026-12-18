#!/usr/bin/env python3
"""Draft Pending content rows without an LLM."""
from __future__ import annotations

import csv
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
HEADERS = [
    "Date", "Skill Track", "Topic or Certificate", "Reference URL",
    "LinkedIn Draft", "IG_TikTok Caption", "Telegram Text",
    "Buffer Status", "Status",
]


def main() -> int:
    if not QUEUE.exists():
        print("[content-fallback] no content queue")
        return 0
    with QUEUE.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    changed = 0
    for row in rows:
        if (row.get("Status") or "").strip().lower() != "pending":
            continue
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
        if not (row.get("IG_TikTok Caption") or "").strip():
            row["IG_TikTok Caption"] = f"{topic}. Small steps, real progress.{link} #buildinpublic"
        if not (row.get("Telegram Text") or "").strip():
            row["Telegram Text"] = f"Update ({track}): {topic}. Practical lesson plus next step.{link}"
        row["Status"] = "Drafted"
        row["Buffer Status"] = row.get("Buffer Status") or "NotQueued"
        changed += 1
    if changed:
        with QUEUE.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=HEADERS, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({h: (row.get(h) or "") for h in HEADERS})
    print(f"[content-fallback] drafted_rows={changed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
