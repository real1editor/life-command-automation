#!/usr/bin/env python3
"""EAT (UTC+3) schedule routing and hard quiet-hours helpers (stdio only).

Windows (East Africa Time, UTC+3):
  morning   : 05:00-06:00 EAT  (02:00-03:00 UTC)  Morning Command Package
  flash     : 06:00-20:00 EAT  (03:00-17:00 UTC)  silent daytime flash radar
  night_mute: 20:00-05:00 EAT  (17:00-02:00 UTC)  overnight window label

Rules:
- Audio briefings are allowed ONLY in the morning window, on the first morning
  run (never on retries or flash/daytime runs).
- Telegram senders in send_telegram.py and handle_telegram_callback.py deliver
  24/7 (no night mute). The quiet-hours helper remains for callers that still
  queue non-critical overnight items into the 05:00 EAT Morning Command Package.
- The morning workflow is scheduled at 04:55 EAT (01:55 UTC) to absorb GitHub
  cron jitter. If it starts inside the 5-minute pre-window buffer, callers may
  wait until 05:00 EAT before sending.
"""
from __future__ import annotations

import os
from datetime import datetime, time as dtime, timedelta, timezone

EAT = timezone(timedelta(hours=3), name="EAT")

MORNING_START = dtime(5, 0)
MORNING_END = dtime(6, 0)
FLASH_END = dtime(20, 0)

MORNING_WINDOW = "05:00-06:00"
FLASH_WINDOW = "06:00-20:00"
NIGHT_MUTE_WINDOW = "20:00-05:00"

WINDOW_MORNING = "morning"
WINDOW_FLASH = "flash"
WINDOW_NIGHT_MUTE = "night_mute"

# Staggered EAT slots for public @as_hakimo posts. Workflow crons use these
# exact EAT times (UTC = EAT - 3h) so items never dump together in one minute.
DIRECT_POST_SLOTS_EAT = (
    "06:00",
    "10:00",
    "12:00",
    "15:00",
    "18:00",
    "20:30",
    "23:00",
)
_DIRECT_POST_SLOT_TIMES: tuple[tuple[int, int], ...] = tuple(
    (int(slot.split(":")[0]), int(slot.split(":")[1])) for slot in DIRECT_POST_SLOTS_EAT
)

# Morning workflow cron is 01:55 UTC = 04:55 EAT; allow a small pre-window wait.
PRE_MORNING_GRACE_SECONDS = 300


