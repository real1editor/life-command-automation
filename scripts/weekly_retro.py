#!/usr/bin/env python3
"""Weekly retro / cross-agent memory (Phase 3).

Reads the last 7 days of focus reports + CSV state and writes a deterministic
`memory/lessons-learned.md` that other agents can consume.

Stdlib only. No secrets. Graceful on missing/sparse data.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
MEMORY_DIR = ROOT / "memory"
MEMORY_FILE = MEMORY_DIR / "lessons-learned.md"
ACTIVITY_LOG = ROOT / "data/activity-log.csv"
JOB_TRACKER = ROOT / "data/job-tracker.csv"
CONTENT_QUEUE = ROOT / "data/content-queue.csv"
TELEGRAM_STATE = ROOT / "data/.telegram_state.json"

START_MARKER = "<!-- WEEKLY_RETRO:START -->"
END_MARKER = "<!-- WEEKLY_RETRO:END -->"


def log(msg: str) -> None:
    print(f"[weekly-retro] {msg}", flush=True)


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def parse_date(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            dt = datetime.strptime(value.replace("Z", "+00:00"), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            continue
    # loose YYYY-MM-DD prefix
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def in_window(dt: datetime | None, start: datetime, end: datetime) -> bool:
    return dt is not None and start <= dt <= end


def recent_focus_reports(start: datetime, end: datetime) -> list[dict]:
    reports = []
    if not REPORTS_DIR.exists():
        return reports
    for p in sorted(REPORTS_DIR.glob("focus-*.md")):
        m = re.search(r"focus-(\d{4}-\d{2}-\d{2})\.md$", p.name)
        if not m:
            continue
        dt = parse_date(m.group(1))
        if not in_window(dt, start, end):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
        priorities = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("- ") and "Priority" not in s and "Tiny backups" not in s:
                # collect first few bullets as context hints
                priorities.append(s[2:].strip())
        reports.append({"date": m.group(1), "path": str(p.relative_to(ROOT)).replace("\\", "/"), "text": text, "bullets": priorities[:5]})
    return reports


def normalize_status(value: str) -> str:
    v = (value or "").strip().lower()
    if v in {"done", "completed"}:
        return "done"
    if v in {"partial", "snoozed"}:
        return "partial"
    if v in {"missed", "dropped", "skipped"}:
        return "missed"
    if v in {"ignored"}:
        return "ignored"
    return v or "unknown"


def summarize_activity(rows: list[dict[str, str]], start: datetime, end: datetime) -> dict:
    window_rows = []
    for r in rows:
        dt = parse_date(r.get("Date") or "")
        if in_window(dt, start, end):
            window_rows.append(r)
    counts = Counter()
    by_area = defaultdict(lambda: Counter())
    snoozes = 0
    callback_done = 0
    callback_snooze = 0
    for r in window_rows:
        status = normalize_status(r.get("Status (Done/Partial/Dropped/Missed)") or r.get("Status") or "")
        counts[status] += 1
        area = (r.get("Area_or_Track") or "unknown").strip() or "unknown"
        by_area[area][status] += 1
        note = (r.get("Energy_or_Focus_Note") or "")
        if "[telegram-callback focus:snooze:" in note:
            snoozes += 1
            callback_snooze += 1
        if "[telegram-callback focus:done:" in note:
            callback_done += 1
        if "Snoozed via Telegram button" in (r.get("Actual_Outcome") or ""):
            snoozes += 1
    # compute completion rates per area
    area_rates = []
    for area, c in by_area.items():
        total = sum(c.values())
        done = c.get("done", 0)
        rate = (done / total * 100.0) if total else 0.0
        area_rates.append({"area": area, "done": done, "total": total, "rate": rate, "partial": c.get("partial", 0), "missed": c.get("missed", 0)})
    area_rates.sort(key=lambda x: (-x["rate"], -x["done"], x["area"]))
    return {
        "rows": window_rows,
        "counts": counts,
        "by_area": by_area,
        "area_rates": area_rates,
        "snoozes": snoozes,
        "callback_done": callback_done,
        "callback_snooze": callback_snooze,
    }


def safe_float(value: str, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return default


def summarize_jobs(rows: list[dict[str, str]], start: datetime, end: datetime) -> dict:
    # Use Date when parseable; if missing/unparseable, include row but mark as undated (so sparse data still informs memory).
    window = []
    undated = 0
    for r in rows:
        dt = parse_date(r.get("Date") or "")
        if dt is None:
            undated += 1
            window.append(r)
        elif in_window(dt, start, end):
            window.append(r)
    by_track = defaultdict(lambda: {"count": 0, "scores": [], "apply_requested": 0, "ignored": 0, "drafted": 0, "scored": 0})
    apply = []
    ignored = []
    for r in window:
        track = (r.get("Skill Track") or "unknown").strip() or "unknown"
        t = by_track[track]
        t["count"] += 1
        score = safe_float(r.get("Match Score") or "")
        if (r.get("Match Score") or "").strip():
            t["scores"].append(score)
        status = (r.get("Status") or "").strip().lower()
        if status == "applyrequested":
            t["apply_requested"] += 1
            apply.append(r)
        if status == "ignored":
            t["ignored"] += 1
            ignored.append(r)
        if status == "drafted":
            t["drafted"] += 1
        if status == "scored":
            t["scored"] += 1
    track_rows = []
    for track, t in by_track.items():
        scores = t["scores"]
        avg = sum(scores) / len(scores) if scores else 0.0
        top = max(scores) if scores else 0.0
        track_rows.append({"track": track, "count": t["count"], "avg": avg, "top": top, "apply_requested": t["apply_requested"], "ignored": t["ignored"], "drafted": t["drafted"], "scored": t["scored"]})
    track_rows.sort(key=lambda x: (-x["apply_requested"], -x["avg"], -x["top"], -x["count"], x["track"]))
    return {"rows": window, "tracks": track_rows, "apply_requested": apply, "ignored": ignored, "undated_included": undated}


def summarize_content(rows: list[dict[str, str]], start: datetime, end: datetime) -> dict:
    window = []
    for r in rows:
        dt = parse_date(r.get("Date") or "")
        if dt is None or in_window(dt, start, end):
            window.append(r)
    counts = Counter()
    for r in window:
        status = (r.get("Status") or "").strip().lower() or "unknown"
        counts[status] += 1
    approved = [r for r in window if (r.get("Status") or "").strip().lower() == "approved"]
    rewrite = [r for r in window if (r.get("Status") or "").strip().lower() in {"rewriterequested", "rewrite_requested"}]
    queued = [r for r in window if (r.get("Status") or "").strip().lower() == "queued" or str(r.get("Buffer Status") or "").lower().startswith("queued")]
    return {"rows": window, "counts": counts, "approved": approved, "rewrite": rewrite, "queued": queued}


def _fmt_pct(rate: float) -> str:
    return f"{rate:.0f}%"


def build_markdown(start: datetime, end: datetime, focus_reports: list[dict], activity: dict, jobs: dict, content: dict) -> str:
    lines: list[str] = []
    lines.append("# Lessons Learned (Cross-Agent Memory)")
    lines.append("")
    lines.append("This file is updated by `scripts/weekly_retro.py` (Sunday weekly retro).")
    lines.append("Agents should read it when present and treat it as advisory memory, not a hard schema dependency.")
    lines.append("")
    lines.append(START_MARKER)
    lines.append(f"## Weekly Retro ({start.date().isoformat()} to {end.date().isoformat()})")
    lines.append("")
    lines.append(f"- Window end (UTC): {end.date().isoformat()}")
    lines.append(f"- Focus reports reviewed: {len(focus_reports)}")
    lines.append(f"- Activity rows reviewed (7d window): {len(activity['rows'])}")
    lines.append(f"- Job rows reviewed: {len(jobs['rows'])} (undated included: {jobs['undated_included']})")
    lines.append(f"- Content rows reviewed: {len(content['rows'])}")
    lines.append("")

    # Focus completion
    lines.append("### Focus Blocks / Completion Signals")
    if activity["area_rates"]:
        lines.append("")
        lines.append("| Area/Track | Done | Partial | Missed | Completion |")
        lines.append("|---|---:|---:|---:|---:|")
        for r in activity["area_rates"][:8]:
            lines.append(f"| {r['area']} | {r['done']} | {r['partial']} | {r['missed']} | {_fmt_pct(r['rate'])} ({r['done']}/{r['total']}) |")
    else:
        lines.append("- No activity-log rows in the last 7 days. Keep logging one line per focus block.")
    lines.append("")
    lines.append(f"- Telegram callback signals (7d): done={activity['callback_done']}, snooze={activity['callback_snooze']}")
    if focus_reports:
        latest = focus_reports[-1]
        lines.append(f"- Latest focus report in window: `{latest['path']}`")
    else:
        lines.append("- No focus reports found in the last 7 days.")

    # Job signals
    lines.append("")
    lines.append("### Job Scout Signals")
    if jobs["tracks"]:
        lines.append("")
        lines.append("| Track | Rows | Avg score | Top score | ApplyRequested | Ignored | Drafted |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|")
        for t in jobs["tracks"][:8]:
            lines.append(f"| {t['track']} | {t['count']} | {t['avg']:.1f} | {t['top']:.1f} | {t['apply_requested']} | {t['ignored']} | {t['drafted']} |")
    else:
        lines.append("- No job tracker rows found.")
    lines.append("")

    # Prioritize / deprioritize heuristics (deterministic)
    prioritize = []
    deprioritize = []
    for t in jobs["tracks"]:
        if t["apply_requested"] > 0 or (t["avg"] >= 7 and t["ignored"] == 0 and t["count"] > 0):
            prioritize.append(t["track"])
        if t["ignored"] > 0 and t["apply_requested"] == 0 and t["avg"] < 7:
            deprioritize.append(t["track"])
        elif t["count"] >= 3 and t["avg"] < 4 and t["apply_requested"] == 0:
            deprioritize.append(t["track"])
    # stable unique
    def _uniq(items: Iterable[str]) -> list[str]:
        seen = set(); out = []
        for x in items:
            if x not in seen:
                seen.add(x); out.append(x)
        return out
    prioritize = _uniq(prioritize)[:5]
    deprioritize = [x for x in _uniq(deprioritize) if x not in prioritize][:5]

    lines.append("#### Prioritize")
    if prioritize:
        for t in prioritize:
            lines.append(f"- `{t}`: showed positive signal (apply requests and/or strong average scores). Keep queries narrow and evidence-based.")
    else:
        lines.append("- No strong positive track signal yet. Prioritize tracks with real profile proof and recent completed focus blocks.")
    lines.append("")
    lines.append("#### Deprioritize / Refine")
    if deprioritize:
        for t in deprioritize:
            lines.append(f"- `{t}`: low/ignored signal this window. Tighten keywords or pause broad scouting for this track.")
    else:
        lines.append("- No clear deprioritize signal yet. Keep scouting but require score >=7 before drafting.")

    # Social signals
    lines.append("")
    lines.append("### Social Queue Signals")
    if content["rows"]:
        status_parts = [f"{k}={v}" for k, v in sorted(content["counts"].items())]
        lines.append(f"- Status counts: {', '.join(status_parts)}")
        lines.append(f"- Approved: {len(content['approved'])} | Rewrite requested: {len(content['rewrite'])} | Queued/posted: {len(content['queued'])}")
        if content["rewrite"]:
            topics = []
            for r in content["rewrite"][:3]:
                t = (r.get("Topic or Certificate") or "").strip()
                if t:
                    topics.append(t)
            if topics:
                lines.append(f"- Rewrite topics (sample): {'; '.join(topics)}")
    else:
        lines.append("- No content rows found.")

    # Monday adjustments
    lines.append("")
    lines.append("### Monday Adjustments (Actionable)")
    # Focus adjustment
    best_area = activity["area_rates"][0]["area"] if activity["area_rates"] else None
    weak_area = None
    for r in reversed(activity["area_rates"]):
        if r["missed"] > 0 or r["partial"] > 0:
            weak_area = r["area"]
            break
    lines.append("- **Life Commander:**")
    if best_area:
        lines.append(f"  - Protect one 25-minute block for `{best_area}` first (highest completion signal).")
    else:
        lines.append("  - Protect one 25-minute block for the #1 priority before any new task switching.")
    if weak_area:
        lines.append(f"  - For `{weak_area}`, reduce scope to a 5-minute starter and log outcome (Done/Partial/Missed).")
    else:
        lines.append("  - Keep scope small: one primary task + one tiny backup max.")
    if activity["callback_snooze"] > activity["callback_done"] and activity["callback_snooze"] > 0:
        lines.append("  - Snooze is higher than done; schedule smaller first steps and fewer parallel priorities.")
    lines.append("- **Job Scout:**")
    if prioritize:
        lines.append(f"  - Prioritize tracks: {', '.join('`'+t+'`' for t in prioritize)}. Draft only when score >= 7 and evidence is real.")
    else:
        lines.append("  - No positive track signal yet; keep drafts gated to score >= 7 with real profile evidence.")
    if deprioritize:
        lines.append(f"  - Deprioritize/refine tracks: {', '.join('`'+t+'`' for t in deprioritize)} (tighten keywords/role fit).")
    else:
        lines.append("  - No deprioritize signal; avoid broadening keywords without evidence.")
    lines.append("- **Social:**")
    if content["rewrite"]:
        lines.append("  - Review rewrite-requested drafts before queueing; keep claims grounded in real work/logs.")
    else:
        lines.append("  - Keep posting small, evidence-based updates; only queue approved drafts.")

    lines.append("")
    lines.append(END_MARKER)
    lines.append("")
    return "\n".join(lines)


def upsert_marked_block(existing: str, new_block: str) -> str:
    if START_MARKER in existing and END_MARKER in existing:
        pattern = re.compile(re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER), flags=re.S)
        replacement = new_block.strip()
        # new_block already includes markers
        return pattern.sub(replacement, existing).strip() + "\n"
    # append if missing markers
    base = existing.rstrip()
    if base:
        return base + "\n\n" + new_block.strip() + "\n"
    return new_block.strip() + "\n"


def load_existing_memory() -> str:
    if not MEMORY_FILE.exists():
        return ""
    try:
        return MEMORY_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def compute_window(days: int = 7, now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    end = now.astimezone(timezone.utc)
    start = (end - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = end.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start, end


def maybe_send_telegram_summary(start: datetime, end: datetime, activity: dict, jobs: dict, content: dict) -> None:
    # Optional: only when explicitly enabled. Avoids surprise Telegram noise.
    if (os.getenv("WEEKLY_RETRO_SEND_TELEGRAM") or "").strip().lower() not in {"1", "true", "yes"}:
        log("Telegram summary disabled (set WEEKLY_RETRO_SEND_TELEGRAM=1 to enable).")
        return
    try:
        from send_telegram import send_message  # local script import
    except Exception as e:
        log(f"Could not import send_telegram.send_message: {e}")
        return
    done = activity["counts"].get("done", 0)
    partial = activity["counts"].get("partial", 0)
    missed = activity["counts"].get("missed", 0)
    top_tracks = [t["track"] for t in jobs["tracks"][:2] if t.get("track")]
    msg = (
        f"Weekly Retro ({start.date().isoformat()} to {end.date().isoformat()})\n"
        f"- Focus: done={done}, partial/snoozed={partial}, missed={missed}\n"
        f"- Top job tracks: {', '.join(top_tracks) if top_tracks else 'n/a'}\n"
        f"- Content: approved={len(content['approved'])}, rewrite={len(content['rewrite'])}, queued={len(content['queued'])}\n"
        f"- Memory updated: memory/lessons-learned.md"
    )
    send_message(msg)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="Lookback window in days (default 7)")
    ap.add_argument("--as-of", default="", help="Optional YYYY-MM-DD (UTC) end date for deterministic runs/tests")
    ap.add_argument("--dry-run", action="store_true", help="Print summary and do not write memory file")
    args = ap.parse_args(argv)

    as_of = parse_date(args.as_of) if args.as_of else None
    start, end = compute_window(days=max(1, args.days), now=as_of)
    log(f"window={start.isoformat()}..{end.isoformat()}")

    focus_reports = recent_focus_reports(start, end)
    activity = summarize_activity(read_csv(ACTIVITY_LOG), start, end)
    jobs = summarize_jobs(read_csv(JOB_TRACKER), start, end)
    content = summarize_content(read_csv(CONTENT_QUEUE), start, end)

    block = build_markdown(start, end, focus_reports, activity, jobs, content)
    existing = load_existing_memory()
    merged = upsert_marked_block(existing, block)

    if args.dry_run:
        print(merged)
        log("dry-run: no files written")
        return 0

    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_FILE.write_text(merged, encoding="utf-8")
    log(f"wrote {MEMORY_FILE.relative_to(ROOT).as_posix()}")

    maybe_send_telegram_summary(start, end, activity, jobs, content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
