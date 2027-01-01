#!/usr/bin/env python3
"""Generate a single compact briefing for Gemini Live (Phase 6.5).

Reads latest focus report, memory lessons, CSV summaries, and recent voice
audit events, then writes reports/command-center.md deterministically.
Stdlib only; missing/sparse files are handled gracefully.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
MEMORY_FILE = ROOT / "memory/lessons-learned.md"
AUDIT_LOG = ROOT / "memory/voice-actions.jsonl"
JOBS_CSV = ROOT / "data/job-tracker.csv"
CONTENT_CSV = ROOT / "data/content-queue.csv"
ACTIVITY_CSV = ROOT / "data/activity-log.csv"
OUT = REPORTS_DIR / "command-center.md"

START = "<!-- COMMAND_CENTER:START -->"
END = "<!-- COMMAND_CENTER:END -->"


def log(msg: str) -> None:
    print(f"[command-center] {msg}", flush=True)


def clean(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def latest_focus() -> tuple[str | None, str]:
    if not REPORTS_DIR.exists():
        return None, ""
    files = sorted(REPORTS_DIR.glob("focus-*.md"))
    if not files:
        return None, ""
    path = files[-1]
    try:
        return path.name, path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return path.name, ""


def section_bullet(text: str, header_fragment: str, limit: int = 1) -> list[str]:
    out: list[str] = []
    in_section = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            in_section = header_fragment.lower() in line.lower()
            continue
        if in_section and line.startswith("- "):
            item = clean(line[2:])
            if item:
                out.append(item)
            if len(out) >= limit:
                break
    return out


def memory_hints(limit: int = 4) -> list[str]:
    if not MEMORY_FILE.exists():
        return []
    try:
        text = MEMORY_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    hints: list[str] = []
    in_section = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.lower().startswith("### monday adjustments"):
            in_section = True
            continue
        if in_section and line.startswith("### "):
            break
        if in_section and (line.startswith("- ") or line.startswith("  - ")):
            hint = clean(line.lstrip("- "))
            hint = re.sub(r"^(Life Commander|Job Scout|Social):\s*", "", hint)
            if hint and hint not in hints:
                hints.append(hint)
            if len(hints) >= limit:
                break
    return hints


def job_summary(limit: int = 3) -> tuple[list[str], int]:
    rows = read_csv(JOBS_CSV)
    candidates = []
    for r in rows:
        status = (r.get("Status") or "").strip()
        if status.lower() in {"example", "ignored"}:
            continue
        try:
            score = float((r.get("Match Score") or "").strip() or "0")
        except Exception:
            score = 0.0
        if score >= 7:
            title = clean(r.get("Job Title") or "(untitled)")
            platform = clean(r.get("Platform") or "Unknown")
            candidates.append((score, f"- {title} | {platform} | {score:g}/10 | {status or 'Scored'}"))
    candidates.sort(key=lambda x: -x[0])
    return [line for _, line in candidates[:limit]], len(rows)


def _is_internal_topic(topic: str) -> bool:
    low = (topic or "").strip().lower()
    if not low:
        return True
    return bool(
        re.match(r"^(no recent done entries|no recent entries|no activity|n/a\b)", low)
        or "logged yet. use the log to build momentum" in low
        or low in {"example", "none", "null"}
    )


def social_summary() -> tuple[Counter, list[str]]:
    rows = read_csv(CONTENT_CSV)
    counts: Counter = Counter()
    for r in rows:
        status = (r.get("Status") or "").strip().lower() or "(blank)"
        if status in {"example", "ignored"}:
            continue
        counts[status] += 1
    topics: list[str] = []
    for r in rows:
        status = (r.get("Status") or "").strip().lower()
        if status not in {"approved", "drafted", "rewriterequested", "rewrite_requested", "ready"}:
            continue
        topic = clean(r.get("Topic or Certificate") or "")
        if _is_internal_topic(topic):
            continue
        if topic not in topics:
            topics.append(topic)
        if len(topics) >= 3:
            break
    return counts, topics


def activity_counts() -> Counter:
    rows = read_csv(ACTIVITY_CSV)
    return Counter((r.get("Status (Done/Partial/Dropped/Missed)") or "").strip() or "(blank)" for r in rows)


def audit_tail(limit: int = 5) -> list[str]:
    if not AUDIT_LOG.exists():
        return []
    try:
        lines = AUDIT_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    out: list[str] = []
    for line in lines:
        try:
            obj = json.loads(line)
        except Exception:
            continue
        ts = str(obj.get("timestamp") or "")[:19].replace("T", " ")
        tool = str(obj.get("tool") or "").strip()
        target = str(obj.get("target") or "").strip()
        if not ts.strip() or not tool:
            continue
        ok = "ok" if obj.get("ok") else "blocked/failed"
        out.append(f"- {ts} | {tool} | {target or 'n/a'} | {ok}")
    return out[-limit:]


def build() -> str:
    today = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    focus_name, focus_text = latest_focus()
    priority = section_bullet(focus_text, "#1 priority", 1)
    next_step = section_bullet(focus_text, "next 5-minute step", 1)
    hints = memory_hints()
    jobs, total_jobs = job_summary()
    social_counts, social_topics = social_summary()
    acts = activity_counts()
    audits = audit_tail()

    lines = [
        "# Command Center",
        "",
        START,
        f"## Daily Command Brief ({today})",
        "",
        "Use this file as the first read for Gemini Live voice sessions.",
        "",
        "### Focus",
        f"- Latest report: `{focus_name}`" if focus_name else "- Latest report: none",
        f"- #1 Priority: {priority[0] if priority else 'Pick one 25-minute priority from LIFE_GOALS.md.'}",
        f"- Next 5-minute step: {next_step[0] if next_step else 'Open the priority file and write the first tiny physical step.'}",
        f"- Activity status counts: {', '.join(f'{k}={v}' for k, v in sorted(acts.items())) or 'none'}",
        "",
        "### Memory Hints",
    ]
    if hints:
        lines.extend(f"- {h}" for h in hints)
    else:
        lines.append("- No weekly retro memory yet. Run `python scripts/weekly_retro.py` once to seed it.")
    lines.extend(["", "### Job Leads"])
    if jobs:
        lines.extend(jobs)
    else:
        lines.append(f"- No current score>=7 leads in {total_jobs} tracker row(s). Keep scouting, draft only real matches.")
    lines.extend([
        "",
        "### Social Queue",
        f"- Status counts: {', '.join(f'{k}={v}' for k, v in sorted(social_counts.items())) or 'none'}",
    ])
    if social_topics:
        lines.append(f"- Active topics: {'; '.join(social_topics)}")
    else:
        lines.append("- No active social topics ready for approval.")
    lines.extend(["", "### Recent Voice Actions"])
    if audits:
        lines.extend(audits)
    else:
        lines.append("- No voice bridge actions recorded yet.")
    lines.extend([
        "",
        "### Suggested Voice Commands",
        '- "Gemini, read command center and tell me the one thing to do now."',
        '- "Gemini, summarize top job leads and suggest search keywords."',
        '- "Gemini, run Job Scout." (requires dispatch mode enabled)',
        '- "Gemini, generate a fresh audio briefing." (requires dispatch mode enabled for focus workflow)',
        "",
        END,
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    text = build()
    OUT.write_text(text, encoding="utf-8")
    log(f"wrote {OUT.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
