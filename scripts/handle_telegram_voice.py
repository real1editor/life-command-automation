#!/usr/bin/env python3
"""Handle Telegram voice-note commands via Gemini + GitHub state."""
from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from content_safety import format_for_channel
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ACTIVITY = ROOT / "data/activity-log.csv"
GOALS = ROOT / "LIFE_GOALS.md"
COMMAND = ROOT / "reports/command-center.md"
AUDIT = ROOT / "memory/voice-actions.jsonl"
ACT_HEADERS = ["Date", "Area_or_Track", "Planned_Task", "Actual_Outcome", "Status (Done/Partial/Dropped/Missed)", "Energy_or_Focus_Note", "Next_Step"]
ALLOWED_INTENTS = {"read_status", "log_activity", "update_goal", "read_calendar", "unknown", "greeting", "help", "link"}

# Deterministic fast-path before any LLM/Gemini call. Short greetings and
# commands must never surface as "Intent: unknown" when the LLM is unavailable
# or rate-limited. Keys are normalized (lowercase, trimmed, punctuation/leading
# slash stripped); first exact key match wins.
FAST_PATH_INTENTS: dict[str, tuple[str, str]] = {
    "ok": ("greeting", "Got it. Send a voice note any time, or type /status, /calendar, help, or link."),
    "okay": ("greeting", "Got it. Send a voice note any time, or type /status, /calendar, help, or link."),
    "thanks": ("greeting", "Got it. Send a voice note any time, or type /status, /calendar, help, or link."),
    "thank you": ("greeting", "Got it. Send a voice note any time, or type /status, /calendar, help, or link."),
    "thx": ("greeting", "Got it. Send a voice note any time, or type /status, /calendar, help, or link."),
    "hi": ("greeting", "Hi! I can log activity, read your status or calendar, and help with links. Try /status or /calendar."),
    "hello": ("greeting", "Hello! I can log activity, read your status or calendar, and help with links. Try /status or /calendar."),
    "hey": ("greeting", "Hey! I can log activity, read your status or calendar, and help with links. Try /status or /calendar."),
    "what do you do": (
        "help",
        "I process voice notes and text commands for your life-automation system: "
        "log activity, read status, check your calendar, and share links. "
        "Try /status, /calendar, help, or link.",
    ),
    "what can you do": (
        "help",
        "I process voice notes and text commands for your life-automation system: "
        "log activity, read status, check your calendar, and share links. "
        "Try /status, /calendar, help, or link.",
    ),
    "help": (
        "help",
        "Commands: /status (current focus), /calendar (today & tomorrow events), help (what I do), "
        "link (channel and repo links), or send a voice note to log activity. No auto-apply or auto-publish.",
    ),
    "status": ("read_status", "Status: review the command center and latest activity in the repo for your current focus."),
    "link": (
        "link",
        "Links: public channel @as_hakimo; repo reports/command-center.md and data/job-tracker.csv. "
        "Manual review and submission only.",
    ),
    "links": (
        "link",
        "Links: public channel @as_hakimo; repo reports/command-center.md and data/job-tracker.csv. "
        "Manual review and submission only.",
    ),
    "calendar": ("read_calendar", ""),
    "calander": ("read_calendar", ""),
    "calendar blocks": ("read_calendar", ""),
    "today calendar": ("read_calendar", ""),
    "tomorrow calendar": ("read_calendar", ""),
    "my calendar": ("read_calendar", ""),
    "upcoming calendar": ("read_calendar", ""),
    "schedule": ("read_calendar", ""),
    "my schedule": ("read_calendar", ""),
    "today schedule": ("read_calendar", ""),
    "tomorrow schedule": ("read_calendar", ""),
    "agenda": ("read_calendar", ""),
    "my agenda": ("read_calendar", ""),
}

_CALENDAR_QUERY_WORDS = {"calendar", "schedule", "agenda", "event", "events"}
_CALENDAR_WRITE_PREFIXES = (
    "log ",
    "add ",
    "create ",
    "record ",
    "mark ",
    "update ",
    "delete ",
    "cancel ",
    "complete ",
    "completed ",
)
_CALENDAR_COMMANDS = {"/calendar", "/calander", "/schedule", "/agenda", "/events"}


