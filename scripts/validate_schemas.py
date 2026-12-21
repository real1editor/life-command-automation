#!/usr/bin/env python3
"""Validate backward-compatible CSV/Markdown schemas (stdlib only)."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {
    "data/job-tracker.csv": ["Date", "Skill Track", "Platform", "Job Title", "Job URL", "Description", "Match Score", "Missing Requirements", "Tailored Cover Letter", "Status"],
    "data/content-queue.csv": [
        "Date", "Skill Track", "Topic or Certificate", "Reference URL",
        "LinkedIn Draft", "IG_TikTok Caption", "TikTok Caption", "Instagram Caption",
        "Telegram Text",
        "YouTube Shorts Hook", "YouTube Shorts Outline",
        "YouTube Long-Form Hook", "YouTube Long-Form Outline",
        "Buffer Status", "Status",
    ],
    "data/activity-log.csv": ["Date", "Area_or_Track", "Planned_Task", "Actual_Outcome", "Status (Done/Partial/Dropped/Missed)", "Energy_or_Focus_Note", "Next_Step"],
}
FOCUS_SECTIONS = ["# Focus Check-in", "## #1 Priority", "## Next 5-minute step"]


def check_csv(path: Path, required: list[str]) -> list[str]:
    if not path.exists():
        return []
    errors = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f), [])
    missing = [h for h in required if h not in header]
    if missing:
        errors.append(f"{path}: missing headers {missing}")
    return errors


def main() -> int:
    errors: list[str] = []
    for rel, required in SCHEMAS.items():
        errors.extend(check_csv(ROOT / rel, required))
    for p in sorted((ROOT / "reports").glob("focus-*.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        for section in FOCUS_SECTIONS:
            if section not in text:
                errors.append(f"{p}: missing section {section!r}")
    memory = ROOT / "memory/lessons-learned.md"
    if memory.exists():
        text = memory.read_text(encoding="utf-8", errors="replace")
        if "<!-- WEEKLY_RETRO:START -->" not in text or "<!-- WEEKLY_RETRO:END -->" not in text:
            errors.append("memory/lessons-learned.md: missing weekly retro markers")
    cc = ROOT / "reports/command-center.md"
    if cc.exists():
        text = cc.read_text(encoding="utf-8", errors="replace")
        if "<!-- COMMAND_CENTER:START -->" not in text or "<!-- COMMAND_CENTER:END -->" not in text:
            errors.append("reports/command-center.md: missing command center markers")
    if errors:
        for e in errors:
            print(f"SCHEMA FAIL {e}", file=sys.stderr)
        return 1
    print("SCHEMA OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
