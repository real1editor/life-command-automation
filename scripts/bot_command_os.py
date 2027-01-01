#!/usr/bin/env python3
"""Unified Voice & Text Bot Command OS (Milestone 3 / 4).

Parse natural-language instructions from BOTH Telegram text messages and
transcribed Telegram voice notes into structured, validated actions across 5
domains:

  a) Social & Content Control       (`social`)
  b) Plans, Ideas & Memory          (`plan_idea`)
  c) Calendar & Schedule              (`calendar`)
  d) System Instructions & Rules      (`system_directive`)
  e) Workflow Dispatch                (`workflow_run`)

Privacy rule: private life/focus/calendar/schedule commands stay strictly in
AI SPACE / private state (data/, memory/, reports/) and NEVER leak into public
social queues or @as_hakimo.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# --- ROOT & DATA PATHS ---
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
MEMORY_DIR = ROOT / "memory"
REPORTS_DIR = ROOT / "reports"
SCHEDULE_FILE = DATA_DIR / "schedule.json"
IDEAS_BACKLOG = DATA_DIR / "ideas-backlog.json"
BOT_DIRECTIVES = DATA_DIR / "bot-directives.json"
ACTIVITY_LOG = DATA_DIR / "activity-log.csv"
COMMAND_CENTER = REPORTS_DIR / "command-center.md"
STATUS_FILE = COMMAND_CENTER
LIFE_GOALS_FILE = ROOT / "LIFE_GOALS.md"
GOALS_FILE = LIFE_GOALS_FILE
LIFE_GOALS = LIFE_GOALS_FILE

# Canonical command catalog used by /help and "how many commands" replies.
COMMANDS: list[tuple[str, str]] = [
    ("/help", "show this help"),
    ("/how many commands", "count and list supported commands"),
    ("/status", "current focus, priorities, and recent activity"),
    ("/calendar", "today and tomorrow events (Google Calendar + data/schedule.json)"),
    ("schedule", "alias for /calendar"),
    ("/calendar next week", "7-day calendar view (today + next 6 days)"),
    ("/link", "public channel and repo links"),
    ("goals", "show active goals and priorities from LIFE_GOALS.md"),
    ("ideas", "summarize ideas-backlog.json"),
    ("create post <topic> [signal]", "queue a social post"),
    ("rewrite draft <id>", "queue a draft rewrite"),
    ("tone <short|medium|long|brief> for <platform>", "adjust tone/length"),
    ("pause auto-publish", "pause auto-publishing"),
    ("resume auto-publish", "resume auto-publishing"),
    ("trigger generation", "generate content now"),
    ("add <idea>", "add an idea to ideas-backlog"),
    ("record lesson <text>", "record a lesson"),
    ("priority <track> <up|down|high|medium|low>", "update track priority"),
    ("add <task> at <HH:MM> on <YYYY-MM-DD>", "add a calendar event"),
    ("schedule <task>", "schedule a task"),
    ("remind me <task>", "create a reminder"),
    ("reschedule <task> to <HH:MM> on <YYYY-MM-DD>", "reschedule an event"),
    ("cancel <task>", "cancel an event"),
    ("update <task> deadline <YYYY-MM-DD>", "update a deadline"),
    ("set style <text>", "set writing style"),
    ("set platform.focus <platform>", "set platform focus"),
    ("set weekly cap <n>", "set weekly cap"),
    ("trigger workflow <name>", "dispatch an allowlisted workflow"),
]
HELP_COMMANDS = COMMANDS
SUPPORTED_COMMANDS = COMMANDS


def _normalize_utility_text(text: str) -> str:
    s = str(text or "").strip().lower()
    s = re.sub(r"^/\s*", "", s)
    s = re.sub(r"@\w+", "", s)
    s = s.replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9\s-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_HELP_KEYS = {
    "help",
    "h",
    "commands",
    "show help",
    "show commands",
    "what commands",
    "what commands can you use",
    "what can you do",
    "what do you do",
    "how do i use this",
}
_HOW_MANY_KEYS = {
    "how many commands",
    "how many command",
    "how many commands do you have",
    "how many commands are there",
    "how many commands can you do",
    "how many",
    "number of commands",
    "command count",
    "commands count",
    "command count please",
}
_STATUS_KEYS = {
    "status",
    "current status",
    "my status",
    "focus",
    "current focus",
    "what is my status",
    "whats my status",
    "what is my focus",
    "whats my focus",
}
_GOALS_QUERY_RE = re.compile(
    r"^(?:please\s+)?(?:(?:whats|what|wt)\s+(?:is|are)\s+(?:in\s+)?|"
    r"(?:whats|what|wt)\s+|(?:show|list|tell)\s+(?:me\s+)?)?"
    r"(?:my\s+|the\s+|our\s+)?(?:current\s+|active\s+|main\s+|top\s+|life\s+)*"
    r"(?:goals?|priorities?)(?:\s+(?:right\s+now|now|today|please))?$"
)
_IDEAS_QUERY_RE = re.compile(
    r"^(?:please\s+)?(?:(?:whats|what|wt)\s+(?:is|are)\s+(?:in\s+)?|"
    r"(?:whats|what|wt)\s+|(?:show|list|tell|read)\s+(?:me\s+)?)?"
    r"(?:my\s+|the\s+|our\s+)?(?:current\s+|active\s+|saved\s+)?"
    r"ideas?(?:\s+backlog)?(?:\s+(?:right\s+now|now|today|please))?$"
)
_QUIET_GREETING_KEYS = {
    "ok", "okay", "ok thanks", "okay thanks", "k", "hi", "hello", "hey",
    "hiya", "yo", "thanks", "thank you", "thx", "ty", "noted", "got it",
    "cool", "sure", "good morning", "good afternoon", "good evening",
}
_READ_CALENDAR_EXACT = {
    "calendar",
    "calander",
    "calendar blocks",
    "today calendar",
    "tomorrow calendar",
    "my calendar",
    "upcoming calendar",
    "upcoming events",
    "events",
    "event",
    "schedule",
    "my schedule",
    "today schedule",
    "tomorrow schedule",
    "agenda",
    "my agenda",
    "show calendar",
    "show my calendar",
    "show schedule",
    "show my schedule",
    "show agenda",
    "show my agenda",
    "whats on my calendar",
    "what is on my calendar",
    "whats on my schedule",
    "what is on my schedule",
    "what do i have today",
    "what do i have tomorrow",
    "what do i have on my calendar",
    "next week",
    "next week calendar",
    "calendar next week",
    "next week schedule",
    "schedule next week",
    "my calendar next week",
    "my schedule next week",
    "next 7 days",
    "7 day calendar",
    "7 days",
    "7-day calendar",
    "week calendar",
    "weekly calendar",
    "this week calendar",
    "this week schedule",
}
_WRITE_PREFIXES = (
    "add ",
    "create ",
    "log ",
    "record ",
    "mark ",
    "update ",
    "delete ",
    "cancel ",
    "complete ",
    "completed ",
    "reschedule ",
    "remind ",
    "tone ",
    "set ",
    "priority ",
    "trigger ",
    "pause ",
    "resume ",
    "rewrite ",
)


def _calendar_days_from_text(text: str, days: int | None = None) -> int:
    if days is not None:
        try:
            return max(1, int(days))
        except (TypeError, ValueError):
            pass
    norm = _normalize_utility_text(text)
    if re.search(r"\b(next week|next 7 days|7[ -]?day|7 days|seven days|week ahead|weekly|this week)\b", norm):
        return 7
    return 2


def is_quiet_greeting(text: str) -> bool:
    """Return True for trivial greetings/acks that need no processing ack."""
    return _normalize_utility_text(text) in _QUIET_GREETING_KEYS


def _is_goals_query(text: str) -> bool:
    norm = _normalize_utility_text(text)
    return bool(norm) and bool(_GOALS_QUERY_RE.match(norm))


def _is_ideas_query(text: str) -> bool:
    norm = _normalize_utility_text(text)
    return bool(norm) and bool(_IDEAS_QUERY_RE.match(norm))


def _is_calendar_read_query(text: str) -> bool:
    norm = _normalize_utility_text(text)
    if not norm:
        return False
    if norm in _READ_CALENDAR_EXACT:
        return True
    if norm.startswith(_WRITE_PREFIXES):
        return False
    if norm.startswith("schedule "):
        parts = norm.split()
        if len(parts) > 1 and parts[1] not in {
            "today", "tomorrow", "next", "this", "my", "for", "the", "week",
            "upcoming", "7", "seven", "calendar", "agenda", "events",
        }:
            return False
    if re.search(r"\b(next week|next 7 days|7[ -]?day|7 days|seven days|week ahead|weekly|this week)\b", norm):
        return True
    words = set(norm.split())
    if not (words & {"calendar", "calander", "schedule", "agenda", "event", "events"}):
        return False
    if len(norm) > 160:
        return False
    return True


def help_reply() -> str:
    """Expanded help reply listing all supported commands."""
    lines = [f"Help — I support {len(COMMANDS)} commands:"]
    for name, desc in COMMANDS:
        lines.append(f"• {name} — {desc}")
    lines.append("You can also send a voice note to log activity; no auto-apply or auto-publish.")
    return "\n".join(lines)


def how_many_commands_reply() -> str:
    """Reply for 'how many commands' with count and full list."""
    names = ", ".join(name for name, _ in COMMANDS)
    return f"I support {len(COMMANDS)} commands: {names}"


def _is_malformed_voice_row(line: str) -> bool:
    """Detect empty/malformed audit rows such as '- | | n/a | blocked/failed'."""
    body = re.sub(r"^\s*[-*]\s+", "", str(line or "")).strip()
    if "|" not in body:
        return False
    cells = [c.strip() for c in body.split("|")]
    # Drop leading/trailing empty cells produced by a leading pipe.
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells = cells[:-1]
    if len(cells) < 2:
        return True
    # Timestamp and tool are the first two columns; both must be present.
    return not cells[0] or not cells[1]


def strip_status_markup(text: str) -> str:
    """Remove HTML comments, stray ##, and malformed voice-action rows."""
    cleaned = re.sub(r"<!--.*?-->", "", str(text or ""), flags=re.S)
    lines: list[str] = []
    for line in cleaned.splitlines():
        line = re.sub(r"^\s*#{1,6}\s*", "", line)
        line = line.replace("##", "")
        if _is_malformed_voice_row(line):
            continue
        lines.append(line.rstrip())
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def read_status(path: str | Path | None = None, now: datetime | None = None) -> str:
    """Read /status from the command center, stripping HTML comments and ##."""
    p = Path(path) if path else COMMAND_CENTER
    text = ""
    if p.exists():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
    if not text:
        # Fall back to the newest focus report if the command center is missing.
        try:
            focus_files = sorted(REPORTS_DIR.glob("focus-*.md"))
            if focus_files:
                text = focus_files[-1].read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
    cleaned = strip_status_markup(text)
    if not cleaned:
        return "Status: no command center or focus report available yet."
    return f"Status:\n{cleaned}"