def _normalize_fast_path(text: str) -> str:
    s = str(text or "").strip().lower().lstrip("/")
    # Treat apostrophes as punctuation noise so "what's" and "whats" match alike.
    s = s.replace("'", "").replace("\u2019", "")
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _is_calendar_query(normalized: str) -> bool:
    """Detect short natural-language calendar/schedule read queries."""
    if not normalized:
        return False
    if normalized.startswith(_CALENDAR_WRITE_PREFIXES):
        return False
    if re.search(r"\b(?:schedule|calendar|agenda)\s+(?:a|an|the|new)\b", normalized):
        return False
    words = set(normalized.split())
    if not (words & _CALENDAR_QUERY_WORDS):
        return False
    return len(normalized) <= 120


def _disabled_calendar_reply(today: str) -> str:
    tomorrow = _add_days(today, 1)
    lines = [
        f"Calendar is disabled for {today} EAT (GCAL_ENABLED is off). "
        "Default Battle Plan anchors: 06:15, 08:30, 16:00 EAT. "
        "Set GCAL_ENABLED=true to read live Google Calendar events.",
        f"Today ({today})",
    ]
    seen: set[tuple[str, str, str]] = set()
    today_lines = _schedule_event_lines_for(today, seen)
    lines.extend(today_lines or ["No extra scheduled tasks"])
    lines.append(f"Tomorrow ({tomorrow})")
    tomorrow_lines = _schedule_event_lines_for(tomorrow, seen)
    lines.extend(tomorrow_lines or ["No extra scheduled tasks"])
    return "\n".join(lines)


def _event_time_text(event: dict[str, Any], field: str, scb: Any) -> str:
    raw = str(event.get(field) or "").strip()
    iso = str(event.get(f"{field}_iso") or "").strip()
    for value in (raw, iso):
        if not value:
            continue
        if re.fullmatch(r"\d{2}:\d{2}", value):
            return value
        if "T" in value:
            label = scb._event_time_label({"dateTime": value})
            if label:
                return label
    return ""


def _event_source_label(event: dict[str, Any], scb: Any) -> str:
    label = str(event.get("calendar_label") or "").strip()
    if label:
        return label
    cid = str(event.get("calendar_id") or "").strip()
    if cid.lower() in {"primary", "me"}:
        return scb.PRIMARY_CALENDAR_LABEL
    if cid:
        return cid
    return scb.BATTLE_PLAN_CALENDAR_LABEL


def format_calendar_event_line(event: dict[str, Any], scb: Any) -> str:
    title = str(event.get("summary") or "(no title)").strip() or "(no title)"
    source = _event_source_label(event, scb)
    if event.get("all_day"):
        when = "All day"
    else:
        start = _event_time_text(event, "start", scb)
        end = _event_time_text(event, "end", scb)
        if start and end:
            when = f"{start}\u2013{end}"
        elif start or end:
            when = start or end
        else:
            when = "Time TBD"
    return f"\u2022 {when} \u2014 {title} ({source})"