def to_eat(now: datetime | None = None) -> datetime:
    """Return an aware datetime in EAT. Naive datetimes are assumed UTC."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(EAT)


def eat_date(now: datetime | None = None) -> str:
    """EAT calendar date as YYYY-MM-DD."""
    return to_eat(now).strftime("%Y-%m-%d")


def eat_window(now: datetime | None = None) -> str:
    """Return 'morning', 'flash', or 'night_mute' for the given instant."""
    t = to_eat(now).time().replace(microsecond=0)
    if MORNING_START <= t < MORNING_END:
        return WINDOW_MORNING
    if MORNING_END <= t < FLASH_END:
        return WINDOW_FLASH
    return WINDOW_NIGHT_MUTE


# Short aliases kept for callers/tests.
get_eat_now = to_eat
get_eat_window = eat_window
window_for = eat_window
is_night_mute = lambda now=None: eat_window(now) == WINDOW_NIGHT_MUTE  # noqa: E731


def is_morning(now: datetime | None = None) -> bool:
    return eat_window(now) == WINDOW_MORNING


def is_flash(now: datetime | None = None) -> bool:
    return eat_window(now) == WINDOW_FLASH


def route_run_mode(run_mode: str | None = None, now: datetime | None = None) -> str:
    """Resolve effective mode from RUN_MODE + clock, enforcing quiet hours.

    - Empty run_mode => clock window (morning/flash/night_mute).
    - Explicit 'morning' => morning only when clock is morning; otherwise
      returns the actual clock window so callers can block/late-handle safely.
    - Explicit 'flash' => flash only in flash window; otherwise clock window.
    """
    mode = (run_mode if run_mode is not None else os.getenv("RUN_MODE", "")).strip().lower()
    clock = eat_window(now)
    if mode in {WINDOW_MORNING, WINDOW_FLASH, WINDOW_NIGHT_MUTE}:
        # Clock window always wins for outbound safety.
        if mode == clock:
            return mode
        return clock
    return clock


def should_send_audio(
    run_mode: str | None = None,
    now: datetime | None = None,
    *,
    enabled: bool = True,
    is_retry: bool = False,
) -> bool:
    """Audio briefing gate: enabled + morning run + morning window + not a retry."""
    if not enabled or is_retry:
        return False
    mode = (run_mode if run_mode is not None else os.getenv("RUN_MODE", "")).strip().lower()
    if mode and mode != WINDOW_MORNING:
        return False
    return eat_window(now) == WINDOW_MORNING


def seconds_until_morning_window(now: datetime | None = None) -> int:
    """Seconds until the next 05:00 EAT, or 0 if already in morning/flash.

    Only a small pre-morning buffer (<= PRE_MORNING_GRACE_SECONDS) is meant to
    be waited on in CI; callers decide whether to wait.
    """
    eat_now = to_eat(now)
    window = eat_window(eat_now)
    if window != WINDOW_NIGHT_MUTE:
        return 0
    target = eat_now.replace(hour=5, minute=0, second=0, microsecond=0)
    if eat_now.time() >= MORNING_END:
        target = target + timedelta(days=1)
    delta = (target - eat_now).total_seconds()
    return max(0, int(round(delta)))


def morning_pre_window_wait(now: datetime | None = None) -> int:
    """Return seconds to wait when starting in the 04:55-05:00 EAT cron buffer.

    Returns 0 outside that narrow buffer; never asks callers to sleep hours.
    """
    eat_now = to_eat(now)
    wait = seconds_until_morning_window(eat_now)
    if 0 < wait <= PRE_MORNING_GRACE_SECONDS:
        return wait
    return 0


def wait_for_morning_window(
    now: datetime | None = None,
    *,
    sleep_fn=None,
) -> datetime:
    """Wait (at most 5 min) if launched in the 04:55-05:00 EAT cron buffer.

    Returns the (possibly advanced) aware EAT datetime. Tests can inject
    sleep_fn to avoid real sleeps.
    """
    eat_now = to_eat(now)
    wait = morning_pre_window_wait(eat_now)
    if wait > 0:
        if sleep_fn is not None:
            sleep_fn(wait)
        return eat_now + timedelta(seconds=wait)
    return eat_now


def quiet_hours_blocked(now: datetime | None = None, *, enabled: bool = True) -> bool:
    """True when outbound Telegram pings must be suppressed."""
    return bool(enabled) and eat_window(now) == WINDOW_NIGHT_MUTE


def direct_post_slot(now: datetime | None = None) -> str:
    """Return the staggered EAT slot label active at ``now`` (e.g. '12:00').

    Before the first slot of the day (00:00-05:59 EAT) the previous day's
    23:00 slot remains active so late-night posts still map to one slot.
    """
    eat_now = to_eat(now)
    hm = (eat_now.hour, eat_now.minute)
    chosen: tuple[int, int] | None = None
    for slot_hm in _DIRECT_POST_SLOT_TIMES:
        if hm >= slot_hm:
            chosen = slot_hm
    if chosen is None:
        chosen = _DIRECT_POST_SLOT_TIMES[-1]
    return f"{chosen[0]:02d}:{chosen[1]:02d}"


def direct_post_slot_key(now: datetime | None = None) -> str:
    """Unique per-(EAT date, staggered slot) idempotency key."""
    eat_now = to_eat(now)
    hm = (eat_now.hour, eat_now.minute)
    active_date = eat_now.date()
    if hm < _DIRECT_POST_SLOT_TIMES[0]:
        active_date = active_date - timedelta(days=1)
    return f"{active_date.isoformat()}|{direct_post_slot(eat_now)}"


def direct_post_slot_index(now: datetime | None = None) -> int:
    """Zero-based index of the active staggered EAT slot (0..6)."""
    return DIRECT_POST_SLOTS_EAT.index(direct_post_slot(now))