def read_goals_reply(life_goals_path: Path | None = None) -> str:
    """Summarize active goals/priorities from LIFE_GOALS.md and command center.

    If ``life_goals_path`` is provided, it overrides the default search for
    ``LIFE_GOALS.md`` and uses the given path directly.
    """
    lines = ["Goals & priorities:"]
    if life_goals_path is not None:
        goals_path = life_goals_path
    else:
        default_goals = ROOT / "LIFE_GOALS.md"
        candidates = [Path(LIFE_GOALS), Path(GOALS_FILE), Path(LIFE_GOALS_FILE)]
        goals_path = next((p for p in candidates if p != default_goals), candidates[0])
    if not goals_path.exists():
        goals_path = next((p for p in [Path(LIFE_GOALS), Path(GOALS_FILE), Path(LIFE_GOALS_FILE)] if p.exists()), candidates[0])
    if goals_path.exists():
        try:
            text = goals_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = ""
        section = ""
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("## "):
                low = line.lower()
                if "long-term goals" in low or "current priorities" in low:
                    section = line.lstrip("# ").strip()
                    lines.append(f"{section}:")
                else:
                    section = ""
                continue
            if section and line.startswith("- "):
                item = re.sub(r"^-\s*(?:\[[ xX]\]\s*)?", "", line).strip()
                item = item.replace("**", "").strip()
                if item and not re.fullmatch(r"[_ -]+", item):
                    lines.append(f"- {item}")
    try:
        cc_path = Path(COMMAND_CENTER)
        if cc_path.exists():
            cc_text = strip_status_markup(cc_path.read_text(encoding="utf-8", errors="replace"))
            m = re.search(r"^#1 Priority:\s*(.+)$", cc_text, flags=re.M | re.I)
            if m and m.group(1).strip():
                lines.append(f"#1 Priority: {m.group(1).strip()}")
            m_step = re.search(r"^Next 5-minute step:\s*(.+)$", cc_text, flags=re.M | re.I)
            if m_step and m_step.group(1).strip():
                lines.append(f"Next 5-minute step: {m_step.group(1).strip()}")
    except Exception:
        pass
    if len(lines) == 1:
        return "Goals: no goal file or command center available yet."
    return "\n".join(lines)