def _add_days(ymd: str, days: int) -> str:
    try:
        return (datetime.strptime(ymd, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
    except Exception:
        return ymd


def _load_local_schedule() -> list[dict[str, Any]]:
    try:
        import bot_command_os as bcos
        return bcos._load_schedule_entries()
    except Exception:
        pass
    try:
        path = ROOT / "data" / "schedule.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                data = data.get("events") or data.get("items") or data.get("schedule") or []
            if isinstance(data, list):
                return [e for e in data if isinstance(e, dict)]
    except Exception:
        pass
    return []


def _schedule_event_lines_for(date_key: str, seen: set[tuple[str, str, str]] | None = None) -> list[str]:
    out: list[str] = []
    for entry in _load_local_schedule():
        entry_date = str(entry.get("date") or entry.get("day") or "").strip()[:10]
        if entry_date != date_key:
            continue
        task = str(entry.get("task") or entry.get("title") or entry.get("summary") or "").strip()
        if not task:
            continue
        when = str(entry.get("time") or entry.get("start") or "").strip() or "All day"
        key = (date_key, when, task.lower())
        if seen is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(f"\u2022 {when} \u2014 {task} (schedule.json)")
    return out


def format_calendar_reply(result: dict[str, Any], today: str) -> str:
    """Format a list_battle_plan_events result for Telegram in local EAT time."""
    import sync_calendar_blocks as scb

    errors = [str(e).strip() for e in (result.get("errors") or []) if str(e).strip()]
    events = [ev for ev in (result.get("events") or []) if isinstance(ev, dict)]
    header = f"Calendar \u2014 today & tomorrow (EAT) \u2014 {scb.BATTLE_PLAN_CALENDAR_NAME}"
    labels: list[str] = []
    for cal in result.get("calendars") or []:
        if isinstance(cal, dict):
            label = str(cal.get("label") or "").strip()
            if label and label not in labels:
                labels.append(label)
    extra_labels = [label for label in labels if label != scb.BATTLE_PLAN_CALENDAR_LABEL]
    if extra_labels:
        header += " + " + ", ".join(extra_labels)
    header += ":"

    lines = [header]
    if errors:
        lines.append(f"Could not read calendar: {'; '.join(errors[:2])}")

    base_dates = [str(d).strip() for d in (result.get("dates") or []) if str(d).strip()]
    if not base_dates:
        base_dates = [today, _add_days(today, 1)]
    tomorrow = _add_days(today, 1)
    grouped: dict[str, list[str]] = {}
    seen: set[tuple[str, str, str]] = set()
    for ev in events:
        date_key = str(ev.get("date") or "").strip()
        if not date_key:
            date_key = str(ev.get("start_iso") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_key):
            date_key = base_dates[0]
        title = str(ev.get("summary") or "(no title)").strip() or "(no title)"
        if ev.get("all_day"):
            when = "All day"
        else:
            start = _event_time_text(ev, "start", scb)
            end = _event_time_text(ev, "end", scb)
            when = f"{start}\u2013{end}" if start and end else (start or end or "Time TBD")
        seen.add((date_key, when, title.lower()))
        grouped.setdefault(date_key, []).append(format_calendar_event_line(ev, scb))

    # Merge data/schedule.json entries for today/tomorrow.
    for date_key in dict.fromkeys([today, tomorrow, *base_dates]):
        for line in _schedule_event_lines_for(date_key, seen):
            grouped.setdefault(date_key, []).append(line)

    ordered_dates = list(dict.fromkeys([today, tomorrow, *base_dates]))
    ordered_dates += sorted(d for d in grouped if d not in ordered_dates)
    for date_key in ordered_dates:
        if date_key == today:
            day_label = f"Today ({date_key})"
        elif date_key == tomorrow:
            day_label = f"Tomorrow ({date_key})"
        else:
            day_label = date_key
        lines.append(day_label)
        if grouped.get(date_key):
            lines.extend(grouped[date_key])
        else:
            lines.append("No extra scheduled tasks")
    return "\n".join(lines)


def calendar_reply(now: datetime | None = None) -> str:
    """Read live today+tomorrow events (EAT) for Telegram, with safe diagnostics."""
    try:
        import eat_schedule as eat
        import sync_calendar_blocks as scb

        today = eat.eat_date(now)
        if not scb.env_truthy("GCAL_ENABLED"):
            return _disabled_calendar_reply(today)
        kwargs: dict[str, Any] = {"days": 2, "include_busy_calendars": True}
        if now is not None:
            kwargs["now"] = now
        try:
            result = scb.list_battle_plan_events(today, **kwargs)
        except Exception as e:
            warn(f"Calendar query failed: {type(e).__name__}: {str(e)[:200]}")
            return (
                f"Calendar unavailable for {today} EAT: could not reach Google Calendar "
                f"({type(e).__name__}: {str(e)[:160]})."
            )
        if not isinstance(result, dict):
            return f"Calendar unavailable for {today} EAT: Google Calendar returned an unexpected response."
        if not result.get("enabled", True):
            return _disabled_calendar_reply(today)
        return format_calendar_reply(result, today)
    except Exception as e:
        warn(f"Calendar setup failed: {type(e).__name__}: {str(e)[:200]}")
        return f"Calendar unavailable: {type(e).__name__}: {str(e)[:160]}"


def fast_path_intent(text: str) -> dict[str, Any] | None:
    """Return a deterministic normalized result for short greetings/commands, else None."""
    raw = str(text or "").strip()
    key = _normalize_fast_path(raw)
    if not key:
        return None
    hit = FAST_PATH_INTENTS.get(key)
    if hit is None:
        first = raw.split()[0].lower() if raw else ""
        command = first.split("@")[0]
        if command in _CALENDAR_COMMANDS or _is_calendar_query(key):
            hit = ("read_calendar", "")
        elif " " in key and len(key) > 40:
            return None
        else:
            return None
    intent, reply = hit
    if intent == "read_status":
        try:
            cc = grounding_context()[:1400]
            if cc and cc != "(no local context available)":
                reply = f"Status (from local state):\n{cc}"
        except Exception:
            pass
    elif intent == "read_calendar":
        reply = calendar_reply()
    return normalize_result({"transcript": str(text or "").strip(), "intent": intent, "reply_text": reply})


def route_bot_command_os(text: str, chat_context: str = "AI_SPACE") -> dict | None:
    """Route a text/transcript through scripts/bot_command_os.py if it parses.

    Returns a normalized voice-handler result dict (transcript/intent/
    reply_text) whose reply_text is the bot command OS confirmation, or None
    when the text is not a recognized bot command.
    """
    import bot_command_os as bcos
    if not text or not str(text).strip():
        return None
    if bcos.parse_command(str(text)) is None:
        return None
    try:
        resp = bcos.process_command(str(text), target_chat=chat_context)
    except Exception:
        return None
    return {
        "transcript": str(text).strip()[:4000],
        "intent": "bot_command",
        "reply_text": bcos.generate_confirmation(resp),
    }


def log(msg: str) -> None:
    print(f"[voice-handler] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[voice-handler][WARN] {msg}", file=sys.stderr, flush=True)


def error(msg: str) -> None:
    print(f"[voice-handler][ERROR] {msg}", file=sys.stderr, flush=True)


def truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ACT_HEADERS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in ACT_HEADERS})


