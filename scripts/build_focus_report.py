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
LESSONS = ROOT / "memory/lessons-learned.md"


def read_csv(path: Path):
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_lessons_hint(path: Path = LESSONS, limit: int = 6) -> list[str]:
    """Read compact actionable hints from lessons-learned.md (optional)."""
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    hints: list[str] = []
    in_monday = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.lower().startswith("### monday adjustments"):
            in_monday = True
            continue
        if in_monday and line.startswith("### "):
            break
        if in_monday and line.startswith("- "):
            hint = line[2:].strip()
            hint = hint.replace("**Life Commander:**", "Life Commander:").replace("**Job Scout:**", "Job Scout:").replace("**Social:**", "Social:")
            if hint and hint not in {"Life Commander:", "Job Scout:", "Social:"}:
                hints.append(hint[:180])
        elif in_monday and line.startswith("  - "):
            hint = line[4:].strip()
            if hint:
                hints.append(hint[:180])
        if len(hints) >= limit:
            break
    # fallback: top non-header bullets from weekly retro block
    if not hints:
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("- ") and not line.startswith("- Generated:"):
                hints.append(line[2:].strip()[:180])
            if len(hints) >= limit:
                break
    return hints[:limit]


def reconcile_queue_counts(content_rows, job_rows) -> dict[str, int]:
    """Compute authoritative system-status counts from actual queue CSV rows.

    Example/seed rows are excluded so the focus summary never reports phantom
    pending content or drafted jobs. Every status is matched case-insensitively.
    """
    def _status(row: dict) -> str:
        return (row.get("Status") or "").strip().lower()

    def _real(rows) -> list[dict]:
        return [r for r in rows if isinstance(r, dict) and _status(r) != "example"]

    real_jobs = _real(job_rows)
    real_content = _real(content_rows)
    return {
        "new_jobs": sum(1 for r in real_jobs if _status(r) == "new"),
        "drafted_jobs": sum(1 for r in real_jobs if _status(r) == "drafted"),
        "pending_content": sum(
            1 for r in real_content
            if _status(r) in {"pending", "pending_content", "needs-revision", "rewriterequested"}
        ),
    }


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

    q = reconcile_queue_counts(content, jobs)
    new_jobs = [r for r in jobs if (r.get("Status") or "").strip().lower() == "new" and (r.get("Status") or "").strip().lower() != "example"]
    drafted = [r for r in jobs if (r.get("Status") or "").strip().lower() == "drafted"]
    pending_content = [r for r in content if (r.get("Status") or "").strip().lower() in {"pending", "pending_content", "needs-revision", "rewriterequested"} and (r.get("Status") or "").strip().lower() != "example"]

    # pick 1 primary action
    primary = "Open LIFE_GOALS.md and pick the ONE Priority 1 task, then do the smallest 25-minute step."
    if new_jobs:
        primary = f"Review {len(new_jobs)} new job(s) in data/job-tracker.csv and run job-scout pipeline (score + draft only >=7)."
    elif pending_content:
        primary = f"Process {len(pending_content)} pending content item(s): generate drafts, QA, then queue/post."
    elif missed:
        t = missed[-1]
        primary = f"Resume: {t.get('Planned_Task','(task)')} ({t.get('Area_or_Track','')}) - do the next 5-minute step."

    lessons = read_lessons_hint()

    lines = []
    lines.append(f"# Focus Check-in ({today})")
    lines.append("")
    lines.append("## #1 Priority (25 min max)")
    lines.append("  🎯 Priority")
    lines.append(f"- {primary}")
    lines.append("")
    lines.append("## Tiny backups (max 2)")
    lines.append("  ⚡")
    lines.append("- If blocked: update `data/activity-log.csv` with what happened (2 minutes).")
    lines.append("- If energy is low: do a 5-minute starter only (open file, write 3 bullets).")
    lines.append("")
    lines.append("## Memory hints (weekly retro)")
    if lessons:
        for hint in lessons[:4]:
            lines.append(f"- {hint}")
    else:
        lines.append("- No lessons learned yet; retro will populate memory/lessons-learned.md later.")
    lines.append("  🧠")
    lines.append("")
    lines.append("## Strengths (keep)")
    if done:
        for r in done[-3:]:
            lines.append(f"- {r.get('Area_or_Track','')}: {r.get('Planned_Task','')} -> {r.get('Actual_Outcome','')}")
    else:
        lines.append("- No recent Done entries logged yet. Use the log to build momentum.")
    lines.append("  ✅")
    lines.append("")
    lines.append("## Weaknesses / drop-offs")
    if missed:
        for r in missed[-3:]:
            lines.append(f"- {r.get('Area_or_Track','')}: {r.get('Planned_Task','')} ({r.get('Status (Done/Partial/Dropped/Missed)','')}) - note: {r.get('Energy_or_Focus_Note','')}")
    else:
        lines.append("- No recent misses logged. Keep the scope small.")
    lines.append("  ⚠️")
    lines.append("")
    lines.append("## Keep / Stop / Do Better")
    lines.append("- Keep: one main task + small shipped proof.")
    lines.append("- Stop: starting multiple tracks at once.")
    lines.append("- Do better: define the next physical step before switching tasks.")
    lines.append("  🔁")
    lines.append("")
    lines.append("## System status")
    lines.append(
        f"- New jobs: {q['new_jobs']} | Drafted jobs: {q['drafted_jobs']} | "
        f"Pending content: {q['pending_content']}"
    )
    lines.append(f"- Recent activity counts: {dict(counts)}")
    lines.append("  📊")
    lines.append("")
    lines.append("## Next 5-minute step")
    lines.append("- Set a 25-minute timer and do only the first tiny step of #1 Priority.")
    lines.append("  ⏱")

    out = REPORTS / f"focus-{today}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