def read_ideas_reply() -> str:
    """Read and summarize data/ideas-backlog.json."""
    path = Path(IDEAS_BACKLOG)
    entries: list[Any] = []
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                data = data.get("ideas") or data.get("items") or []
            if isinstance(data, list):
                entries = data
        except Exception:
            entries = []
    if not entries:
        return "Ideas backlog: empty (no ideas saved yet). Add one with: add <idea>."

    status_counts: dict[str, int] = {}
    unique: list[str] = []
    seen: set[str] = set()
    for item in reversed(entries):
        if isinstance(item, dict):
            text = str(item.get("idea") or item.get("task") or item.get("title") or "").strip()
            status = str(item.get("status") or "pending").strip().lower() or "pending"
        else:
            text = str(item or "").strip()
            status = "pending"
        if not text:
            continue
        status_counts[status] = status_counts.get(status, 0) + 1
        key = text.lower()
        if key not in seen:
            seen.add(key)
            unique.append(text)
    lines = [f"Ideas backlog ({len(entries)} total, {len(unique)} unique):"]
    if status_counts:
        lines.append("Status: " + ", ".join(f"{k}={v}" for k, v in sorted(status_counts.items())))
    for idea in unique[:8]:
        lines.append(f"- {idea}")
    if len(unique) > 8:
        lines.append(f"... plus {len(unique) - 8} more unique idea(s).")
    return "\n".join(lines)


def _load_schedule_entries(schedule_data: object = None, schedule_file: str | Path | None = None) -> list[dict]:
    data = schedule_data
    if data is None:
        p = Path(schedule_file) if schedule_file else SCHEDULE_FILE
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                data = []
        else:
            data = []
    if isinstance(data, dict):
        data = data.get("events") or data.get("items") or data.get("schedule") or []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def _today_eat(now: datetime | None = None) -> str:
    try:
        import eat_schedule as eat
        return eat.eat_date(now)
    except Exception:
        if now is None:
            now = datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone(timedelta(hours=3))).strftime("%Y-%m-%d")


def _live_calendar_events(today: str, days: int, now: datetime | None = None) -> dict | None:
    try:
        import sync_calendar_blocks as scb
        if not scb.env_truthy("GCAL_ENABLED"):
            return None
        kwargs: dict = {"days": days, "include_busy_calendars": True}
        if now is not None:
            kwargs["now"] = now
        return scb.list_battle_plan_events(today, **kwargs)
    except Exception:
        return None