def grounding_context() -> str:
    parts = []
    for path, label in [(COMMAND, "COMMAND CENTER"), (GOALS, "LIFE GOALS")]:
        if path.exists():
            text = path.read_text(encoding="utf-8", errors="replace")
            parts.append(f"--- {label} ---\n{text[:6000]}")
    if ACTIVITY.exists():
        lines = ACTIVITY.read_text(encoding="utf-8", errors="replace").splitlines()
        parts.append("--- ACTIVITY LOG (last 15 lines) ---\n" + "\n".join(lines[-15:]))
    return "\n\n".join(parts) or "(no local context available)"


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
# Kept in module scope so tests and the workflow can assert/reuse the current model.
VOICE_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "transcript": {"type": "string"},
        "intent": {"type": "string", "enum": sorted(ALLOWED_INTENTS)},
        "reply_text": {"type": "string"},
        "activity_row": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "track": {"type": "string"},
                "task": {"type": "string"},
                "status": {"type": "string", "enum": ["Done", "Partial", "Dropped", "Missed"]},
                "notes": {"type": "string"},
            },
            "required": ["date", "track", "task", "status", "notes"],
        },
        "goal_line_12": {"type": "string"},
    },
    "required": ["transcript", "intent", "reply_text"],
}


def build_prompt(caption_or_text: str, context: str) -> str:
    extra = f" User also typed: {caption_or_text[:1000]}" if caption_or_text else ""
    return f"""You process one Telegram voice note for an ADHD-friendly life automation system.
Transcribe the audio. Choose exactly one intent: read_status, read_calendar, log_activity, update_goal, unknown.
For read_status, answer only from the context below. Be concise, plain text, no Markdown headings, no ##, no **.
For read_calendar (any calendar, schedule, agenda, or upcoming-events question), set intent=read_calendar and a brief reply_text; the handler will inject live EAT events.
For log_activity, include activity_row with valid fields. For update_goal, include goal_line_12 with the replacement priority line.{extra}

CONTEXT:
{context[:12000]}

Return strict JSON matching the schema."""


