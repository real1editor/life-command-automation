#!/usr/bin/env python3
"""Morning Command Package (05:00-06:00 EAT) + Silent Daytime Flash Radar.

- Morning package: Today's Battle Plan (linked to weekly/monthly horizons),
  non-nagging carryover check, overnight job + Gmail triage, ready-to-approve
  proposal/social drafts, and curated Platform Radar direct-check links.
- Idempotent per EAT date via data/.last-morning-run.
- Flash Radar is silent unless a NEW score>=8 job or urgent Gmail
  (MONEY_CLIENT / INTERVIEW_INVITE) arrives; then sends silent cards
  (disable_notification=True). Never triggers audio.
- Never auto-applies, never auto-sends emails, never auto-publishes.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import eat_schedule as eat
import fetch_inputs as fi
import send_telegram as st
from content_safety import format_for_channel
from generate_audio_briefing import format_for_speech  # re-exported for callers/tests

ROOT = Path(__file__).resolve().parents[1]
HORIZONS_FILE = ROOT / "data/horizons.json"
HORIZONS_EXAMPLE_FILE = ROOT / "data/horizons.example.json"
ACTIVITY_LOG = ROOT / "data/activity-log.csv"
JOB_TRACKER = ROOT / "data/job-tracker.csv"
CONTENT_QUEUE = ROOT / "data/content-queue.csv"
DAILY_EMAILS = ROOT / "data/daily_emails.json"
STATE_FILE = ROOT / "data/.telegram_state.json"
MORNING_MARKER = ROOT / "data/.last-morning-run"
SOURCE_HEALTH_FILE = ROOT / "data/source_health.json"

FLASH_SCORE_THRESHOLD = 8
MORNING_MIN_SCORE = 7
URGENT_GMAIL_BUCKETS = {"MONEY_CLIENT", "INTERVIEW_INVITE"}


def log(msg: str) -> None:
    print(f"[morning] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[morning][WARN] {msg}", file=sys.stderr, flush=True)


def read_csv(path: Path) -> list[dict[str, str]]:
    try:
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception as e:
        warn(f"Could not read CSV {path}: {e}")
        return []


def load_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"Could not read {path}: {e}")
    return default


def load_horizons(path: Path | None = None) -> dict:
    for p in (path or HORIZONS_FILE, HORIZONS_EXAMPLE_FILE):
        obj = load_json(p, None)
        if isinstance(obj, dict):
            return obj
    return {
        "schedule_eat": {
            "morning_window": eat.MORNING_WINDOW,
            "flash_window": eat.FLASH_WINDOW,
            "night_mute": eat.NIGHT_MUTE_WINDOW,
        },
        "tracks": [],
        "yearly": {}, "quarterly": {}, "monthly": {}, "weekly": {}, "today": {"battle_plan": []},
    }


def track_name(horizons: dict, track_id: str) -> str:
    for t in horizons.get("tracks") or []:
        if isinstance(t, dict) and str(t.get("id") or "") == str(track_id):
            return str(t.get("name") or track_id)
    return str(track_id or "general")


def _goal_for(horizons: dict, horizon: str, track_id: str, fallback: str = "") -> str:
    goals = ((horizons.get(horizon) or {}).get("goals") or []) if isinstance(horizons.get(horizon), dict) else []
    for g in goals:
        if isinstance(g, dict) and str(g.get("track") or "") == str(track_id):
            return str(g.get("goal") or "").strip()
    if goals and isinstance(goals[0], dict) and not fallback:
        return str(goals[0].get("goal") or "").strip()
    return fallback.strip()


def build_battle_plan(horizons: dict) -> list[dict]:
    """Return the 3-item daily battle plan linked to weekly/monthly goals."""
    if not isinstance(horizons, dict):
        horizons = {}
    plan = ((horizons.get("today") or {}).get("battle_plan") or []) if isinstance(horizons.get("today"), dict) else []
    items: list[dict] = []
    for raw in plan:
        if not isinstance(raw, dict):
            continue
        track_id = str(raw.get("track") or "").strip()
        items.append({
            "kind": str(raw.get("kind") or "").strip(),
            "label": str(raw.get("label") or raw.get("kind") or "Task").strip(),
            "track": track_id,
            "track_name": track_name(horizons, track_id),
            "timebox_min": int(raw.get("timebox_min") or 25),
            "task": str(raw.get("task") or "").strip(),
            "weekly_goal": str(raw.get("weekly_goal") or _goal_for(horizons, "weekly", track_id)).strip(),
            "monthly_goal": str(raw.get("monthly_goal") or _goal_for(horizons, "monthly", track_id)).strip(),
        })
    if not items:
        defaults = [
            ("money", "Money / Contract move", "fullstack-web", "Pick ONE score>=7 lead or client follow-up and complete the tailored manual step."),
            ("ece_skill", "ECE / Skill block", "ece-exit-2027", "Do one 25-min ECE 2027 exit-exam topic block (notes + 3 practice questions)."),
            ("creative", "Creative / Monetization task", "video-creative", "Ship one small @sarfzmp output (edit clip, caption pack, or Telega.io offer check)."),
        ]
        for kind, label, track_id, task in defaults:
            items.append({
                "kind": kind, "label": label, "track": track_id,
                "track_name": track_name(horizons, track_id), "timebox_min": 25, "task": task,
                "weekly_goal": _goal_for(horizons, "weekly", track_id),
                "monthly_goal": _goal_for(horizons, "monthly", track_id),
            })
    return items[:3]


def carryover_lines(activity_rows: list[dict], limit: int = 3) -> list[str]:
    """Concise, non-nagging carryover/overdue lines from data/activity-log.csv."""
    pending = []
    for r in activity_rows or []:
        if not isinstance(r, dict):
            continue
        status = (r.get("Status (Done/Partial/Dropped/Missed)") or r.get("Status") or "").strip()
        if status not in {"Partial", "Missed"}:
            continue
        planned = (r.get("Planned_Task") or "").strip()
        area = (r.get("Area_or_Track") or "").strip() or "general"
        nxt = (r.get("Next_Step") or "").strip()
        date = (r.get("Date") or "").strip()
        if not planned:
            continue
        pending.append((date, area, planned, nxt, status))
    pending.sort(key=lambda x: x[0])
    lines: list[str] = []
    for date, area, planned, nxt, status in pending[-limit:]:
        step = nxt or "shrink it to a 10-minute starter"
        lines.append(f"- {date} [{area}] {planned[:100]} ({status}) -> next: {step[:120]}")
    return lines


def source_health_summary_line(source_health: dict | None = None, state: dict | None = None) -> str:
    """Compact per-source health line so silent channels surface immediately."""
    data = source_health if isinstance(source_health, dict) else None
    if data is None and isinstance(state, dict) and isinstance(state.get("source_health"), dict):
        data = state["source_health"]
    if data is None:
        data = load_json(SOURCE_HEALTH_FILE, None)
    if not isinstance(data, dict):
        counts = {s: 0 for s in ("ok", "empty", "auth_err", "parse_err")}
        sources: list[dict] = []
    else:
        raw_counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
        counts = {s: int(raw_counts.get(s, 0) or 0) for s in ("ok", "empty", "auth_err", "parse_err")}
        sources = [s for s in (data.get("sources") or []) if isinstance(s, dict)]
    parts = [f"{k}={counts[k]}" for k in ("ok", "empty", "auth_err", "parse_err")]
    issues = [
        f"{str(s.get('id') or '?')[:32]}:{s.get('status')}"
        for s in sources
        if s.get("status") in {"empty", "auth_err", "parse_err"}
    ]
    line = "- Source health: " + " ".join(parts)
    if issues:
        line += " | silent/error: " + ", ".join(issues[:8])
        if len(issues) > 8:
            line += f" (+{len(issues) - 8} more)"
    return line


def calendar_blocks_summary_line(today: str) -> str:
    try:
        import sync_calendar_blocks as scb
        res = scb.sync_calendar_blocks(today)
        if not res.get("enabled"):
            return "- Calendar blocks: (disabled via GCAL_ENABLED; default anchors 06:15, 08:30, 16:00 EAT)"
        created = res.get("created", [])
        updated = res.get("updated", [])
        skipped = res.get("skipped_slots", [])
        full = res.get("calendar_full", [])
        errors = res.get("errors", [])
        bits = []
        if created:
            bits.append(f"created: {', '.join(created)}")
        if updated:
            bits.append(f"updated: {', '.join(updated)}")
        if skipped:
            bits.append(f"skipped: {', '.join(skipped)}")
        if full:
            bits.append(f"calendar_full: {', '.join(full)}")
        if errors:
            bits.append(f"errors: {len(errors)}")
        detail = " | ".join(bits) if bits else "synced (no changes)"
        return f"- Calendar blocks: {detail}"
    except Exception as e:
        warn(f"Calendar sync summary warning: {e}")
        return "- Calendar blocks: sync warning (non-blocking; default 06:15, 08:30, 16:00 EAT)"


def _html_escape_plain(text: str) -> str:
    return " ".join(str(text or "").split())


def _job_score(row: dict) -> float:
    try:
        return float((row.get("Match Score") or "").strip() or "0")
    except Exception:
        return 0.0


def _job_fields(row: dict) -> dict:
    url = (row.get("Job URL") or "").strip()
    title = (row.get("Job Title") or "").strip()
    platform = (row.get("Platform") or "").strip()
    key = fi.dedupe_key(url, title, platform)
    legacy = url or f"{platform}|{title}"
    return {
        "key": key,
        "legacy_key": legacy,
        "item_id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
        "url": url, "title": title, "platform": platform,
        "track": (row.get("Skill Track") or "").strip(),
        "score": _job_score(row),
        "missing": (row.get("Missing Requirements") or "None").strip(),
        "proposal": (row.get("Tailored Cover Letter") or "").strip(),
        "status": (row.get("Status") or "").strip(),
    }


def _job_is_excluded(row: dict) -> bool:
    status = (row.get("Status") or "").strip().lower()
    return status in {"example", "ignorednonjob", "ignored", "skipped", "approved", "applied"}


def select_ready_jobs(job_rows: list[dict], state: dict, min_score: float = MORNING_MIN_SCORE, limit: int = 5) -> list[dict]:
    alerted = set(state.get("alerted_jobs", []) if isinstance(state.get("alerted_jobs"), list) else [])
    flash_alerted = set(state.get("flash_alerted_jobs", []) if isinstance(state.get("flash_alerted_jobs"), list) else [])
    out: list[dict] = []
    seen: set[str] = set()
    for row in job_rows or []:
        if not isinstance(row, dict) or _job_is_excluded(row):
            continue
        info = _job_fields(row)
        if info["score"] < min_score:
            continue
        if info["status"].lower() not in {"drafted", "ready", "scored"}:
            continue
        if info["key"] in alerted or info["legacy_key"] in alerted:
            continue
        if info["key"] in flash_alerted or info["legacy_key"] in flash_alerted:
            continue
        if info["key"] in seen:
            continue
        seen.add(info["key"])
        out.append({**info, "row": row})
    out.sort(key=lambda x: (-x["score"], x["title"]))
    return out[:limit]


def gmail_item_key(item: dict) -> str:
    raw = "|".join([
        str(item.get("id") or ""),
        str(item.get("from") or ""),
        str(item.get("subject") or ""),
        str(item.get("snippet") or "")[:120],
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def select_flash_gmail(email_items: list[dict], state: dict, limit: int = 5) -> list[dict]:
    buckets = fi.triage_gmail_items([e for e in (email_items or []) if isinstance(e, dict)])
    urgent = buckets.get("MONEY_CLIENT", []) + buckets.get("INTERVIEW_INVITE", [])
    handled = set(state.get("alerted_gmail", []) if isinstance(state.get("alerted_gmail"), list) else [])
    out: list[dict] = []
    seen: set[str] = set()
    for it in urgent:
        ek = gmail_item_key(it)
        if ek in handled or ek in seen:
            continue
        seen.add(ek)
        out.append({**it, "_key": ek})
    return out[:limit]


def select_flash_jobs(job_rows: list[dict], state: dict, threshold: float = FLASH_SCORE_THRESHOLD, limit: int = 5) -> list[dict]:
    alerted = set(state.get("alerted_jobs", []) if isinstance(state.get("alerted_jobs"), list) else [])
    flash_alerted = set(state.get("flash_alerted_jobs", []) if isinstance(state.get("flash_alerted_jobs"), list) else [])
    out: list[dict] = []
    seen: set[str] = set()
    for row in job_rows or []:
        if not isinstance(row, dict) or _job_is_excluded(row):
            continue
        info = _job_fields(row)
        if info["score"] < threshold:
            continue
        if info["status"].lower() not in {"drafted", "ready", "scored"}:
            continue
        if info["key"] in alerted or info["legacy_key"] in alerted:
            continue
        if info["key"] in flash_alerted or info["legacy_key"] in flash_alerted:
            continue
        if info["key"] in seen:
            continue
        seen.add(info["key"])
        out.append({**info, "row": row})
    out.sort(key=lambda x: (-x["score"], x["title"]))
    return out[:limit]


def evaluate_flash_triggers(job_rows: list[dict], email_items: list[dict], state: dict, now=None, threshold: float = FLASH_SCORE_THRESHOLD) -> dict:
    window = eat.eat_window(now)
    if window != eat.WINDOW_FLASH:
        return {"window": window, "alert": False, "jobs": [], "gmails": []}
    jobs = select_flash_jobs(job_rows, state, threshold=threshold)
    gmails = select_flash_gmail(email_items, state)
    return {"window": window, "alert": bool(jobs or gmails), "jobs": jobs, "gmails": gmails}


def _is_low_roi(platform: dict) -> bool:
    tags = platform.get("tags") if isinstance(platform.get("tags"), list) else []
    return (
        "low_roi_optional" in [str(t).lower() for t in tags]
        or str(platform.get("priority") or "").lower() == "low"
        or bool(platform.get("low_roi_optional"))
    )


def split_platform_radar(config: dict) -> dict:
    """Separate high-skill platforms from low_roi_optional micro-earn sites."""
    radar = config.get("platform_radar") if isinstance(config, dict) and isinstance(config.get("platform_radar"), dict) else {}
    groups_out = []
    low_extra = []
    for g in radar.get("groups") or []:
        if not isinstance(g, dict):
            continue
        high = []
        for p in g.get("platforms") or []:
            if not isinstance(p, dict):
                continue
            if _is_low_roi(p):
                low_extra.append(p)
            else:
                high.append(p)
        groups_out.append({"id": g.get("id") or "", "label": g.get("label") or g.get("id") or "Platforms", "platforms": high})
    low = []
    seen = set()
    for p in list(radar.get("low_roi_optional") or []) + low_extra:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or p.get("name") or p.get("url") or "")
        if pid in seen:
            continue
        seen.add(pid)
        tags = sorted(set([str(t).lower() for t in (p.get("tags") or [])] + ["low_roi_optional"]))
        low.append({**p, "tags": tags})
    return {"groups": groups_out, "low_roi_optional": low}


def _rotate(items: list, day_index: int, limit: int) -> list:
    if not items:
        return []
    if limit <= 0 or len(items) <= limit:
        return list(items)
    start = day_index % len(items)
    return [items[(start + i) % len(items)] for i in range(limit)]


def build_platform_radar_lines(config: dict, now=None, per_group: int = 3) -> list[str]:
    split = split_platform_radar(config)
    day_index = eat.to_eat(now).timetuple().tm_yday
    lines: list[str] = []
    for group in split["groups"]:
        platforms = group.get("platforms") or []
        if not platforms:
            continue
        lines.append(f"{group['label']}:")
        for p in _rotate(platforms, day_index, per_group):
            name = str(p.get("name") or p.get("id") or "Platform").strip()
            url = str(p.get("url") or "").strip()
            alt = str(p.get("alt_url") or "").strip()
            angle = _html_escape_plain(p.get("skill_angle") or p.get("prompt") or "")[:140]
            link = f"{url} (alt: {alt})" if alt else url
            suffix = f" — {angle}" if angle else ""
            lines.append(f"- {name}: {link}{suffix}")
    low = split["low_roi_optional"]
    if low:
        bits = []
        for p in low:
            name = str(p.get("name") or p.get("id") or "Site").strip()
            url = str(p.get("url") or "").strip()
            bits.append(f"{name} ({url})" if url else name)
        lines.append("Optional low-ROI (only if spare time; never crowd out high-skill leads): " + ", ".join(bits))
    return lines


def ready_social_info(content_rows: list[dict]) -> tuple[int, list[str]]:
    count = 0
    topics: list[str] = []
    for r in content_rows or []:
        if not isinstance(r, dict):
            continue
        status = (r.get("Status") or "").strip().lower()
        if status not in {"drafted", "ready", "approved", "pending"}:
            continue
        if status == "pending" and not ((r.get("Telegram Text") or "").strip() or (r.get("LinkedIn Draft") or "").strip()):
            continue
        if not ((r.get("Telegram Text") or "").strip() or (r.get("LinkedIn Draft") or "").strip()):
            continue
        count += 1
        topic = (r.get("Topic or Certificate") or "").strip()
        if topic and topic not in topics and len(topics) < 3:
            topics.append(topic[:90])
    return count, topics


def build_morning_package(
    now=None,
    *,
    horizons: dict | None = None,
    activity_rows: list[dict] | None = None,
    job_rows: list[dict] | None = None,
    emails: list[dict] | None = None,
    content_rows: list[dict] | None = None,
    state: dict | None = None,
    config: dict | None = None,
) -> str:
    now_eat = eat.to_eat(now)
    today = eat.eat_date(now_eat)
    horizons = horizons if isinstance(horizons, dict) else load_horizons()
    activity_rows = activity_rows if activity_rows is not None else read_csv(ACTIVITY_LOG)
    job_rows = job_rows if job_rows is not None else read_csv(JOB_TRACKER)
    content_rows = content_rows if content_rows is not None else read_csv(CONTENT_QUEUE)
    emails = emails if emails is not None else load_json(DAILY_EMAILS, [])
    if not isinstance(emails, list):
        emails = []
    state = state if isinstance(state, dict) else {}
    config = config if isinstance(config, dict) else fi.load_job_sources_config()

    sched = horizons.get("schedule_eat") if isinstance(horizons.get("schedule_eat"), dict) else {}
    morning_window = sched.get("morning_window") or eat.MORNING_WINDOW
    flash_window = sched.get("flash_window") or eat.FLASH_WINDOW
    night_mute = sched.get("night_mute") or eat.NIGHT_MUTE_WINDOW

    lines: list[str] = [
        f"MORNING COMMAND PACKAGE — {today} (EAT)",
        f"Windows: morning {morning_window} | flash {flash_window} (silent) | night mute {night_mute}",
        "",
        "1) TODAY'S BATTLE PLAN",
    ]
    for idx, item in enumerate(build_battle_plan(horizons), 1):
        lines.append(f"{idx}. {item['label']}: {item['task']}")
        meta = f"   Track: {item['track_name']} | Timebox: {item['timebox_min']} min"
        lines.append(meta)
        if item["weekly_goal"]:
            lines.append(f"   Weekly goal: {item['weekly_goal']}")
        if item["monthly_goal"]:
            lines.append(f"   Monthly goal: {item['monthly_goal']}")

    lines.append("")
    lines.append("2) CARRYOVER CHECK (activity log — non-nagging)")
    carry = carryover_lines(activity_rows)
    if carry:
        lines.extend(carry)
    else:
        lines.append("- Clean slate — nothing overdue. Start today's #1 money move.")
    lines.append("")
    lines.append(source_health_summary_line(state=state))
    lines.append(calendar_blocks_summary_line(today))
    lines.append("")
    lines.append("3) OVERNIGHT JOB + GMAIL OPPORTUNITY TRIAGE")
    ready_jobs = select_ready_jobs(job_rows, state, limit=5)
    overnight = [x for x in (state.get("overnight_jobs") or []) if isinstance(x, dict)]
    job_bits: list[str] = []
    seen_job_keys: set[str] = set()
    for j in ready_jobs:
        seen_job_keys.add(j["key"])
        job_bits.append(f"- [{j['score']:g}/10] {j['title'][:100]} | {j['platform']} | {j['url'] or '(no url)'}")
    for o in overnight[-3:]:
        k = str(o.get("key") or "")
        if k and k in seen_job_keys:
            continue
        job_bits.append(f"- [queued {o.get('score','?')}/10] {str(o.get('title') or '')[:100]} | {o.get('platform','')} | {o.get('url','')}")
    if job_bits:
        lines.extend(job_bits[:6])
    else:
        lines.append("- Jobs: no new score>=7 drafts. Keep scouting; manual apply only.")

    buckets = fi.triage_gmail_items(emails)
    noise_n = len(buckets.get("NOISE_DROP", []))
    any_mail = False
    for bucket, icon in (("MONEY_CLIENT", "💰"), ("INTERVIEW_INVITE", "📅"), ("LEARNING_GRANT", "🎓")):
        items = buckets.get(bucket, [])
        if not items:
            continue
        any_mail = True
        for it in items[:3]:
            subj = _html_escape_plain(fi.clean_text(str(it.get("subject") or ""), 90).strip() or "(no subject)")
            frm = _html_escape_plain(fi.clean_text(str(it.get("from") or ""), 50).strip())
            lines.append(f"- {icon} {bucket}: {subj} — {frm}")
    if not any_mail:
        lines.append("- Gmail: no actionable MONEY_CLIENT/INTERVIEW_INVITE/LEARNING_GRANT items.")
    if noise_n:
        lines.append(f"- NOISE_DROP hidden (receipts/2FA/newsletters/promos): {noise_n}")

    lines.append("")
    lines.append("4) READY-TO-APPROVE DRAFTS (manual only; no auto-apply/send/publish)")
    proposal_n = sum(1 for j in ready_jobs if j["proposal"])
    social_n, social_topics = ready_social_info(content_rows)
    lines.append(f"- Proposal drafts ready: {proposal_n}" + (" (Approve/Skip cards below)" if proposal_n else ""))
    for j in ready_jobs[:3]:
        if j["proposal"]:
            lines.append(f"  • {j['title'][:90]} ({j['score']:g}/10) — review before manual submit")
    lines.append(f"- Social HQ drafts ready: {social_n}" + (" (HQ preview cards below; never auto-publish)" if social_n else ""))
    if social_topics:
        lines.append("  • " + "; ".join(social_topics))
    lines.append("")
    lines.append("5) PLATFORM RADAR (curated manual checks; never scrape behind logins)")
    radar_lines = build_platform_radar_lines(config, now=now_eat)
    if radar_lines:
        lines.extend(radar_lines)
    else:
        lines.append("- No platform radar config found; use manual job boards only.")

    overnight_alerts = [a for a in (state.get("overnight_alerts") or []) if isinstance(a, dict)]
    if overnight_alerts:
        lines.append("")
        lines.append("OVERNIGHT QUEUED ALERTS (from night mute)")
        for a in overnight_alerts[-3:]:
            lines.append(f"- {str(a.get('workflow') or 'workflow')}: {str(a.get('message') or '')[:180]}")

    lines.append("")
    lines.append("Schedule: flash radar runs 06:00-20:00 EAT silently unless score>=8 job or urgent Gmail. Night mute 20:00-05:00 EAT.")
    return "\n".join(lines).strip()


def _marker_date(path: Path) -> str:
    try:
        if not path.exists():
            return ""
        raw = path.read_text(encoding="utf-8", errors="replace").strip()
        if not raw:
            return ""
        if raw.startswith("{"):
            try:
                return str(json.loads(raw).get("date") or "").strip()
            except Exception:
                return ""
        return raw.splitlines()[0].strip()
    except Exception:
        return ""


def morning_already_sent(today: str | None = None, marker_path: Path | None = None, state: dict | None = None) -> bool:
    today = today or eat.eat_date()
    path = marker_path or MORNING_MARKER
    if _marker_date(path) == today:
        return True
    if isinstance(state, dict) and str(state.get("last_morning_date") or "") == today:
        return True
    return False


def mark_morning_sent(today: str | None = None, marker_path: Path | None = None, state: dict | None = None) -> None:
    today = today or eat.eat_date()
    path = marker_path or MORNING_MARKER
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(today + "\n", encoding="utf-8")
    except Exception as e:
        warn(f"Could not write morning marker {path}: {e}")
    if isinstance(state, dict):
        state["last_morning_date"] = today
        state["last_morning_sent_at"] = datetime.now(timezone.utc).isoformat()


def _store_job_in_map(state: dict, info: dict) -> str:
    jid = str(info["item_id"])
    jmap = state.get("job_action_map") if isinstance(state.get("job_action_map"), dict) else {}
    jmap[jid] = {
        "key": info["key"], "legacy_key": info["legacy_key"], "url": info["url"],
        "title": info["title"][:120], "platform": info["platform"][:60], "track": info["track"][:60],
    }
    state["job_action_map"] = {k: v for k, v in list(jmap.items())[-500:]}
    return jid


def job_proposal_card(job: dict) -> str:
    return format_for_channel(
        f"[{job['track'] or 'track'} | {job['score']:g}/10] {job['title']}\n"
        f"Platform: {job['platform']}\n"
        f"URL: {job['url'] or '(no url)'}\n"
        f"Missing: {job['missing']}\n\n"
        f"Draft cover letter (review before sending):\n{job['proposal'][:2800]}\n\n"
        "Manual action only: review/edit and submit yourself. No auto-apply.",
        "telegram_private",
    )


def run_morning(now=None, *, wait=True, sleep_fn=None, send_fn=None, send_content_fn=None) -> int:
    now_eat = eat.to_eat(now)
    if wait:
        before = now_eat
        now_eat = eat.wait_for_morning_window(now_eat, sleep_fn=sleep_fn or time.sleep)
        if now_eat != before:
            log("Morning cron started early; waited for 05:00 EAT window.")
    window = eat.eat_window(now_eat)
    if window != eat.WINDOW_MORNING:
        log(f"Morning package outside 05:00-06:00 EAT ({window}); deferring silently.")
        return 0
    today = eat.eat_date(now_eat)
    state = st.load_state()
    if morning_already_sent(today, MORNING_MARKER, state):
        log(f"Morning package already sent for {today}; skipping duplicate.")
        return 0
    text = build_morning_package(now_eat, state=state)
    send = send_fn or st.send_message
    if not send(format_for_channel(text, "telegram_private"), disable_notification=False, now=now_eat):
        warn("Morning package not sent; marker not written (retry allowed).")
        return 0
    mark_morning_sent(today, MORNING_MARKER, state)
    log(f"MORNING_SENT_THIS_RUN=1 date={today}")
    flag = (os.getenv("MORNING_SENT_FLAG_FILE") or "").strip()
    if flag:
        try:
            Path(flag).write_text("1", encoding="utf-8")
        except Exception:
            pass
    # Ready proposals: approval cards (manual submit only).
    ready = select_ready_jobs(read_csv(JOB_TRACKER), state, limit=5)
    alerted = set(state.get("alerted_jobs", []) if isinstance(state.get("alerted_jobs"), list) else [])
    for job in ready:
        if not job["proposal"]:
            continue
        jid = _store_job_in_map(state, job)
        try:
            ok_card = send(
                job_proposal_card(job), reply_markup=st.job_keyboard(jid),
                disable_notification=False, now=now_eat,
            )
        except Exception as e:
            warn(f"Proposal card send failed: {e}")
            ok_card = False
        if ok_card:
            alerted.add(job["key"])
            alerted.add(job["legacy_key"])
    state["alerted_jobs"] = sorted([a for a in alerted if a])[-500:]
    # Social HQ preview cards (draft only; never auto-publish).
    try:
        (send_content_fn or st.send_content)(disable_notification=False, now=now_eat)
    except Exception as e:
        warn(f"Social HQ preview step failed (non-fatal): {e}")
    # Mark actionable Gmail as surfaced so flash does not duplicate; clear overnight queues.
    buckets = fi.triage_gmail_items(load_json(DAILY_EMAILS, []))
    handled = set(state.get("alerted_gmail", []) if isinstance(state.get("alerted_gmail"), list) else [])
    for b in ("MONEY_CLIENT", "INTERVIEW_INVITE", "LEARNING_GRANT"):
        for it in buckets.get(b, [])[:3]:
            handled.add(gmail_item_key(it))
    state["alerted_gmail"] = sorted(handled)[-500:]
    state["overnight_jobs"] = []
    state["overnight_alerts"] = []
    try:
        st.save_state(state)
    except Exception as e:
        warn(f"Could not save telegram state: {e}")
    return 0


def run_flash(now=None, *, send_fn=None) -> int:
    now_eat = eat.to_eat(now)
    window = eat.eat_window(now_eat)
    if window == eat.WINDOW_NIGHT_MUTE:
        log("Night mute active; flash radar silent (items queued for 05:00 EAT package).")
        return 0
    if window != eat.WINDOW_FLASH:
        log(f"Flash radar outside 06:00-20:00 EAT ({window}); silent.")
        return 0
    state = st.load_state()
    job_rows = read_csv(JOB_TRACKER)
    emails = load_json(DAILY_EMAILS, [])
    if not isinstance(emails, list):
        emails = []
    trig = evaluate_flash_triggers(job_rows, emails, state, now=now_eat)
    if not trig["alert"]:
        log("Flash radar silent: no new score>=8 job or urgent Gmail trigger.")
        return 0
    send = send_fn or st.send_message
    alerted = set(state.get("alerted_jobs", []) if isinstance(state.get("alerted_jobs"), list) else [])
    flash_alerted = set(state.get("flash_alerted_jobs", []) if isinstance(state.get("flash_alerted_jobs"), list) else [])
    changed = False
    for job in trig["jobs"]:
        jid = _store_job_in_map(state, job)
        msg = (
            f"⚡ FLASH: HIGH-SCORE JOB ({job['score']:g}/10)\n"
            f"{job['title']}\nPlatform: {job['platform']} | Track: {job['track']}\n"
            f"URL: {job['url'] or '(no url)'}\nMissing: {job['missing']}\n"
            "Draft ready — review/edit and submit manually. No auto-apply."
        )
        ok = send(
            format_for_channel(msg, "telegram_private"),
            reply_markup=st.job_keyboard(jid),
            disable_notification=True,
            now=now_eat,
        )
        if ok:
            alerted.add(job["key"]); alerted.add(job["legacy_key"])
            flash_alerted.add(job["key"]); flash_alerted.add(job["legacy_key"])
            changed = True
    if trig["gmails"]:
        lines = [f"⚡ FLASH: URGENT GMAIL ({len(trig['gmails'])})"]
        for it in trig["gmails"]:
            subj = _html_escape_plain(fi.clean_text(str(it.get("subject") or ""), 100).strip() or "(no subject)")
            frm = _html_escape_plain(fi.clean_text(str(it.get("from") or ""), 50).strip())
            lines.append(
                f"• [{it.get('bucket')}] {subj} — {frm}"
            )
            snip = _html_escape_plain(fi.clean_text(str(it.get("snippet") or ""), 140).strip())
            if snip:
                lines.append(f"  {snip}")
        lines.append("Review and reply manually. No auto-send.")
        ok = send(format_for_channel("\n".join(lines), "telegram_private"), disable_notification=True, now=now_eat)
        if ok:
            handled = set(state.get("alerted_gmail", []) if isinstance(state.get("alerted_gmail"), list) else [])
            for it in trig["gmails"]:
                handled.add(it["_key"])
            state["alerted_gmail"] = sorted(handled)[-500:]
            changed = True
    if changed:
        state["alerted_jobs"] = sorted([a for a in alerted if a])[-500:]
        state["flash_alerted_jobs"] = sorted([a for a in flash_alerted if a])[-500:]
        try:
            st.save_state(state)
        except Exception as e:
            warn(f"Could not save telegram state: {e}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["morning", "flash"], default=(os.getenv("RUN_MODE") or "morning").strip().lower())
    args = ap.parse_args(argv)
    if args.mode == "flash":
        return run_flash()
    return run_morning()


if __name__ == "__main__":
    raise SystemExit(main())