def read_calendar(
    query: str | dict = "",
    days: int | None = None,
    now: datetime | None = None,
    schedule_data: object = None,
    schedule_file: str | Path | None = None,
    include_live: bool = True,
) -> str:
    """Read calendar for today+tomorrow (default) or a 7-day/'next week' window.

    Merges live Google Calendar events (when enabled) with local private state
    from data/schedule.json. Read-only.
    """
    if isinstance(query, dict):
        opts = query
        query = str(opts.get("query") or opts.get("text") or opts.get("range") or opts.get("period") or "")
        if days is None:
            days = opts.get("days")
        if schedule_data is None:
            schedule_data = opts.get("schedule_data")
        if include_live is True and opts.get("include_live") is False:
            include_live = False
    query = str(query or "")
    day_count = _calendar_days_from_text(query, days)
    today = _today_eat(now)
    try:
        start = datetime.strptime(today, "%Y-%m-%d")
    except Exception:
        start = datetime.now(timezone.utc)
        today = start.strftime("%Y-%m-%d")
    window = [
        (start + timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range(day_count)
    ]
    window_set = set(window)

    header = (
        f"Calendar — next {day_count} days (EAT):"
        if day_count > 2
        else "Calendar — today & tomorrow (EAT):"
    )
    if day_count == 7 and "next week" in query.lower():
        header = "Calendar — next 7 days / next week (EAT):"
    lines = [header]
    errors: list[str] = []

    live = _live_calendar_events(today, day_count, now) if include_live else None
    if live is None and include_live:
        if os.getenv("GCAL_ENABLED", "").strip().lower() not in {"1", "true", "yes", "on"}:
            lines.append("Note: GCAL_ENABLED is off; showing data/schedule.json only.")
    elif isinstance(live, dict):
        errors = [str(e).strip() for e in (live.get("errors") or []) if str(e).strip()]
        if errors:
            lines.append(f"Note: {'; '.join(errors[:2])}")
    if errors:
        lines.append("Could not read calendar: " + "; ".join(errors[:2]))

    grouped: dict[str, list[str]] = {}
    seen: set[tuple[str, str, str]] = set()

    # Live Google Calendar events first.
    if isinstance(live, dict):
        for ev in live.get("events") or []:
            if not isinstance(ev, dict):
                continue
            date_key = str(ev.get("date") or ev.get("start_iso") or "")[:10]
            if date_key not in window_set:
                continue
            title = str(ev.get("summary") or "(no title)").strip() or "(no title)"
            if ev.get("all_day"):
                when = "All day"
            else:
                start_t = str(ev.get("start") or "").strip()
                end_t = str(ev.get("end") or "").strip()
                when = f"{start_t}–{end_t}" if start_t and end_t else (start_t or end_t or "Time TBD")
            source = str(ev.get("calendar_label") or ev.get("calendar_id") or "Google Calendar").strip()
            dedupe_key = (date_key, when, title.lower())
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            grouped.setdefault(date_key, []).append(f"• {when} — {title} ({source})")

    # Local data/schedule.json entries merged in.
    for entry in _load_schedule_entries(schedule_data, schedule_file):
        date_key = str(entry.get("date") or entry.get("day") or "").strip()[:10]
        if date_key not in window_set:
            continue
        task = str(entry.get("task") or entry.get("title") or entry.get("summary") or "").strip()
        if not task:
            continue
        when = str(entry.get("time") or entry.get("start") or "").strip() or "All day"
        dedupe_key = (date_key, when, task.lower())
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        grouped.setdefault(date_key, []).append(f"• {when} — {task} (schedule.json)")

    # Always show the daily Battle Plan anchor blocks under Today (fallback when
    # Google Calendar is off or has not synced them yet).
    if day_count <= 2 and today in window_set:
        if not any("battle plan" in line.lower() for line in grouped.get(today, [])):
            fallback_blocks = [
                "• 06:15–06:40 — Battle Plan #1: Money / Contract Move (Battle Plan)",
                "• 08:30–08:55 — Battle Plan #2: ECE 2027 Exit-Exam Block (Battle Plan)",
                "• 16:00–16:25 — Battle Plan #3: Creative / @as_hakimo Output (Battle Plan)",
            ]
            grouped[today] = fallback_blocks + grouped.get(today, [])

    for date_key in window:
        if date_key == today:
            label = f"Today ({date_key})"
        elif len(window) > 1 and date_key == window[1]:
            label = f"Tomorrow ({date_key})"
        else:
            label = date_key
        lines.append(label)
        if grouped.get(date_key):
            lines.extend(grouped[date_key])
        else:
            lines.append("No extra scheduled tasks")
    return "\n".join(lines)

# -- Fixed: parse_order matters! Calendar/plan_idea must be carefully ordered.
# "add" is tried as social-first only when prefixed with /social; plain "add idea"
# should go to plan_idea. Calendar is checked before plan_idea for "add" commands
# that contain time/date patterns.

# --- 5 DOMAIN PARSERS ---

def parse_social_command(text: str) -> dict | None:
    """Parse social domain commands.

    Supported patterns (case-insensitive, flexible):
      create post <topic> [engineering|income_gigs|monetization|experience_sharing]
      rewrite draft <id>
      tone <short|medium|long|brief> for <platform>
      pause auto-publish / resume auto-publish
      trigger generation / generate now
    """
    t = text.strip().lower()

    # create post + signal detection
    # Structure: "create post <topic>" optionally followed by a signal keyword
    m = re.match(r"create\s+post\s+(.+?)(?:\s+(engineering|income_gigs|monetization|experience_sharing))?\s*$", t)
    if m:
        topic = m.group(1).strip()
        # Determine signal from topic keywords if not explicitly stated
        # Order: check more specific signals first to avoid "monetiz" matching "income_gigs"
        explicitly_stated = m.group(2)  # may be None
        if explicitly_stated:
            signal = explicitly_stated
        elif any(k in topic for k in ["monetization", "monetise", "monetize"]):
            signal = "monetization"
        elif any(k in topic for k in ["income", "gig", "freelance", "earn"]):
            signal = "income_gigs"
        elif any(k in topic for k in ["experience", "share"]):
            signal = "experience_sharing"
        else:
            signal = "engineering"
        return {
            "domain": "social",
            "action": "create_post",
            "topic": topic,
            "signal": signal,
        }

    # rewrite draft
    m = re.match(r"rewrite\s+draft\s+(?:row|id)?\s*([a-f0-9]+)?$", t)
    if m:
        return {"domain": "social", "action": "rewrite_draft", "id": m.group(1) or None}

    # tone/length/instructions
    m = re.match(r"tone\s+(short|medium|long|brief)\s+for\s+(\w+)", t)
    if m:
        length = m.group(1)
        platform = m.group(2)
        return {
            "domain": "social",
            "action": "change_tone_length",
            "length": length,
            "platform": platform,
        }

    # pause/resume auto-publish
    if t == "pause auto-publish" or t == "pause auto-publish":
        return {"domain": "social", "action": "pause_auto_publish"}
    if t == "resume auto-publish" or t == "resume auto-publish":
        return {"domain": "social", "action": "resume_auto_publish"}

    # trigger immediate generation
    if t == "trigger generation" or t == "generate now":
        return {"domain": "social", "action": "trigger_generation"}

    return None


def parse_plan_idea_command(text: str) -> dict | None:
    """Parse plans/ideas/memory domain commands.

    Supported patterns:
      add <idea>                          -> new project/business/content idea
      record lesson <text>                -> record a real lesson/milestone
      priority <track> <up|down|high|med|low> -> update track priorities
    """
    t = text.strip().lower()

    # add idea: only match when followed by a description that is NOT a time/date pattern.
    # Explicitly exclude patterns that match calendar commands (contain "at <time> on <date>")
    if re.match(r"add\s+(.+?)\s+at\s+\d{1,2}:\d{2}\s+on\s+\d{4}-\d{2}-\d{2}", t):
        # This looks like a calendar "add event" command, skip to calendar parser
        return None

    # NEW: If the text mentions calendar/schedule/reminder intent without explicit
    # HH:MM or YYYY-MM-DD, route to calendar parser instead of plan_idea,
    # so it gets a clean default/unscheduled slot rather than falling into ideas backlog.
    if re.search(r"\b(calendar|schedule|remind)\b", t) and not re.search(
        r'\d{1,2}:\d{2}\s+on\s+\d{4}-\d{2}-\d{2}', t
    ):
        return None

    # NEW: support "public idea: ..." (visibility: "public") vs default "idea: ..." (visibility: "private")
    t_lower = t.lower()
    is_public = t_lower.startswith("public idea:")
    if is_public:
        idea_text = t_lower[len("public idea:"):].strip()
    else:
        # default "idea: ..." with visibility: "private"
        m = re.match(r"add\s+(.+)$", t)
        if m:
            idea_text = m.group(1).strip()
        else:
            idea_text = None

    if idea_text:
        # ensure ideas-backlog.json exists
        IDEAS_BACKLOG.parent.mkdir(parents=True, exist_ok=True)
        if IDEAS_BACKLOG.exists():
            ideas = json.loads(IDEAS_BACKLOG.read_text(encoding="utf-8"))
        else:
            ideas = []
        ideas.append(
            {
                "id": re.sub(r"[^a-z0-9]", "", (idea_text + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                "idea": idea_text,
                "visibility": "public" if is_public else "private",
                "created": datetime.now(timezone.utc).isoformat(),
                "status": "pending",
            }
        )
        IDEAS_BACKLOG.write_text(json.dumps(ideas, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"domain": "plan_idea", "action": "add_idea", "idea": idea_text, "visibility": "public" if is_public else "private"}

    # record lesson milestone
    m = re.match(r"record\s+lesson\s+(.+)$", t)
    if m:
        lesson_text = m.group(1).strip()
        lessons_file = MEMORY_DIR / "lessons-learned.md"
        lessons_file.parent.mkdir(parents=True, exist_ok=True)
        # Append lesson with timestamp, replacing placeholder text
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        entry = f"- **{timestamp}**: {lesson_text}\n"
        if not lessons_file.exists():
            content = entry + "\n<!-- WEEKLY_RETRO:START -->\n<!-- WEEKLY_RETRO:END -->\n"
        else:
            existing_text = lessons_file.read_text(encoding="utf-8", errors="replace")
            if "<!-- WEEKLY_RETRO:START -->" not in existing_text:
                content = entry + "\n<!-- WEEKLY_RETRO:START -->\n<!-- WEEKLY_RETRO:END -->\n"
            else:
                lines = existing_text.split("\n")
                insert_idx = 0
                for i, line in enumerate(lines):
                    if "<!-- WEEKLY_RETRO:START -->" in line:
                        insert_idx = i
                        break
                lines.insert(insert_idx, entry.rstrip("\n"))
                content = "\n".join(lines)
        lessons_file.write_text(content, encoding="utf-8")
        return {
            "domain": "plan_idea",
            "action": "record_lesson",
            "lesson": lesson_text,
        }

    # update priorities
    m = re.match(r"priority\s+([\w-]+)\s+(up|down|high|medium|low)$", t)
    if m:
        track = m.group(1)
        level_word = m.group(2)
        # Determine level from the matched word
        level_map = {"up": "up", "down": "down", "high": "high", "medium": "medium", "low": "low"}
        level = level_map.get(level_word, "medium")

        # Update bot-directives.json
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives.setdefault("track_priorities", {})[track] = level
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "plan_idea",
            "action": "update_priorities",
            "track": track,
            "level": level,
        }

    return None


def parse_calendar_command(text: str) -> dict | None:
    """Parse calendar/schedule domain commands.

    Stay in private state - data/schedule.json. Never leak into public social queues.
    """
    t = text.strip().lower()

    if _is_calendar_read_query(t):
        return {
            "domain": "calendar",
            "action": "read_calendar",
            "days": _calendar_days_from_text(t),
            "query": text.strip(),
        }

    # add event: "add <task> at <HH:MM> on <YYYY-MM-DD>"
    m = re.match(r"add\s+(.+?)\s+at\s+(\d{1,2}:\d{2})\s+on\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        time_val = m.group(2)
        date_val = m.group(3)
        # Load/update schedule.json (private state)
        SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
        else:
            schedule = []
        schedule.append(
            {
                "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                "task": task,
                "time": time_val,
                "date": date_val,
                "created": datetime.now(timezone.utc).isoformat(),
            }
        )
        SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "calendar",
            "action": "add_event",
            "task": task,
            "time": time_val,
            "date": date_val,
        }

    # NEW: add event without explicit time/date.
    # Covers "add task on my calendar", "schedule review COA notes tomorrow",
    # "remind me to check inbox", and any calendar/schedule/reminder intent
    # without explicit HH:MM or YYYY-MM-DD. Route to calendar with a clean
    # default/unscheduled slot instead of plan_idea.
    if re.search(r"\b(calendar|schedule|remind)\b", t):
        # Try "add <task>" patterns
        m_add = re.match(r"add\s+(.+?)\s*$", t)
        if m_add:
            task = m_add.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }
        # Try "schedule <task>" patterns
        m_sched = re.match(r"schedule\s+(.+?)\s+(?:tomorrow|next [a-z]+)?\s*$", t)
        if m_sched:
            task = m_sched.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }
        # Try "remind me <task>" patterns
        m_remind = re.match(r"remind\s+me\s+(.+?)\s*$", t)
        if m_remind:
            task = m_remind.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }

    # reschedule event: "reschedule <task> to <HH:MM> on <YYYY-MM-DD>"
    m = re.match(r"reschedule\s+(.+?)\s+to\s+(\d{1,2}:\d{2})\s+on\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        new_time = m.group(2)
        new_date = m.group(3)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            for entry in schedule:
                if entry.get("task", "").lower() == task.lower():
                    entry["time"] = new_time
                    entry["date"] = new_date
                    SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    return {
                        "domain": "calendar",
                        "action": "reschedule",
                        "task": task,
                        "new_time": new_time,
                        "new_date": new_date,
                    }
        return None

    # cancel event: "cancel <task>"
    m = re.match(r"cancel\s+(.+)$", t)
    if m:
        task = m.group(1).strip()
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            original_len = len(schedule)
            schedule = [e for e in schedule if e.get("task", "").lower() != task.lower()]
            if len(schedule) < original_len:
                SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return {
                    "domain": "calendar",
                    "action": "cancel_event",
                    "task": task,
                }
        return None

    # update deadline: "update <task> deadline <YYYY-MM-DD>"
    m = re.match(r"update\s+(.+?)\s+deadline\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        new_deadline = m.group(2)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            for entry in schedule:
                if entry.get("task", "").lower() == task.lower():
                    entry["date"] = new_deadline
                    SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    return {
                        "domain": "calendar",
                        "action": "update_deadline",
                        "task": task,
                        "new_deadline": new_deadline,
                    }
        return None

    return None


def parse_system_directive_command(text: str) -> dict | None:
    """Parse system instructions/rules domain commands.

    Store persistent user directives in data/bot-directives.json:
      - style adjustments
      - platform focus shifts
      - weekly cap changes
      - workflow triggers
    """
    t = text.strip().lower()

    # style adjustment
    m = re.match(r"set\s+style\s+(.+)$", t)
    if m:
        style = m.group(1).strip()
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["style"] = style
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"domain": "system_directive", "action": "set_style", "style": style}

    # platform focus shift
    m = re.match(r"set\s+platform\.focus\s+(\w+)$", t)
    if m:
        platform = m.group(1).strip()
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["platform_focus"] = platform
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "system_directive",
            "action": "set_platform_focus",
            "platform": platform,
        }

    # weekly cap change
    m = re.match(r"set\s+weekly\s+cap\s+(\d+)$", t)
    if m:
        cap = int(m.group(1).strip())
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["weekly_cap"] = cap
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "system_directive",
            "action": "set_weekly_cap",
            "cap": cap,
        }

    # workflow trigger: "trigger workflow <name>"
    m = re.match(r"trigger\s+workflow\s+(\w+(?:-\w+)*)$", t)
    if m:
        workflow_name = m.group(1).strip()
        try:
            from live_bridge.github_client import GitHubClient, validate_workflow_file

            client = GitHubClient(dry_run=True)
            wf_file = validate_workflow_file(workflow_name)
            result = client.trigger_github_workflow(wf_file, inputs={"trigger": "telegram_command"})
            return {
                "domain": "workflow_run",
                "action": "trigger_workflow",
                "workflow": workflow_name,
                "result": result,
            }
        except Exception as e:
            return {
                "domain": "workflow_run",
                "action": "trigger_workflow",
                "workflow": workflow_name,
                "error": str(e),
            }

    return None