def transcribe_voice(prompt: str, audio_path: Path | None = None) -> dict[str, Any]:
    """Run Gemini on a voice/text request and return the parsed JSON result.

    Raises a descriptive exception on missing credentials, empty responses, or
    malformed JSON so main() can log the failure with request context.
    """
    api_key = os.getenv('GEMINI_API_KEY') or ''
    if not api_key:
        raise RuntimeError('GEMINI_API_KEY is not configured')

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    contents = [prompt]
    if audio_path and audio_path.exists():
        mime = detect_audio_mime(audio_path, os.getenv('VOICE_MIME_TYPE', ''))
        contents.append(types.Part.from_bytes(data=audio_path.read_bytes(), mime_type=mime))
    try:
        resp = client.models.generate_content(
            model=os.getenv('GEMINI_MODEL', DEFAULT_GEMINI_MODEL),
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type='application/json',
                response_schema=VOICE_RESULT_SCHEMA,
            ),
        )
    except Exception as e:
        status = (
            getattr(e, 'code', None)
            or getattr(e, 'status_code', None)
            or getattr(getattr(e, 'response', None), 'status_code', None)
            or 'unknown'
        )
        reason = getattr(e, 'message', None) or str(e)
        raise RuntimeError(f'Gemini transcription API status={status} reason={str(reason)[:300]}') from e
    text = str(getattr(resp, 'text', '') or '').strip()
    if not text:
        raise RuntimeError('Gemini transcription API status=200 reason=empty_response')
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f'Gemini returned invalid JSON: {text[:300]}') from exc


def telegram_get_file(file_id: str, dest: Path, max_bytes: int = 20 * 1024 * 1024) -> bool:
    """Download Telegram file to dest via getFile; enforce <=20MB."""
    token = os.getenv("TELEGRAM_BOT_TOKEN") or ""
    if not token or not file_id:
        warn("TELEGRAM_BOT_TOKEN or file_id missing")
        return False
    url = f"https://api.telegram.org/bot{token}/getFile?" + urllib.parse.urlencode({"file_id": file_id})
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            meta = json.loads(resp.read().decode("utf-8", errors="replace"))
        result = meta.get("result") or {}
        path = result.get("file_path")
        file_size = int(result.get("file_size") or 0)
        if not path:
            warn("Telegram getFile returned no file_path")
            return False
        if file_size > max_bytes:
            warn(f"Telegram voice too large: {file_size} bytes")
            return False
        file_url = f"https://api.telegram.org/file/bot{token}/{path}"
        with urllib.request.urlopen(file_url, timeout=30) as resp:
            data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            warn("Downloaded voice exceeds 20MB limit")
            return False
        dest.write_bytes(data)
        return dest.exists() and dest.stat().st_size > 0
    except Exception as e:
        warn(f"Telegram download failed: {type(e).__name__}: {str(e)[:200]}")
        return False


