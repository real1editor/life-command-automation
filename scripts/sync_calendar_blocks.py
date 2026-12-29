#!/usr/bin/env python3
"""Sync the 3 daily Battle Plan blocks to a dedicated Google Calendar.

Track 3 (Google Calendar time-blocking):
- Uses a dedicated calendar from GCAL_BATTLE_PLAN_CAL_ID. Never defaults to or
  touches the primary calendar.
- Disabled by default unless GCAL_ENABLED is truthy.
- Creates/updates 3 x 25-minute blocks in Africa/Addis_Ababa (EAT):
    06:15, 08:30, 16:00 default anchors, with automatic 15-min collision shifting
    against busy intervals and buffer.
- Idempotent per EAT date: events are keyed by privateExtendedProperty values
    source=life-command-automation
    plan_date=YYYY-MM-DD
    slot_key=<stable slot key>
- Slots marked snoozed/skipped in focus state are not recreated.
- Stdlib only (urllib), so it works in GitHub Actions without extra deps.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import eat_schedule as eat

ROOT = Path(__file__).resolve().parents[1]

ENABLED_ENV = "GCAL_ENABLED"
CALENDAR_ID_ENV = "GCAL_BATTLE_PLAN_CAL_ID"
ACCESS_TOKEN_ENVS = (
    "GCAL_ACCESS_TOKEN",
    "GOOGLE_CALENDAR_ACCESS_TOKEN",
    "GOOGLE_ACCESS_TOKEN",
    "GCAL_TOKEN",
    "GOOGLE_OAUTH_ACCESS_TOKEN",
)
CLIENT_ID_ENVS = ("GCAL_CLIENT_ID", "GOOGLE_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_ID")
CLIENT_SECRET_ENVS = (
    "GCAL_CLIENT_SECRET",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_OAUTH_CLIENT_SECRET",
)
REFRESH_TOKEN_ENVS = (
    "GCAL_REFRESH_TOKEN",
    "GOOGLE_REFRESH_TOKEN",
    "GOOGLE_OAUTH_REFRESH_TOKEN",
)

TIMEZONE_NAME = "Africa/Addis_Ababa"
SOURCE = "life-command-automation"
CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"

# Stable keys, labels, tracks, and local EAT start anchors for the 3 daily blocks.
SLOTS = [
    {
        "slot_key": "slot_0615",
        "start": "06:15",
        "end": "06:40",
        "label": "Battle Plan #1: Money / Contract Move",
        "track": "fullstack-web",
    },
    {
        "slot_key": "slot_0830",
        "start": "08:30",
        "end": "08:55",
        "label": "Battle Plan #2: ECE 2027 Exit-Exam Block",
        "track": "ece-exit-exam",
    },
    {
        "slot_key": "slot_1600",
        "start": "16:00",
        "end": "16:25",
        "label": "Battle Plan #3: Creative / @as_hakimo Output",
        "track": "creative-studio",
    },
]
BLOCKS = SLOTS
BATTLE_BLOCKS = SLOTS

FOCUS_STATE_FILE = ROOT / "data/focus_state.json"
FOCUS_STATE_ALT_FILES = (
    ROOT / "data/.focus_state.json",
    ROOT / "data/focus-state.json",
)
TELEGRAM_STATE_FILE = ROOT / "data/.telegram_state.json"
ACTIVITY_LOG = ROOT / "data/activity-log.csv"

BLOCKED_STATUSES = {"snoozed", "snooze", "skipped", "skip"}
TRUTHY = {"1", "true", "yes", "on"}


class CalendarAPIError(RuntimeError):
    """Raised when the Google Calendar API returns an error."""

    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def log(msg: str) -> None:
    print(f"[calendar] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[calendar][WARN] {msg}", file=sys.stderr, flush=True)


def clean_env_value(value: object) -> str:
    """Trim env/config values and strip accidental surrounding quotes."""
    s = str(value or "").strip()
    while True:
        cleaned = s.strip().strip("\"'").strip()
        if cleaned == s:
            return cleaned
        s = cleaned


def env_truthy(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return clean_env_value(raw).lower() in TRUTHY


def _first_env(names: tuple[str, ...]) -> str:
    for name in names:
        value = clean_env_value(os.getenv(name))
        if value:
            return value
    return ""


DOTENV_PATH = ROOT / ".env"


def load_dotenv(path: Path | str | None = None, *, override: bool = False) -> dict[str, str]:
    """Load KEY=VALUE pairs from a local .env file into os.environ (stdlib only).

    Existing non-empty os.environ entries always win unless override=True, so
    GitHub Actions secrets/variables and explicit shell exports are never
    shadowed by a developer's local .env file.
    """
    env_path = Path(path) if path is not None else DOTENV_PATH
    loaded: dict[str, str] = {}
    try:
        if not env_path.exists():
            return loaded
        raw_text = env_path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        warn(f"Could not read .env file {env_path}: {e}")
        return loaded

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if value and value[0] in {"'", '"'}:
            quote = value[0]
            end = value.find(quote, 1)
            if end != -1:
                value = value[1:end]
                if quote == '"':
                    value = (
                        value.replace("\\n", "\n")
                        .replace("\\r", "\r")
                        .replace("\\t", "\t")
                        .replace('\\"', '"')
                        .replace("\\\\", "\\")
                    )
            else:
                value = value[1:]
        else:
            # Strip an unquoted trailing inline comment ("KEY=value # note").
            value = re.sub(r"\s+#.*$", "", value).strip()
        loaded[key] = value
        if override or not clean_env_value(os.environ.get(key)):
            os.environ[key] = value
    return loaded


# Local developer convenience: pick up .env vars (e.g. Google OAuth/Calendar
# credentials) that are not already provided by the shell or GitHub Actions.
load_dotenv()


# ---------------------------------------------------------------------------
# Focus state (snoozed/skipped blocks)
# ---------------------------------------------------------------------------

_SLOT_KEYS_LOWER = {s["slot_key"].lower(): s["slot_key"] for s in SLOTS}


def normalize_slot_key(value: object) -> str:
    """Map common slot identifiers (key/time/index) to the stable slot key."""
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    if raw in _SLOT_KEYS_LOWER:
        return _SLOT_KEYS_LOWER[raw]
    token = re.sub(r"[\s\-]+", "_", raw)
    for slot in SLOTS:
        key = slot["slot_key"].lower()
        if token == key or token.replace("slot_", "") == key.replace("slot_", ""):
            return slot["slot_key"]
        start = slot["start"]
        if token in {start, start.replace(":", ""), start.replace(":", "_")}:
            return slot["slot_key"]
    m = re.fullmatch(r"(?:slot|block|item)[_]?([123])", token)
    if m:
        return SLOTS[int(m.group(1)) - 1]["slot_key"]
    if token in {"1", "2", "3"}:
        return SLOTS[int(token) - 1]["slot_key"]
    return token


def _status_from_value(value: object) -> str:
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, dict):
        if value.get("snoozed") is True:
            return "snoozed"
        if value.get("skipped") is True:
            return "skipped"
        for key in ("status", "state", "block_status", "focus_status"):
            if key in value and isinstance(value.get(key), str):
                return value[key].strip().lower()
    return ""


def normalize_focus_state(obj: object) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")

    def add(date: object, slot: object, status: object) -> None:
        d = str(date or "").strip()[:10]
        if not date_re.match(d):
            return
        sk = normalize_slot_key(slot)
        if not sk:
            return
        st = _status_from_value(status)
        if st:
            out.setdefault(d, {})[sk] = st

    def walk(node: object, current_date: str | None = None) -> None:
        if isinstance(node, list):
            for item in node:
                if isinstance(item, dict):
                    d = (
                        item.get("plan_date")
                        or item.get("date")
                        or item.get("day")
                        or current_date
                    )
                    sk = (
                        item.get("slot_key")
                        or item.get("slot")
                        or item.get("block")
                        or item.get("slot_id")
                        or item.get("key")
                    )
                    st = _status_from_value(item)
                    if d and sk and st and not isinstance(sk, (dict, list)):
                        add(d, sk, st)
                    else:
                        walk(item, str(d) if d else current_date)
                elif isinstance(item, (list, dict)):
                    walk(item, current_date)
            return
        if not isinstance(node, dict):
            return

        direct_date = node.get("plan_date") or node.get("date") or node.get("day") or current_date
        direct_slot = (
            node.get("slot_key")
            or node.get("slot")
            or node.get("block")
            or node.get("slot_id")
        )
        direct_status = _status_from_value(node)
        if direct_date and direct_slot and direct_status and not isinstance(direct_slot, (dict, list)):
            add(direct_date, direct_slot, direct_status)
            return

        for raw_key, value in node.items():
            key = str(raw_key).strip()
            if date_re.match(key):
                if isinstance(value, dict):
                    if any(k in value for k in ("items", "blocks", "slots", "entries", "statuses", "data")):
                        walk(value, key)
                        continue
                    if any(k in value for k in ("slot_key", "slot", "block")) and _status_from_value(value):
                        walk(value, key)
                        continue
                    for sk_raw, st_val in value.items():
                        if str(sk_raw).lower() in {"status", "state", "updated_at", "notes", "note"}:
                            continue
                        if isinstance(st_val, dict):
                            st = _status_from_value(st_val)
                        else:
                            st = st_val
                        add(key, sk_raw, st)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            sk = item.get("slot_key") or item.get("slot") or item.get("block") or item.get("key")
                            if sk:
                                add(key, sk, _status_from_value(item))
                continue
            composite = re.match(r"^(\d{4}-\d{2}-\d{2})[|:/#_ ](.+)$", key)
            if composite:
                add(composite.group(1), composite.group(2), value)
                continue
            if isinstance(value, (dict, list)):
                walk(value, current_date)
            else:
                if current_date and normalize_slot_key(key) in _SLOT_KEYS_LOWER.values():
                    add(current_date, key, value)

    walk(obj)
    return out


def _merge_focus_state(dst: dict[str, dict[str, str]], src: dict[str, dict[str, str]]) -> None:
    for date, slots in src.items():
        if not isinstance(slots, dict):
            continue
        bucket = dst.setdefault(date, {})
        for slot, status in slots.items():
            bucket[normalize_slot_key(slot)] = str(status or "").strip().lower()


def _read_json_file(path: Path) -> object:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"Could not read focus state {path}: {e}")
    return None


def load_focus_state(path: Path | str | None = None) -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {}
    if path is not None:
        candidates = [Path(path)]
    else:
        candidates = []
        env_path = clean_env_value(os.getenv("GCAL_FOCUS_STATE_FILE") or os.getenv("FOCUS_STATE_FILE"))
        if env_path:
            candidates.append(Path(env_path))
        candidates.append(Path(FOCUS_STATE_FILE))
        candidates.extend(Path(p) for p in FOCUS_STATE_ALT_FILES)
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        raw = _read_json_file(candidate)
        if raw is not None:
            _merge_focus_state(merged, normalize_focus_state(raw))

    if path is None:
        tg_state = _read_json_file(Path(TELEGRAM_STATE_FILE))
        if isinstance(tg_state, dict):
            for container_key in (
                "focus_state", "calendar_focus", "focus_blocks", "block_status",
            ):
                if container_key in tg_state:
                    _merge_focus_state(merged, normalize_focus_state(tg_state[container_key]))
    return merged


def activity_log_blocked_slots(plan_date: str, path: Path | str | None = None) -> set[str]:
    blocked: set[str] = set()
    log_path = Path(path) if path is not None else Path(ACTIVITY_LOG)
    if not log_path.exists():
        return blocked
    try:
        with log_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception as e:
        warn(f"Could not read activity log {log_path}: {e}")
        return blocked
    for row in rows:
        if not isinstance(row, dict) or (row.get("Date") or "").strip() != plan_date:
            continue
        status = (
            row.get("Status (Done/Partial/Dropped/Missed)")
            or row.get("Status")
            or ""
        ).strip().lower()
        blob = " ".join(
            str(row.get(k) or "")
            for k in (
                "Planned_Task", "Actual_Outcome", "Status (Done/Partial/Dropped/Missed)",
                "Energy_or_Focus_Note", "Next_Step",
            )
        ).lower()
        if not ("snooz" in status or "skip" in status or "snooz" in blob or "skipped" in blob):
            continue
        for slot in SLOTS:
            tokens = {
                slot["slot_key"].lower(),
                slot["start"],
                slot["start"].replace(":", ""),
                slot["start"].replace(":", "_"),
            }
            if any(tok and tok in blob for tok in tokens):
                blocked.add(slot["slot_key"])
    return blocked


def blocked_slots_for_date(
    plan_date: str,
    focus_state: object | None = None,
    *,
    focus_state_path: Path | str | None = None,
    activity_log_path: Path | str | None = None,
) -> set[str]:
    state = (
        load_focus_state(focus_state_path)
        if focus_state is None
        else normalize_focus_state(focus_state)
    )
    blocked = {
        slot
        for slot, status in (state.get(plan_date) or {}).items()
        if str(status or "").strip().lower() in BLOCKED_STATUSES
        or str(status or "").strip().lower().startswith("snooz")
    }
    blocked |= activity_log_blocked_slots(plan_date, activity_log_path)
    return {normalize_slot_key(s) for s in blocked if normalize_slot_key(s)}


# ---------------------------------------------------------------------------
# Battle plan + event payloads
# ---------------------------------------------------------------------------


def _default_items() -> list[dict]:
    return [
        {
            "kind": "money",
            "label": "Battle Plan #1: Money / Contract Move",
            "track": "fullstack-web",
            "track_name": "fullstack-web",
            "timebox_min": 25,
            "task": "Pick ONE score>=7 lead or client follow-up and complete the tailored manual step.",
            "weekly_goal": "",
            "monthly_goal": "",
        },
        {
            "kind": "ece_skill",
            "label": "Battle Plan #2: ECE 2027 Exit-Exam Block",
            "track": "ece-exit-exam",
            "track_name": "ece-exit-exam",
            "timebox_min": 25,
            "task": "Do one 25-min ECE 2027 exit-exam topic block (notes + 3 practice questions).",
            "weekly_goal": "",
            "monthly_goal": "",
        },
        {
            "kind": "creative",
            "label": "Battle Plan #3: Creative / @as_hakimo Output",
            "track": "creative-studio",
            "track_name": "creative-studio",
            "timebox_min": 25,
            "task": "Ship one small @as_hakimo output (edit clip, caption pack, or Telega.io offer check).",
            "weekly_goal": "",
            "monthly_goal": "",
        },
    ]


def load_battle_plan_items(horizons: dict | None = None) -> list[dict]:
    try:
        import morning_command as mc

        if horizons is None:
            horizons = mc.load_horizons()
        items = mc.build_battle_plan(horizons)
        if isinstance(items, list) and items:
            return items[:3]
    except Exception as e:
        warn(f"Could not load battle plan from morning_command: {e}")
    return _default_items()


def plan_datetime(plan_date: str, hhmm: str) -> datetime:
    y, m, d = (int(part) for part in plan_date.split("-"))
    hh, mm = (int(part) for part in hhmm.split(":"))
    return datetime(y, m, d, hh, mm, 0, tzinfo=eat.EAT)


def _event_payload(
    plan_date: str,
    slot: dict,
    item: dict,
    existing_private: dict | None = None,
) -> dict:
    start = plan_datetime(plan_date, slot["start"])
    end = plan_datetime(plan_date, slot["end"])
    label = str(item.get("label") or slot["label"]).strip()
    task = str(item.get("task") or "").strip()
    track_name = str(item.get("track_name") or item.get("track") or "").strip()
    weekly_goal = str(item.get("weekly_goal") or "").strip()
    monthly_goal = str(item.get("monthly_goal") or "").strip()

    desc_lines = [task] if task else []
    if track_name:
        desc_lines.append(f"Track: {track_name}")
    desc_lines.append(f"Window: {slot['start']}-{slot['end']} EAT ({TIMEZONE_NAME})")
    if weekly_goal:
        desc_lines.append(f"Weekly goal: {weekly_goal}")
    if monthly_goal:
        desc_lines.append(f"Monthly goal: {monthly_goal}")
    desc_lines.append("Source: life-command-automation (Battle Plan time-block)")

    private = dict(existing_private or {})
    private.update(
        {
            "source": SOURCE,
            "plan_date": plan_date,
            "slot_key": slot["slot_key"],
        }
    )
    return {
        "summary": f"Battle Plan: {label}",
        "description": "\n".join(desc_lines),
        "start": {
            "dateTime": start.isoformat(),
            "timeZone": TIMEZONE_NAME,
        },
        "end": {
            "dateTime": end.isoformat(),
            "timeZone": TIMEZONE_NAME,
        },
        "extendedProperties": {"private": private},
    }


def build_event_body(plan_date: str, slot_key: str, item: dict | None = None) -> dict:
    slot = next((s for s in SLOTS if s["slot_key"] == normalize_slot_key(slot_key)), None)
    if slot is None:
        raise ValueError(f"Unknown slot key: {slot_key!r}")
    idx = SLOTS.index(slot)
    defaults = _default_items()
    chosen = item if isinstance(item, dict) else defaults[idx]
    return _event_payload(plan_date, slot, chosen)


# ---------------------------------------------------------------------------
# Google Calendar HTTP client & free/busy / slot placement
# ---------------------------------------------------------------------------


def resolve_access_token() -> str:
    for name in ACCESS_TOKEN_ENVS:
        token = clean_env_value(os.getenv(name))
        if token:
            return token
    client_id = _first_env(CLIENT_ID_ENVS)
    client_secret = _first_env(CLIENT_SECRET_ENVS)
    refresh_token = _first_env(REFRESH_TOKEN_ENVS)
    if client_id and client_secret and refresh_token:
        data = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            TOKEN_ENDPOINT,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            body = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
            token = str(body.get("access_token") or "").strip()
            if token:
                return token
        except Exception as e:
            warn(f"Could not refresh Google access token: {e}")
    return ""


def _request_json(
    method: str,
    url: str,
    *,
    token: str = "",
    payload: dict | None = None,
    timeout: int = 20,
) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            raw = resp.read()
            if status is not None and not (200 <= int(status) < 300):
                text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
                raise CalendarAPIError(
                    f"Google Calendar API HTTP {status}: {text[:300]}",
                    status=int(status),
                    body=text,
                )
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(getattr(e, "reason", "") or "")
        raise CalendarAPIError(
            f"Google Calendar API HTTP {e.code}: {detail[:300]}",
            status=int(getattr(e, "code", 0) or 0),
            body=detail,
        ) from e
    except CalendarAPIError:
        raise
    except Exception as e:
        raise CalendarAPIError(f"Google Calendar API request failed: {e}") from e

    if not raw:
        return {}
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception as e:
        raise CalendarAPIError(f"Invalid JSON from Google Calendar API: {e}") from e


def _calendar_url(calendar_id: str, suffix: str = "") -> str:
    encoded = urllib.parse.quote(calendar_id, safe="")
    return f"{CALENDAR_API_BASE}/calendars/{encoded}{suffix}"


def fetch_busy_intervals(plan_date: str, token: str, busy_cal_ids: list[str] | None = None) -> list[tuple[datetime, datetime]]:
    """Query freeBusy across GCAL_BUSY_CAL_IDS (default primary) for 06:00 to 20:00 EAT."""
    cal_ids = busy_cal_ids if busy_cal_ids else [clean_env_value(c) for c in (os.getenv("GCAL_BUSY_CAL_IDS") or "primary").split(",") if clean_env_value(c)]
    if not cal_ids:
        cal_ids = ["primary"]

    day_start = plan_datetime(plan_date, "06:00")
    day_end = plan_datetime(plan_date, "20:00")
    time_min = day_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_max = day_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    payload = {
        "timeMin": time_min,
        "timeMax": time_max,
        "items": [{"id": cid} for cid in cal_ids],
    }
    url = f"{CALENDAR_API_BASE}/freeBusy"
    try:
        data = _request_json("POST", url, token=token, payload=payload)
    except CalendarAPIError as e:
        warn(f"freeBusy query failed: {e}")
        return []

    calendars = data.get("calendars") if isinstance(data.get("calendars"), dict) else {}
    busy_intervals = []
    for cid, cal_data in calendars.items():
        if not isinstance(cal_data, dict):
            continue
        busy_list = cal_data.get("busy") if isinstance(cal_data.get("busy"), list) else []
        for interval in busy_list:
            if not isinstance(interval, dict):
                continue
            s_str = interval.get("start")
            e_str = interval.get("end")
            if s_str and e_str:
                try:
                    s_dt = datetime.fromisoformat(s_str.replace("Z", "+00:00")).astimezone(eat.EAT)
                    e_dt = datetime.fromisoformat(e_str.replace("Z", "+00:00")).astimezone(eat.EAT)
                    busy_intervals.append((s_dt, e_dt))
                except Exception:
                    pass
    return busy_intervals


def find_free_slot(
    anchor_start: str | datetime,
    duration_min: int = 25,
    busy_intervals: list[tuple[datetime, datetime]] | None = None,
    buffer_min: int = 10,
    window_end: str = "19:45",
    plan_date: str = "",
    placed_blocks: list[tuple[datetime, datetime]] | None = None,
) -> tuple[datetime, datetime] | None:
    """Find a free slot starting at or after anchor_start, shifting forward in 15-min increments.

    Checks collision with busy_intervals and placed_blocks, including buffer_min (10 min).
    Stops if no slot fits before window_end (returns None -> calendar_full).
    """
    if busy_intervals is None:
        busy_intervals = []
    if placed_blocks is None:
        placed_blocks = []

    if isinstance(anchor_start, str):
        if not plan_date:
            raise ValueError("plan_date is required when anchor_start is a string time (HH:MM)")
        curr = plan_datetime(plan_date, anchor_start)
    elif isinstance(anchor_start, datetime):
        curr = anchor_start
    else:
        raise TypeError(f"Invalid anchor_start type: {type(anchor_start)}")

    if not plan_date:
        plan_date = curr.strftime("%Y-%m-%d")

    w_end_dt = plan_datetime(plan_date, window_end)
    duration = timedelta(minutes=duration_min)
    buffer = timedelta(minutes=buffer_min)
    step = timedelta(minutes=15)

    all_blocked = []
    for b_start, b_end in busy_intervals:
        all_blocked.append((b_start - buffer, b_end + buffer))
    for p_start, p_end in placed_blocks:
        all_blocked.append((p_start, p_end))

    while curr + duration <= w_end_dt:
        slot_end = curr + duration
        collides = False
        for b_start, b_end in all_blocked:
            if max(curr, b_start) < min(slot_end, b_end):
                collides = True
                break
        if not collides:
            return curr, slot_end
        curr += step

    return None


def _list_existing_events(
    calendar_id: str,
    plan_date: str,
    token: str,
) -> list[dict]:
    day_start = plan_datetime(plan_date, "00:00")
    day_end = day_start + timedelta(days=1)
    time_min = day_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_max = day_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    endpoint = _calendar_url(calendar_id, "/events")
    events: list[dict] = []
    page_token = ""
    for _ in range(20):
        params = [
            ("privateExtendedProperty", f"source={SOURCE}"),
            ("privateExtendedProperty", f"plan_date={plan_date}"),
            ("timeMin", time_min),
            ("timeMax", time_max),
            ("timeZone", TIMEZONE_NAME),
            ("singleEvents", "true"),
            ("showDeleted", "false"),
            ("maxResults", "2500"),
        ]
        if page_token:
            params.append(("pageToken", page_token))
        url = endpoint + "?" + urllib.parse.urlencode(params)
        body = _request_json("GET", url, token=token)
        page_items = body.get("items") if isinstance(body.get("items"), list) else []
        events.extend(item for item in page_items if isinstance(item, dict))
        page_token = str(body.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return events


def _existing_by_slot(events: list[dict], plan_date: str) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        private = ((ev.get("extendedProperties") or {}).get("private") or {})
        if not isinstance(private, dict):
            continue
        if str(private.get("source") or "") != SOURCE:
            continue
        if str(private.get("plan_date") or "") != plan_date:
            continue
        slot_key = normalize_slot_key(private.get("slot_key"))
        if slot_key:
            grouped.setdefault(slot_key, []).append(ev)
    return grouped


def resolve_battle_plan_calendar_id(calendar_id: str | None = None) -> tuple[str, str]:
    cal = clean_env_value(
        calendar_id if calendar_id is not None else os.getenv(CALENDAR_ID_ENV)
    )
    if not cal:
        return "", f"{CALENDAR_ID_ENV} is not configured"
    if cal.lower() in {"primary", "me"}:
        return "", "refusing to touch the primary calendar"
    forbidden = clean_env_value(
        os.getenv("GCAL_PRIMARY_CAL_ID") or os.getenv("GCAL_FORBIDDEN_CAL_ID")
    )
    if forbidden and cal.lower() == forbidden.lower():
        return "", "refusing to touch the primary calendar"
    return cal, ""


# ---------------------------------------------------------------------------
# Live read-only calendar query (used by /calendar in handle_telegram_voice.py)
# ---------------------------------------------------------------------------

BATTLE_PLAN_CALENDAR_NAME = "Life Command \u2014 Battle Plan"
PRIMARY_CALENDAR_LABEL = "Primary"
BATTLE_PLAN_CALENDAR_LABEL = "Battle Plan"
MISSING_CREDENTIALS_ERROR = (
    "Google Calendar credentials are not configured "
    "(set GCAL_ACCESS_TOKEN or GCAL_CLIENT_ID/GCAL_CLIENT_SECRET/GCAL_REFRESH_TOKEN)"
)


def _event_time_label(value: object, time_format: str = "%H:%M") -> str:
    if not isinstance(value, dict):
        return ""
    dt = value.get("dateTime")
    if dt:
        try:
            parsed = datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(eat.EAT).strftime(time_format)
        except Exception:
            text_dt = str(dt)
            return text_dt[11:16] if len(text_dt) >= 16 else text_dt
    date_val = value.get("date")
    if date_val:
        return str(date_val)[:10]
    return ""


def _event_eat_date(start_raw: object) -> str:
    if not isinstance(start_raw, dict):
        return ""
    date_val = start_raw.get("date")
    if date_val:
        return str(date_val)[:10]
    dt = start_raw.get("dateTime")
    if dt:
        try:
            parsed = datetime.fromisoformat(str(dt).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(eat.EAT).strftime("%Y-%m-%d")
        except Exception:
            text_dt = str(dt)
            return text_dt[:10] if len(text_dt) >= 10 else ""
    return ""


def _parse_calendar_ids(value: object) -> list[str]:
    return [
        clean_env_value(part)
        for part in str(value or "").split(",")
        if clean_env_value(part)
    ]


def resolve_busy_calendar_ids(busy_cal_ids: list[str] | None = None) -> list[str]:
    """Resolve calendars to include besides the Battle Plan calendar.

    `GCAL_BUSY_CAL_IDS` is a comma-separated list; when unset/empty it falls
    back to `primary`, matching the sync free/busy behavior.
    """
    if busy_cal_ids is not None:
        ids = [clean_env_value(c) for c in busy_cal_ids if clean_env_value(c)]
    else:
        ids = _parse_calendar_ids(os.getenv("GCAL_BUSY_CAL_IDS"))
    if not ids:
        ids = ["primary"]
    out: list[str] = []
    seen: set[str] = set()
    for cid in ids:
        key = cid.lower()
        if key in {"me"}:
            cid = "primary"
            key = "primary"
        if key in seen:
            continue
        seen.add(key)
        out.append(cid)
    return out


def _calendar_entry_label(calendar_id: str, *, is_battle_plan: bool = False) -> str:
    if is_battle_plan:
        return BATTLE_PLAN_CALENDAR_LABEL
    cid = clean_env_value(calendar_id).lower()
    if cid in {"primary", "me"}:
        return PRIMARY_CALENDAR_LABEL
    return clean_env_value(calendar_id) or "Calendar"


def _fetch_calendar_events(
    calendar_id: str,
    label: str,
    time_min: str,
    time_max: str,
    token: str,
) -> list[dict]:
    params_base = [
        ("timeMin", time_min),
        ("timeMax", time_max),
        ("timeZone", TIMEZONE_NAME),
        ("singleEvents", "true"),
        ("orderBy", "startTime"),
        ("showDeleted", "false"),
        ("maxResults", "250"),
    ]
    endpoint = _calendar_url(calendar_id, "/events")
    events: list[dict] = []
    page_token = ""
    for _ in range(10):
        params = list(params_base)
        if page_token:
            params.append(("pageToken", page_token))
        url = endpoint + "?" + urllib.parse.urlencode(params)
        body = _request_json("GET", url, token=token)
        page_items = body.get("items") if isinstance(body.get("items"), list) else []
        for ev in page_items:
            if not isinstance(ev, dict):
                continue
            if str(ev.get("status") or "").strip().lower() == "cancelled":
                continue
            start_raw = ev.get("start") if isinstance(ev.get("start"), dict) else {}
            end_raw = ev.get("end") if isinstance(ev.get("end"), dict) else {}
            all_day = bool(start_raw.get("date") and not start_raw.get("dateTime"))
            events.append(
                {
                    "id": str(ev.get("id") or ""),
                    "summary": str(ev.get("summary") or "(no title)").strip() or "(no title)",
                    "start": _event_time_label(start_raw),
                    "end": _event_time_label(end_raw),
                    "start_iso": str(start_raw.get("dateTime") or start_raw.get("date") or ""),
                    "end_iso": str(end_raw.get("dateTime") or end_raw.get("date") or ""),
                    "date": _event_eat_date(start_raw),
                    "all_day": all_day,
                    "location": str(ev.get("location") or "").strip(),
                    "status": str(ev.get("status") or "confirmed").strip().lower(),
                    "calendar_id": calendar_id,
                    "calendar_label": label,
                }
            )
        page_token = str(body.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return events


def _event_sort_key(event: dict) -> str:
    date = str(event.get("date") or "").strip()
    if event.get("all_day"):
        return f"{date}T00:00:00"
    start = str(event.get("start") or "").strip()
    if date and re.fullmatch(r"\d{2}:\d{2}", start):
        return f"{date}T{start}:00"
    iso = str(event.get("start_iso") or "")
    if iso:
        try:
            parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(eat.EAT).strftime("%Y-%m-%dT%H:%M:%S")
        except Exception:
            return iso
    return f"{date}T99:99:99"


def list_battle_plan_events(
    plan_date: str | None = None,
    *,
    now: datetime | None = None,
    calendar_id: str | None = None,
    access_token: str | None = None,
    days: int = 1,
    include_busy_calendars: bool = False,
    busy_cal_ids: list[str] | None = None,
) -> dict:
    """List live events for EAT date(s) from the Battle Plan calendar and extras.

    Read-only: never creates, updates, or deletes events. By default this
    queries the dedicated Battle Plan calendar for one EAT date (backward
    compatible). Pass `days=2` and `include_busy_calendars=True` to read today
    and tomorrow across `GCAL_BATTLE_PLAN_CAL_ID` plus `GCAL_BUSY_CAL_IDS`
    (default `primary`). Each event includes id, summary, start, end, location,
    status, all_day, start_iso/end_iso, date (EAT YYYY-MM-DD), calendar_id, and
    calendar_label ("Battle Plan", "Primary", ...).
    """
    base_date = plan_date or eat.eat_date(now)
    try:
        day_count = max(1, int(days or 1))
    except (TypeError, ValueError):
        day_count = 1
    summary = {
        "enabled": False,
        "plan_date": base_date,
        "start_date": base_date,
        "end_date": base_date,
        "dates": [],
        "calendar_id": "",
        "calendars": [],
        "events": [],
        "errors": [],
    }
    is_enabled = env_truthy(ENABLED_ENV, default=False)
    summary["enabled"] = is_enabled
    if not is_enabled:
        log("GCAL_ENABLED is off/unset; skipping live calendar query.")
        return summary

    if plan_date is None:
        plan_date = eat.eat_date(now)
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(plan_date)):
        summary["errors"].append(f"invalid plan_date: {plan_date!r}")
        return summary
    else:
        try:
            datetime.strptime(plan_date, "%Y-%m-%d")
        except ValueError:
            summary["errors"].append(f"invalid plan_date: {plan_date!r}")
            return summary
    summary["plan_date"] = plan_date
    summary["start_date"] = plan_date

    day_start = plan_datetime(plan_date, "00:00")
    day_end = day_start + timedelta(days=day_count)
    dates = [
        (day_start + timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in range(day_count)
    ]
    summary["dates"] = dates
    summary["end_date"] = dates[-1]

    cal_entries: list[tuple[str, str]] = []
    cal_id, cal_error = resolve_battle_plan_calendar_id(calendar_id)
    if cal_error:
        warn(cal_error)
        summary["errors"].append(cal_error)
    else:
        summary["calendar_id"] = cal_id
        cal_entries.append((cal_id, BATTLE_PLAN_CALENDAR_LABEL))

    if include_busy_calendars:
        known = {cid.lower() for cid, _ in cal_entries}
        for extra_id in resolve_busy_calendar_ids(busy_cal_ids):
            if extra_id.lower() in known:
                continue
            known.add(extra_id.lower())
            cal_entries.append(
                (extra_id, _calendar_entry_label(extra_id, is_battle_plan=False))
            )
    summary["calendars"] = [
        {"id": cid, "label": label} for cid, label in cal_entries
    ]
    if not cal_entries:
        return summary

    token = clean_env_value(access_token) if access_token is not None else resolve_access_token()
    if not token:
        warn(MISSING_CREDENTIALS_ERROR)
        summary["errors"].append(MISSING_CREDENTIALS_ERROR)
        return summary

    time_min = day_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    time_max = day_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_events: list[dict] = []
    for cid, label in cal_entries:
        try:
            fetched = _fetch_calendar_events(cid, label, time_min, time_max, token)
        except CalendarAPIError as e:
            warn(f"Could not list {label} calendar events: {e}")
            if label == BATTLE_PLAN_CALENDAR_LABEL:
                summary["errors"].append(str(e))
            else:
                summary["errors"].append(f"{label}: {e}")
            continue
        all_events.extend(fetched)

    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for ev in all_events:
        ev_id = str(ev.get("id") or "")
        if ev_id:
            key = (str(ev.get("calendar_id") or "").lower(), ev_id)
            if key in seen:
                continue
            seen.add(key)
        deduped.append(ev)
    summary["events"] = sorted(deduped, key=_event_sort_key)
    return summary


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def sync_calendar_blocks(
    plan_date: str | None = None,
    *,
    now: datetime | None = None,
    enabled: bool | None = None,
    calendar_id: str | None = None,
    access_token: str | None = None,
    focus_state: object | None = None,
    focus_state_path: Path | str | None = None,
    activity_log_path: Path | str | None = None,
    items: list[dict] | None = None,
) -> dict:
    summary = {
        "enabled": False,
        "plan_date": plan_date or eat.eat_date(now),
        "created": [],
        "updated": [],
        "skipped_slots": [],
        "calendar_full": [],
        "errors": [],
    }

    is_enabled = env_truthy(ENABLED_ENV, default=False) if enabled is None else bool(enabled)
    summary["enabled"] = is_enabled
    if not is_enabled:
        log("GCAL_ENABLED is off/unset; skipping calendar sync.")
        return summary

    if plan_date is None:
        plan_date = eat.eat_date(now)
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(plan_date)):
        summary["errors"].append(f"invalid plan_date: {plan_date!r}")
        return summary
    else:
        try:
            datetime.strptime(plan_date, "%Y-%m-%d")
        except ValueError:
            summary["errors"].append(f"invalid plan_date: {plan_date!r}")
            return summary
    summary["plan_date"] = plan_date

    cal_id, cal_error = resolve_battle_plan_calendar_id(calendar_id)
    if cal_error:
        warn(cal_error)
        summary["errors"].append(cal_error)
        return summary

    token = clean_env_value(access_token) if access_token is not None else resolve_access_token()
    if not token:
        warn("No Google access token configured; issuing unauthenticated requests (will fail unless mocked).")

    blocked = blocked_slots_for_date(
        plan_date,
        focus_state,
        focus_state_path=focus_state_path,
        activity_log_path=activity_log_path,
    )
    plan_items = items if isinstance(items, list) and items else load_battle_plan_items()
    if len(plan_items) < len(SLOTS):
        plan_items = list(plan_items) + _default_items()[len(plan_items):]

    if all(slot["slot_key"] in blocked for slot in SLOTS):
        log(
            f"All {len(SLOTS)} Battle Plan slots are skipped for {plan_date} "
            f"(snoozed/skipped in focus state); no calendar calls."
        )
        for slot in SLOTS:
            summary["skipped_slots"].append(slot["slot_key"])
        return summary

    try:
        existing_events = _list_existing_events(cal_id, plan_date, token)
        busy_intervals = fetch_busy_intervals(plan_date, token)
    except CalendarAPIError as e:
        warn(str(e))
        summary["errors"].append(str(e))
        return summary

    existing = _existing_by_slot(existing_events, plan_date)
    endpoint = _calendar_url(cal_id, "/events")

    placed_blocks: list[tuple[datetime, datetime]] = []

    for idx, slot in enumerate(SLOTS):
        slot_key = slot["slot_key"]
        item = plan_items[idx] if idx < len(plan_items) else _default_items()[idx]

        if slot_key in blocked:
            log(f"Skipping {slot_key} for {plan_date}: marked snoozed/skipped in focus state.")
            summary["skipped_slots"].append(slot_key)
            continue

        duration_min = int(item.get("timebox_min") or 25)
        slot_range = find_free_slot(
            slot["start"],
            duration_min=duration_min,
            busy_intervals=busy_intervals,
            buffer_min=10,
            window_end="19:45",
            plan_date=plan_date,
            placed_blocks=placed_blocks,
        )

        if slot_range is None:
            log(f"Calendar full: no slot available for {slot_key} before 19:45 EAT.")
            summary["calendar_full"].append(slot_key)
            continue

        start_dt, end_dt = slot_range
        placed_blocks.append((start_dt, end_dt))

        adjusted_slot = dict(slot)
        adjusted_slot["start"] = start_dt.strftime("%H:%M")
        adjusted_slot["end"] = end_dt.strftime("%H:%M")

        matches = existing.get(slot_key) or []
        try:
            if matches:
                current = matches[0]
                current_id = str(current.get("id") or "")
                if not current_id:
                    raise CalendarAPIError(f"Existing event for {slot_key} has no id")
                current_private = (
                    ((current.get("extendedProperties") or {}).get("private")) or {}
                )
                payload = _event_payload(
                    plan_date,
                    adjusted_slot,
                    item,
                    existing_private=current_private if isinstance(current_private, dict) else None,
                )
                payload["start"]["dateTime"] = start_dt.isoformat()
                payload["end"]["dateTime"] = end_dt.isoformat()
                _request_json(
                    "PATCH",
                    _calendar_url(cal_id, f"/events/{urllib.parse.quote(current_id, safe='')}"),
                    token=token,
                    payload=payload,
                )
                summary["updated"].append(slot_key)
                log(f"Updated {slot_key} for {plan_date} at {adjusted_slot['start']}-{adjusted_slot['end']} (event {current_id}).")
                for duplicate in matches[1:]:
                    dup_id = str(duplicate.get("id") or "")
                    if not dup_id:
                        continue
                    try:
                        _request_json(
                            "DELETE",
                            _calendar_url(cal_id, f"/events/{urllib.parse.quote(dup_id, safe='')}"),
                            token=token,
                        )
                    except CalendarAPIError:
                        pass
            else:
                payload = _event_payload(plan_date, adjusted_slot, item)
                payload["start"]["dateTime"] = start_dt.isoformat()
                payload["end"]["dateTime"] = end_dt.isoformat()
                created = _request_json("POST", endpoint, token=token, payload=payload)
                summary["created"].append(slot_key)
                log(
                    f"Created {slot_key} for {plan_date} at {adjusted_slot['start']}-{adjusted_slot['end']} "
                    f"(event {created.get('id', '?')})."
                )
        except CalendarAPIError as e:
            warn(f"Failed to upsert {slot_key}: {e}")
            summary["errors"].append(f"{slot_key}: {e}")

    return summary


sync = sync_calendar_blocks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Sync Battle Plan blocks to Google Calendar")
    ap.add_argument("--date", help="Plan date in EAT (YYYY-MM-DD); defaults to today EAT")
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Build payloads and print them without calling Google Calendar",
    )
    args = ap.parse_args(argv)

    if args.dry_run:
        date = args.date or eat.eat_date()
        items = load_battle_plan_items()
        for idx, slot in enumerate(SLOTS):
            print(json.dumps(
                _event_payload(date, slot, items[idx] if idx < len(items) else _default_items()[idx]),
                ensure_ascii=False,
                indent=2,
            ))
        return 0

    summary = sync_calendar_blocks(args.date)
    log(
        f"Done date={summary['plan_date']} enabled={summary['enabled']} "
        f"created={len(summary['created'])} updated={len(summary['updated'])} "
        f"skipped={len(summary['skipped_slots'])} calendar_full={len(summary['calendar_full'])} errors={len(summary['errors'])}"
    )
    return 0 if not summary["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