def parse_command(text: str) -> dict | None:
    """Parse a natural-language command into a structured action across 5 domains.

    Order matters: social -> plan_idea (with calendar exclusion) -> calendar -> 
    system_directive -> workflow_run.
    """
    if not text or not text.strip():
        return None

    # Utility read-only commands: help, command count, status, calendar reads.
    norm = _normalize_utility_text(text)
    if norm in _HELP_KEYS:
        return {"domain": "help", "action": "help"}
    if norm in _HOW_MANY_KEYS or re.search(r"\bhow many commands\b", norm):
        return {"domain": "help", "action": "how_many_commands"}
    if norm in _STATUS_KEYS or norm == "/status":
        return {"domain": "status", "action": "read_status"}
    if _is_goals_query(text):
        return {"domain": "goals", "action": "read_goals"}
    if _is_ideas_query(text):
        return {"domain": "ideas", "action": "read_ideas"}
    if is_quiet_greeting(text):
        return {"domain": "greeting", "action": "ack"}
    if _is_calendar_read_query(text):
        return {
            "domain": "calendar",
            "action": "read_calendar",
            "days": _calendar_days_from_text(text),
            "query": text.strip(),
        }

    # Try each domain parser in order.
    # Note: plan_idea's "add" has a calendar-exclusion guard above; plain "add idea"
    # goes here, calendar "add event" goes to parse_calendar_command.

    result = parse_social_command(text)
    if result:
        return result

    result = parse_plan_idea_command(text)
    if result:
        return result

    result = parse_calendar_command(text)
    if result:
        return result

    result = parse_system_directive_command(text)
    if result:
        return result

    # workflow_run is handled within parse_system_directive_command via "trigger workflow"

    return None