def detect_audio_mime(audio_path: Path | None, declared: str = "") -> str:
    """Best-effort MIME type for a downloaded voice note."""
    if declared and "/" in declared:
        return declared.strip().lower()[:80]
    if not audio_path or not audio_path.exists():
        return "(none)"
    try:
        head = audio_path.read_bytes()[:16]
    except Exception:
        head = b""
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"ID3") or head[:2] in {b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"}:
        return "audio/mpeg"
    if head.startswith(b"RIFF") and b"WAVE" in head:
        return "audio/wav"
    if head.startswith(b"\x00\x00\x00\x20ftyp"):
        return "audio/mp4"
    return {"ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg",
            "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4"}.get(
        audio_path.suffix.lower().lstrip("."), "application/octet-stream"
    )


def audio_diagnostics(audio_path: Path | None, duration: str | int | float = "0", declared_mime: str = "") -> str:
    mime = detect_audio_mime(audio_path, declared_mime)
    try:
        size = audio_path.stat().st_size if audio_path and audio_path.exists() else 0
    except Exception:
        size = 0
    return f"mime={mime} bytes={size} duration={duration or 0}s"


def normalize_result(obj: dict[str, Any], fallback_text: str = "") -> dict[str, Any]:
    if not isinstance(obj, dict): obj = {}
    intent = str(obj.get("intent") or "unknown").strip().lower()
    if intent not in ALLOWED_INTENTS: intent = "unknown"
    transcript = str(obj.get("transcript") or fallback_text or "").strip()[:4000]
    reply = format_for_channel(str(obj.get("reply_text") or ""), "telegram_private")
    reply = reply[:3500] or "Processed. I could not produce a concise summary."
    out = {"transcript": transcript, "intent": intent, "reply_text": reply}
    row = obj.get("activity_row")
    if isinstance(row, dict):
        status = str(row.get("status") or "Missed").capitalize()
        if status not in {"Done","Partial","Dropped","Missed"}: status = "Missed"
        out["activity_row"] = {
            "date": str(row.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d"))[:10],
            "track": str(row.get("track") or "general")[:60],
            "task": str(row.get("task") or "(unspecified task)")[:200],
            "status": status,
            "notes": str(row.get("notes") or "")[:200],
        }
    goal = obj.get("goal_line_12")
    if goal is not None: out["goal_line_12"] = str(goal)[:500]
    return out



def append_activity(row: dict) -> bool:
    rows = read_csv(ACTIVITY)
    record = {"Date": str(row.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")),
              "Area_or_Track": str(row.get("track") or "general"),
              "Planned_Task": str(row.get("task") or "(unspecified task)"),
              "Actual_Outcome": str(row.get("notes") or ""),
              "Status (Done/Partial/Dropped/Missed)": str(row.get("status") or "Missed"),
              "Energy_or_Focus_Note": f"[voice-command] {str(row.get('notes') or '')[:160]}".strip(),
              "Next_Step": "Follow up in next focus block."}
    marker = f"{record['Date']}|{record['Planned_Task']}|{record['Status (Done/Partial/Dropped/Missed)']}"
    for existing in rows[-50:]:
        if f"{existing.get('Date','')}|{existing.get('Planned_Task','')}|{existing.get('Status (Done/Partial/Dropped/Missed)','')}" == marker and '[voice-command]' in (existing.get('Energy_or_Focus_Note') or ''):
            log('duplicate activity row detected; skipping append'); return False
    rows.append(record); write_csv(ACTIVITY, rows); return True


def update_goal_line12(goal_text: str) -> bool:
    if not goal_text or not GOALS.exists(): return False
    text = GOALS.read_text(encoding='utf-8', errors='replace')
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith('- [ ] Priority 1 (Main):'):
            if line.strip() == goal_text.strip(): log('goal line 12 unchanged'); return False
            lines[i] = goal_text.strip()[:500]
            GOALS.write_text('\n'.join(lines) + ('\n' if text.endswith('\n') else ''), encoding='utf-8')
            return True
    warn('goal line 12 target not found'); return False


def git_commit_push(changed: list[str]) -> bool:
    if not changed: return False
    try:
        subprocess.run(['git', 'config', 'user.name', 'github-actions[bot]'], cwd=ROOT, check=False)
        subprocess.run(['git', 'config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com'], cwd=ROOT, check=False)
        subprocess.run(['git', 'add', *changed], cwd=ROOT, check=False)
        diff = subprocess.run(['git', 'diff', '--staged', '--quiet'], cwd=ROOT)
        if diff.returncode == 0:
            log('no staged changes'); return False
        subprocess.run(['git', 'commit', '-m', 'chore: telegram voice command update [skip ci]'], cwd=ROOT, check=False)
        rc = subprocess.run(['bash', 'scripts/git_push_with_rebase.sh', 'origin', os.getenv('GITHUB_REF_NAME', 'master'), '3'], cwd=ROOT)
        return rc.returncode == 0
    except Exception as e:
        warn(f'git commit/push failed: {type(e).__name__}: {str(e)[:200]}'); return False


def telegram_reply(chat_id: str, reply_to_message_id: str, text: str) -> None:
    token = os.getenv('TELEGRAM_BOT_TOKEN') or ''
    if not token or not chat_id: warn('missing token/chat_id for reply'); return
    clean = format_for_channel(text[:4000], 'telegram_private')
    payload = {
        'chat_id': chat_id,
        'text': clean[:4000],
        'disable_web_page_preview': 'true',
        'parse_mode': 'HTML',
    }
    if reply_to_message_id: payload['reply_to_message_id'] = reply_to_message_id
    data = urllib.parse.urlencode(payload).encode('utf-8')
    req = urllib.request.Request(f'https://api.telegram.org/bot{token}/sendMessage', data=data)
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        warn(f'telegram reply failed: {type(e).__name__}: {str(e)[:200]}')


def append_audit(entry: dict) -> None:
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT.open('a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--chat-id', default='')
    ap.add_argument('--message-id', default='')
    ap.add_argument('--file-id', default='')
    ap.add_argument('--duration', default='0')
    ap.add_argument('--mime-type', default='')
    ap.add_argument('--text', default='')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args(argv)

    chat_id = str(args.chat_id or '').strip()
    message_id = str(args.message_id or '').strip()
    file_id = str(args.file_id or '').strip()
    caption = str(args.text or '').strip()
    duration = str(args.duration or '0').strip()
    declared_mime = str(args.mime_type or '').strip()
    ctx = (
        f"chat_id={chat_id or '(missing)'} message_id={message_id or '(missing)'} "
        f"file_id={file_id or '(none)'} duration={duration or '0'}s text_len={len(caption)}"
    )

    if not chat_id:
        error(f"missing required input --chat-id; {ctx}")
        return 2
    if not os.getenv('TELEGRAM_BOT_TOKEN'):
        error(f"missing TELEGRAM_BOT_TOKEN; cannot download voice or send replies; {ctx}")
        return 2
    if not file_id and not caption:
        error(f"missing input: provide --file-id (voice/audio) or --text (text command); {ctx}")
        telegram_reply(chat_id, message_id, 'Send a voice note or a text command like /status.')
        return 2

    audio_path = None
    temp_fd = None
    temp_path = None
    transcript_fallback = caption
    try:
        if file_id:
            temp_fd, name = tempfile.mkstemp(prefix='tg-voice-', suffix='.ogg')
            temp_path = Path(name)
            os.close(temp_fd)
            temp_fd = None
            audio_path = temp_path
            if not telegram_get_file(file_id, audio_path):
                error(f"voice download failed (check file_id validity/expiry, bot token, and 20MB limit); {ctx}")
                telegram_reply(chat_id, message_id, 'I could not download that voice note. Please resend it.')
                return 1

        context = grounding_context()
        # Deterministic fast-path first: short greetings/commands resolve without
        # calling Gemini, so an LLM outage never turns them into Intent: unknown.
        fast = fast_path_intent(caption) if not audio_path else None
        if fast is not None:
            result = fast
        else:
            prompt = build_prompt(caption, context)
            result = {"transcript": transcript_fallback, "intent": "unknown", "reply_text": "I could not process that request."}
            try:
                result = normalize_result(transcribe_voice(prompt, audio_path), fallback_text=transcript_fallback)
                if result.get("intent") == "read_calendar":
                    result["reply_text"] = calendar_reply()[:3500]
            except Exception as e:
                audio_info = audio_diagnostics(audio_path, duration, declared_mime)
                error(
                    f"transcription failed ({type(e).__name__}: {str(e)[:300]}); "
                    f"audio {audio_info}; {ctx}"
                )
                fallback_fast = fast_path_intent(caption)
                if fallback_fast is not None:
                    result = fallback_fast
                elif audio_path:
                    result = normalize_result(
                        {"transcript": transcript_fallback, "intent": "unknown",
                         "reply_text": "I couldn't transcribe that voice note. Please resend a shorter, clear voice note, or send a text command like /status or help."},
                        fallback_text=transcript_fallback,
                    )
                else:
                    result = normalize_result(
                        {"transcript": transcript_fallback, "intent": "unknown",
                         "reply_text": "I couldn't process that text command. Try: /status, /calendar, help, link, goals, ideas, schedule."},
                        fallback_text=transcript_fallback,
                    )

        # Milestone 4 wiring: recognized natural-language commands (text or
        # voice transcript) dispatch through scripts/bot_command_os.py.
        routed = route_bot_command_os(str(result.get("transcript") or caption))
        if routed is not None:
            result = routed
        elif result.get("intent") == "unknown":
            generic_unknown = {
                "i could not process that request.",
                "i couldn't process that text command. please try /status, help, or link.",
            }
            if str(result.get("reply_text") or "").strip().lower() in generic_unknown:
                result["reply_text"] = (
                    "I didn't understand that command. Try: "
                    "/status, /calendar, help, link, goals, ideas, schedule."
                )

        changed = []
        if truthy(os.getenv('VOICE_ENABLE_WRITES')):
            if result.get('intent') == 'log_activity' and isinstance(result.get('activity_row'), dict):
                if append_activity(result['activity_row']): changed.append('data/activity-log.csv')
            if result.get('intent') == 'update_goal' and result.get('goal_line_12'):
                if update_goal_line12(str(result['goal_line_12'])): changed.append('LIFE_GOALS.md')
            if changed and not args.dry_run:
                git_commit_push(changed)
        else:
            if result.get('intent') in {'log_activity','update_goal'}:
                result['reply_text'] += '\n(Write disabled: set VOICE_ENABLE_WRITES=true to apply this change.)'

        reply = f"Transcript: {result.get('transcript','(none)')}\nIntent: {result.get('intent','unknown')}\n\n{result.get('reply_text','')}"
        if args.dry_run:
            print(reply)
        else:
            telegram_reply(chat_id, message_id, reply)
            if truthy(os.getenv('ENABLE_AUDIO_BRIEFING')) and result.get('reply_text'):
                try:
                    from eat_schedule import should_send_audio
                    if not should_send_audio(os.getenv('RUN_MODE') or 'morning', enabled=True):
                        warn('audio reply skipped: outside 05:00-06:00 EAT morning window')
                        raise RuntimeError('audio-window-gated')
                    from generate_audio_briefing import synthesize, edge_tts_available
                    if edge_tts_available():
                        tts=os.path.join(tempfile.gettempdir(),'voice-reply.mp3')
                        ok,_=synthesize(str(result['reply_text'])[:900], Path(tts), os.getenv('EDGE_TTS_VOICE','en-US-AvaNeural'))
                        if ok:
                            from send_telegram import send_voice
                            send_voice(tts, caption='Voice reply', chat_id=chat_id)
                except Exception as e:
                    warn(f'audio reply skipped: {type(e).__name__}: {str(e)[:120]}')
        append_audit({"ts": datetime.now(timezone.utc).isoformat(), "intent": result.get('intent'), "changed": changed})
        return 0
    finally:
        if temp_fd is not None:
            try:
                os.close(temp_fd)
            except OSError:
                pass
        if temp_path is not None:
            try:
                os.remove(temp_path)
            except FileNotFoundError:
                pass
            except OSError as e:
                warn(f"could not remove temp voice file {temp_path}: {type(e).__name__}: {e}")


if __name__ == '__main__':
    raise SystemExit(main())
