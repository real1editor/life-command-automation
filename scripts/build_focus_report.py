#!/usr/bin/env python3
"""Write a small ADHD-friendly focus report from local state (no LLM required).

This is a deterministic fallback/helper used by workflows and for local checks.
The LLM agents can produce richer reports; this ensures there's always a useful output.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACT = ROOT / "data/activity-log.csv"
GOALS = ROOT / "LIFE_GOALS.md"
JOBS = ROOT / "data/job-tracker.csv"
CONTENT = ROOT / "data/content-queue.csv"
REPORTS = ROOT / "reports"


def read_csv(path: Path):
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    REPORTS.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    act = read_csv(ACT)
    jobs = read_csv(JOBS)
    content = read_csv(CONTENT)

    recent = [r for r in act if (r.get("Status (Done/Partial/Dropped/Missed)") or "") not in {"", "Example"}][-10:]
    counts = Counter((r.get("Status (Done/Partial/Dropped/Missed)") or "").strip() for r in recent)
    done = [r for r in recent if (r.get("Status (Done/Partial/Dropped/Missed)") or "").strip() == "Done"]
    missed = [r for r in recent if (r.get("Status (Done/Partial/Dropped/Missed)") or "").strip() in {"Missed", "Partial"}]

    new_jobs = [r for r in jobs if (r.get("Status") or "").strip() == "New"]
    drafted = [r for r in jobs if (r.get("Status") or "").strip() == "Drafted"]
    pending_content = [r for r in content if (r.get("Status") or "").strip() == "Pending"]

    # pick 1 primary action
    primary = "Open LIFE_GOALS.md and pick the ONE Priority 1 task, then do the smallest 25-minute step."
    if new_jobs:
        primary = f"Review {len(new_jobs)} new job(s) in data/job-tracker.csv and run job-scout pipeline (score + draft only >=7)."
    elif pending_content:
        primary = f"Process {len(pending_content)} pending content item(s): generate drafts, QA, then queue/post."
    elif missed:
        t = missed[-1]
        primary = f"Resume: {t.get('Planned_Task','(task)')} ({t.get('Area_or_Track','')}) - do the next 5-minute step."

    lines = []
    lines.append(f"# Focus Check-in ({today})")
    lines.append("")
    lines.append("## #1 Priority (25 min max)")
    lines.append(f"- {primary}")
    lines.append("")
    lines.append("## Tiny backups (max 2)")
    lines.append("- If blocked: update `data/activity-log.csv` with what happened (2 minutes).")
    lines.append("- If energy is low: do a 5-minute starter only (open file, write 3 bullets).")
    lines.append("")
    lines.append("## Strengths (keep)")
    if done:
        for r in done[-3:]:
            lines.append(f"- {r.get('Area_or_Track','')}: {r.get('Planned_Task','')} -> {r.get('Actual_Outcome','')}")
    else:
        lines.append("- No recent Done entries logged yet. Use the log to build momentum.")
    lines.append("")
    lines.append("## Weaknesses / drop-offs")
    if missed:
        for r in missed[-3:]:
            lines.append(f"- {r.get('Area_or_Track','')}: {r.get('Planned_Task','')} ({r.get('Status (Done/Partial/Dropped/Missed)','')}) - note: {r.get('Energy_or_Focus_Note','')}")
    else:
        lines.append("- No recent misses logged. Keep the scope small.")
    lines.append("")
    lines.append("## Keep / Stop / Do Better")
    lines.append("- Keep: one main task + small shipped proof.")
    lines.append("- Stop: starting multiple tracks at once.")
    lines.append("- Do better: define the next physical step before switching tasks.")
    lines.append("")
    lines.append("## System status")
    lines.append(f"- New jobs: {len(new_jobs)} | Drafted jobs: {len(drafted)} | Pending content: {len(pending_content)}")
    lines.append(f"- Recent activity counts: {dict(counts)}")
    lines.append("")
    lines.append("## Next 5-minute step")
    lines.append("- Set a 25-minute timer and do only the first tiny step of #1 Priority.")

    out = REPORTS / f"focus-{today}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