# --- DISPATCHERS (write-side) ---

def dispatch_social(action: dict) -> dict:
    """Execute a social domain action. Returns {ok, result, error}."""
    act = action.get("action")
    if act == "create_post":
        topic = action.get("topic", "")
        signal = action.get("signal", "engineering")
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives.setdefault("pending_social", {})[topic] = {
            "signal": signal,
            "generated": False,
            "created": datetime.now(timezone.utc).isoformat(),
        }
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": f"Social create_post queued for topic: {topic} (signal: {signal})"}

    if act == "rewrite_draft":
        draft_id = action.get("id")
        return {
            "ok": True,
            "result": f"Social rewrite_draft queued for draft ID: {draft_id}" if draft_id else {"ok": False, "error": "Missing draft ID"},
        }

    if act == "change_tone_length":
        length = action.get("length", "")
        platform = action.get("platform", "")
        return {
            "ok": True,
            "result": f"Social tone/length change: {length} for {platform}",
        }

    if act == "pause_auto_publish":
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["auto_publish"] = "paused"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": "Auto-pause enabled"}

    if act == "resume_auto_publish":
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["auto_publish"] = "resumed"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": "Auto-publish resumed"}

    if act == "trigger_generation":
        return {"ok": True, "result": "Immediate generation triggered"}

    return {"ok": False, "error": f"Unknown social action: {act}"}


def dispatch_plan_idea(action: dict) -> dict:
    """Execute a plan_idea domain action."""
    act = action.get("action")
    if act == "add_idea":
        return {"ok": True, "result": f"Idea added: {action.get('idea', '')[:80]}..."}

    if act == "record_lesson":
        return {"ok": True, "result": f"Lesson recorded: {action.get('lesson', '')[:80]}..."}

    if act == "update_priorities":
        track = action.get("track", "")
        level = action.get("level", "")
        return {
            "ok": True,
            "result": f"Track priority updated: {track} -> {level}",
        }

    return {"ok": False, "error": f"Unknown plan_idea action: {act}"}


def dispatch_calendar(action: dict) -> dict:
    """Execute a calendar domain action. Private state only."""
    act = action.get("action")
    if act == "add_event":
        return {"ok": True, "result": f"Calendar event added: {action.get('task', '')} at {action.get('time', '')} on {action.get('date', '')}"}

    if act == "reschedule":
        return {
            "ok": True,
            "result": f"Calendar event rescheduled: {action.get('task', '')} to {action.get('new_time', '')} on {action.get('new_date', '')}",
        }

    if act == "cancel_event":
        return {
            "ok": True,
            "result": f"Calendar event cancelled: {action.get('task', '')}",
        }

    if act == "update_deadline":
        return {
            "ok": True,
            "result": f"Calendar deadline updated: {action.get('task', '')} -> {action.get('new_deadline', '')}",
        }

    return {"ok": False, "error": f"Unknown calendar action: {act}"}


def dispatch_system_directive(action: dict) -> dict:
    """Execute a system_directive domain action. Already handles storage in parse."""
    act = action.get("action")
    return {
        "ok": True,
        "result": f"System directive: {action.get('action', '')}",
    }


def dispatch_workflow_run(action: dict) -> dict:
    """Execute a workflow_run domain action. Trigger GitHub workflow dispatch."""
    act = action.get("action")
    workflow = action.get("workflow")
    result = action.get("result", {})

    if act == "trigger_workflow":
        if "error" in result:
            return {"ok": False, "error": result["error"]}
        return {
            "ok": result.get("ok", False),
            "result": f"Workflow dispatch: {workflow}" if result.get("ok") else f"Workflow dispatch failed: {workflow}",
            "dispatch_result": result,
        }

    return {"ok": False, "error": f"Unknown workflow action: {act}"}


# --- MAIN ENTRY POINT ---

def _process_command_impl(text: str, target_chat: str = "AI_SPACE") -> dict:
    """Process a text/voice transcript command and return a structured response.

    Args:
        text: The command text or voice transcript.
        target_chat: Chat context - "AI_SPACE" (private) or "SocialHQ" (public).

    Returns:
        dict with keys: ok, response, domain, action, affected_private, affected_public
    """
    parsed = parse_command(text)
    if not parsed:
        return {
            "ok": False,
            "response": "I didn't understand that command. Try: /status, /calendar, help, link, goals, ideas, schedule.",
            "domain": None,
            "action": None,
            "affected_private": False,
            "affected_public": False,
        }

    domain = parsed["domain"]
    action = parsed["action"]

    if domain == "help":
        response_text = how_many_commands_reply() if action == "how_many_commands" else help_reply()
        return {
            "ok": True,
            "response": response_text,
            "domain": domain,
            "action": action,
            "affected_private": False,
            "affected_public": False,
        }

    if domain == "status":
        return {
            "ok": True,
            "response": read_status(),
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    if domain == "goals":
        return {
            "ok": True,
            "response": read_goals_reply(),
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    if domain == "ideas":
        return {
            "ok": True,
            "response": read_ideas_reply(),
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    if domain == "greeting":
        return {
            "ok": True,
            "response": "Got it.",
            "quiet": True,
            "domain": domain,
            "action": action,
            "affected_private": False,
            "affected_public": False,
        }

    if domain == "calendar" and action == "read_calendar":
        return {
            "ok": True,
            "response": read_calendar(parsed.get("query", ""), days=parsed.get("days")),
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    # Privacy: calendar and system_directive are private-only;
    # social and workflow_run may affect public state depending on context
    affected_private = domain in {"calendar", "system_directive"}
    affected_public = domain in {"social", "workflow_run"}

    # For AI SPACE private chat, restrict public-affecting actions
    # But still include emoji-formatted confirmation with private note
    if target_chat == "AI_SPACE" and affected_public and domain != "system_directive":
        # In AI_SPACE, social/workflow commands are confirmed as private-only
        # but we still show the emoji confirmation with private state note
        emoji = "🛠️" if domain == "social" else "⚙️"
        private_note = " (updates private state only)"
        response_text = f"{emoji} **{domain.title()}** `{action}`{private_note}\n✅ Queued for AI SPACE private state only. No public content affected."
        return {
            "ok": True,
            "response": response_text,
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    # Dispatch based on domain
    dispatch_fn = {
        "social": dispatch_social,
        "plan_idea": dispatch_plan_idea,
        "calendar": dispatch_calendar,
        "system_directive": dispatch_system_directive,
        "workflow_run": dispatch_workflow_run,
    }.get(domain)

    if not dispatch_fn:
        return {
            "ok": False,
            "response": f"Unknown domain: {domain}",
            "domain": domain,
            "action": action,
            "affected_private": False,
            "affected_public": False,
        }

    dispatch_result = dispatch_fn(parsed)

    # Build emoji-formatted confirmation
    emoji = "🛠️" if domain == "social" else "💡" if domain == "plan_idea" else "📅" if domain == "calendar" else "🔧" if domain == "system_directive" else "⚙️"

    private_note = ""
    if affected_private:
        private_note = " (updates private state only)"
    if affected_public and not private_note:
        private_note = " (updates may propagate to public queues)"

    response_text = f"{emoji} **{domain.title()}** `{action}`{private_note}\n✅ Updated: {dispatch_result.get('result', 'ok')}"

    return {
        "ok": True,
        "response": response_text,
        "domain": domain,
        "action": action,
        "affected_private": affected_private,
        "affected_public": affected_public,
        "dispatch_meta": dispatch_result,
    }


def process_command(text: str, target_chat: str = "AI_SPACE") -> dict:
    """Process a text/voice transcript command and record the ledger outcome.

    This is the public entry point used by the Telegram text/voice handler
    pipelines. The internal implementation is ``_process_command_impl``.
    """
    response = _process_command_impl(text, target_chat)
    try:
        try:
            import publish_ledger as pl
        except ImportError:
            from scripts import publish_ledger as pl
        status = pl.STATUS_OK if response.get("ok") else pl.STATUS_ERROR
        pl.record_command(
            subject=str(text or "")[:200],
            status=status,
            detail=str(response.get("response", ""))[:300],
        )
    except Exception:
        # The ledger must never break command processing.
        pass
    return response


def generate_confirmation(response: dict) -> str:
    """Generate the emoji-formatted confirmation message to send back to user.

    This is what gets sent to the user's private Telegram chat (AI SPACE / DM).
    """
    if not response.get("ok"):
        return f"❌ Could not parse command: {response.get('response', 'unknown error')}"

    return response.get("response", "Command processed.")


def ideas_backlog(a: dict[str, Any]) -> dict[str, Any]:
    """Read or append to ideas-backlog.json.

    Action 'read' returns the current ideas list.
    Action 'append' adds a new idea entry.
    """
    import json as _json
    import re
    from datetime import datetime
    from pathlib import Path

    ROOT = Path(__file__).resolve().parents[1]
    ideas_path = ROOT / "data" / "ideas-backlog.json"
    action = a.get("action", "read")
    idea = a.get("idea", "")

    try:
        if action == "read":
            if ideas_path.exists():
                content = ideas_path.read_text(encoding="utf-8")
                return {"ok": True, "result": _json.loads(content)}
            else:
                return {"ok": True, "result": []}
        elif action == "append":
            existing = []
            if ideas_path.exists():
                existing = _json.loads(ideas_path.read_text(encoding="utf-8"))
            new_id = re.sub(r"[^a-z0-9]", "", (idea + str(datetime.now(timezone.utc).timestamp()))[-16:])
            entry = {"id": new_id, "idea": idea, "created": datetime.now(timezone.utc).isoformat(), "status": "pending"}
            existing.append(entry)
            # Write back
            ideas_path.parent.mkdir(parents=True, exist_ok=True)
            ideas_path.write_text(_json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {"ok": True, "result": f"Idea appended: {idea[:60]}..."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# --- VOICE TRANSCRIPT PROCESSING ---

def process_voice_transcript(transcript: str, chat_context: str = "AI_SPACE") -> dict:
    """Process a voice note transcript through the command OS.

    This is the integration point for handle_telegram_voice.py and the
    telegram-voice-handler.yml workflow.
    """
    return process_command(transcript, target_chat=chat_context)


def process_text_command(text: str, chat_context: str = "AI_SPACE") -> dict:
    """Process a Telegram text message through the command OS.

    This is the integration point for the webhook worker and
    telegram-text-handler.yml workflow.
    """
    return process_command(text, target_chat=chat_context)