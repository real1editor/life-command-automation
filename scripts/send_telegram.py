#!/usr/bin/env python3
"""Send Telegram notifications for this system (stdlib only).

Modes:
  --mode focus    : send latest focus/checklist report or a provided message
  --mode jobs     : send high-match (>=7) drafted jobs not yet alerted
  --mode digest   : send ADHD-friendly digest from data/daily_emails.json
  --mode content  : send draft preview cards to Telegram HQ only (never auto-publishes).
                    Optional --include-drafted or --force-latest N adds the newest
                    DraftedInBuffer rows that are not yet in posted_content.
  --mode test     : send a small test message
  --mode voice    : send a Telegram voice note via sendVoice

Delivery:
  All modes send 24/7. There is no 20:00-05:00 EAT night mute, so AI SPACE
  digests/job leads/check-ins, Social HQ preview cards, and approved AI post
  publishes go out immediately. The dedicated 05:00-06:00 EAT morning command
  briefing remains the daily planning anchor.

Env:
  TELEGRAM_BOT_TOKEN (required to actually send)
  TELEGRAM_CHAT_ID   (AI SPACE private hub -1005632504727: digests/jobs/focus destination)
  TELEGRAM_HQ_CHAT_ID (Social HQ -1005664780089; required for HQ social draft previews; no fallback)
  TELEGRAM_CHANNEL_ID (AI post @as_hakimo -1006031780707; never used by --mode content)
  JOB_TRACKER, CONTENT_QUEUE, DAILY_EMAILS_JSON, REPORTS_DIR
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import inspect
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from datetime import datetime, timezone, timedelta

# Canonical job keys are shared with fetch_inputs so alert dedupe/callback ids
# stay consistent across the fetch and alert senders.
import fetch_inputs as fi
import eat_schedule as eat
from content_safety import (
    CHANNEL_PROFILES,
    format_for_channel,
    normalize_channel,
    strip_boilerplate,
    strip_meta_preamble,
    reject_placeholder_topic,
    reject_social_blocklist,
)

try:
    import publish_ledger as pl
except ImportError:  # imported as part of the scripts package
    from scripts import publish_ledger as pl

ROOT = Path(__file__).resolve().parents[1]
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
DAILY_EMAILS_JSON = ROOT / os.getenv("DAILY_EMAILS_JSON", "data/daily_emails.json")
REPORTS_DIR = ROOT / os.getenv("REPORTS_DIR", "reports")
STATE_FILE = ROOT / "data/.telegram_state.json"
RECEIPT_FILE = ROOT / "data/.telegram_delivery_receipt.json"

# Pinned routing IDs. HQ previews must never be redirected by a stale/deleted
# repository secret or variable that happens to be named TELEGRAM_HQ_CHAT_ID.
SOCIAL_HQ_CHAT_ID = "-1005664780089"
AI_SPACE_CHAT_ID = "-1005632504727"
PUBLIC_CHANNEL_CHAT_ID = "@as_hakimo"
PUBLIC_CHANNEL_NUMERIC_ID = "-1006031780707"
PRIVATE_DELIVERY_MODES = ("focus", "voice")

SEND_SPACING_SECONDS = 1.0
_LAST_SEND_MONO = 0.0
CONTENT_HASH_TTL_DAYS = pl.PUBLISH_TTL_DAYS

_LAST_SELECTED_DOMAIN = None


def pace_telegram_send() -> None:
    """Light ~1s spacing between Telegram API requests to avoid burst limits."""
    global _LAST_SEND_MONO
    if SEND_SPACING_SECONDS <= 0:
        return
    now = time.monotonic()
    if _LAST_SEND_MONO:
        wait = SEND_SPACING_SECONDS - (now - _LAST_SEND_MONO)
        if wait > 0:
            time.sleep(wait)
    _LAST_SEND_MONO = time.monotonic()


def log(msg: str) -> None:
    print(f"[telegram] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[telegram][WARN] {msg}", file=sys.stderr, flush=True)


def clean_env_value(value: object) -> str:
    """Trim env/config values and strip accidental surrounding quotes."""
    s = str(value or "").strip()
    while True:
        cleaned = s.strip().strip("\"'").strip()
        if cleaned == s:
            return cleaned
        s = cleaned


def mask_chat_id(chat_id: object) -> str:
    """Safe log representation of a Telegram target chat id."""
    s = clean_env_value(chat_id)
    if not s:
        return "(unset)"
    if len(s) <= 4:
        return "*" * len(s)
    if len(s) <= 8:
        return f"{s[:1]}...{s[-2:]}"
    return f"{s[:4]}...{s[-4:]}"


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _forbidden_chat_targets() -> set[str]:
    """Chats that must never receive private focus/voice deliveries."""
    targets = {
        PUBLIC_CHANNEL_CHAT_ID.lower(),
        PUBLIC_CHANNEL_NUMERIC_ID,
        SOCIAL_HQ_CHAT_ID,
    }
    for key in ("TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID"):
        val = clean_env_value(os.getenv(key))
        if val:
            targets.add(val.lower())
    return targets


def _is_forbidden_chat_target(chat_id: object) -> bool:
    cleaned = clean_env_value(chat_id).lower()
    return bool(cleaned) and cleaned in _forbidden_chat_targets()


def resolve_private_mode_chat_id(mode: str, explicit_chat_id: object = None) -> str | None:
    """Resolve focus/voice destination with strict AI SPACE (TELEGRAM_CHAT_ID) isolation.

    Returns the target chat id or None (after warning) when the send must be refused.
    """
    if mode not in PRIVATE_DELIVERY_MODES:
        return clean_env_value(explicit_chat_id) or clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))

    enforced = clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))
    explicit = clean_env_value(explicit_chat_id)

    if not enforced:
        warn(
            f"Mode {mode} refused: TELEGRAM_CHAT_ID (AI SPACE) not set; "
            "refusing to send private delivery to a fallback target."
        )
        return None
    if _is_forbidden_chat_target(enforced):
        warn(
            f"Mode {mode} refused: TELEGRAM_CHAT_ID {mask_chat_id(enforced)} matches a "
            "forbidden public channel / Social HQ target."
        )
        return None
    if explicit and explicit != enforced:
        warn(
            f"Mode {mode} refused: explicit chat_id {mask_chat_id(explicit)} differs from "
            f"AI SPACE TELEGRAM_CHAT_ID {mask_chat_id(enforced)}."
        )
        return None
    return enforced


def _extract_message_id(body: str | bytes) -> int | str | None:
    """Extract Telegram result.message_id from a JSON response body when present."""
    try:
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        obj = json.loads(body)
        if isinstance(obj, dict):
            result = obj.get("result")
            if isinstance(result, dict) and result.get("message_id") is not None:
                return result.get("message_id")
            if obj.get("message_id") is not None:
                return obj.get("message_id")
    except Exception:
        pass
    return None


def _safe_write_receipt(
    mode: str,
    ok: bool,
    message_id: object = None,
    now: datetime | None = None,
    *,
    target_chat_id: object = None,
) -> None:
    try:
        write_delivery_receipt(
            mode or "unknown",
            ok,
            message_id,
            now,
            target_chat_id=target_chat_id,
        )
    except Exception as e:
        warn(f"Failed to write delivery receipt: {e}")


def write_delivery_receipt(
    mode: str,
    ok: bool,
    message_id: object = None,
    now: datetime | None = None,
    target_chat_id: object = None,
    *,
    receipt_path: str | Path | None = None,
    chat_id: object = None,
) -> None:
    """Atomically write/update the delivery receipt file after every send.

    Fields written (all values are persisted across calls):
      - last_delivered_mode: current mode name
      - last_delivered_date: EAT YYYY-MM-DD (UTC+3)
      - target_chat_id: actual resolved chat_id the message was sent to
      - delivered_at_utc: ISO-8601 UTC timestamp
      - delivered_at_eat: EAT timestamp (UTC+3) as YYYY-MM-DD HH:MM:SS
      - ok: whether the send reported success
      - message_id: Telegram message_id from API response
      - modes: dict keyed by mode, each with the above fields from its last send
    """
    path = Path(receipt_path) if receipt_path is not None else RECEIPT_FILE
    receipt: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                receipt = loaded
        except Exception:
            receipt = {}

    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    utc_dt = now.astimezone(timezone.utc)
    eat_dt = eat.to_eat(utc_dt)
    eat_date = eat_dt.strftime("%Y-%m-%d")
    delivered_at_utc = utc_dt.isoformat()
    delivered_at_eat = eat_dt.strftime("%Y-%m-%d %H:%M:%S")

    if target_chat_id is None:
        target_chat_id = chat_id
    if target_chat_id is None:
        resolved_target = clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))
    else:
        resolved_target = clean_env_value(target_chat_id)

    entry = {
        "last_delivered_mode": mode,
        "last_delivered_date": eat_date,
        "target_chat_id": resolved_target,
        "delivered_at_utc": delivered_at_utc,
        "delivered_at_eat": delivered_at_eat,
        "ok": bool(ok),
        "message_id": message_id if message_id is not None else "",
    }
    receipt.update(entry)

    # persist a per-mode track map
    modes = receipt.get("modes")
    if not isinstance(modes, dict):
        modes = {}
    modes[mode] = dict(entry)
    receipt["modes"] = modes

    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: write a unique temp file in the same directory, then replace.
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}")
    try:
        tmp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    if not rows:
        return
    headers = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in headers})


def sanitize_telegram_text(text: str, channel: str = "telegram_private") -> str:
    """Remove raw Markdown, junk characters, fallback boilerplate and stray escapes."""
    return format_for_channel(strip_boilerplate(text), channel)


def _format_channel_for_send(mode: str | None, chat_id: object) -> str:
    """Map a send mode/chat to its formatter profile without changing routing.

    AI SPACE (TELEGRAM_CHAT_ID) is always private; Social HQ previews and the
    public @as_hakimo channel use the public profile.
    """
    mode_l = (mode or "").strip().lower()
    cid = clean_env_value(chat_id).lower()
    public_targets = {
        PUBLIC_CHANNEL_CHAT_ID.lower(),
        PUBLIC_CHANNEL_NUMERIC_ID,
        clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID")).lower(),
    }
    public_targets.discard("")
    if mode_l == "content" or cid in public_targets:
        return "telegram_public"
    if cid == AI_SPACE_CHAT_ID.lower():
        return "telegram_private"
    return "telegram_private"


def chunk(text: str, limit: int = 3800, channel: str = "telegram_private") -> list[str]:
    text = format_for_channel(strip_boilerplate(text), channel)
    if not text:
        return []
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


def _cb(domain: str, action: str, item_id: str) -> str:
    """Build a callback_data string and enforce Telegram's 64-byte UTF-8 limit."""
    raw = f"{domain}:{action}:{item_id}"
    data = raw.encode("utf-8")
    assert len(data) <= 64, f"callback_data exceeds 64 bytes ({len(data)}): {raw!r}"
    return raw


def short_id(value: str, length: int = 16) -> str:
    """Stable short id for callback_data (hex sha256 prefix)."""
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()[:max(6, min(length, 32))]


def focus_keyboard(item_id: str) -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ Done", "callback_data": _cb("focus", "done", item_id)},
        {"text": "⏰ Snooze 2h", "callback_data": _cb("focus", "snooze", item_id)},
    ]]}


def job_keyboard(item_id: str) -> dict:
    return {"inline_keyboard": [[
        {"text": "Approve draft", "callback_data": _cb("job", "approve", item_id)},
        {"text": "Skip", "callback_data": _cb("job", "skip", item_id)},
    ]]}


def social_keyboard(item_id: str) -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ Approve", "callback_data": _cb("social", "approve", item_id)},
        {"text": "⏭ Skip", "callback_data": _cb("social", "skip", item_id)},
        {"text": "✍️ Rewrite", "callback_data": _cb("social", "rewrite", item_id)},
    ]]}


def send_message(
    text: str,
    chat_id: str | None = None,
    reply_markup: dict | None = None,
    *,
    disable_notification: bool = False,
    respect_quiet_hours: bool = True,
    now=None,
    mode: str | None = None,
) -> bool:
    """Send a Telegram message. reply_markup (InlineKeyboardMarkup dict) is attached to the last chunk only.

    Delivery is 24/7: the historical 20:00-05:00 EAT night mute has been removed.
    respect_quiet_hours is accepted for backward compatibility only and never
    suppresses a send.
    """
    token = clean_env_value(os.getenv("TELEGRAM_BOT_TOKEN"))
    effective_mode = mode or "unknown"
    explicit_chat_id = clean_env_value(chat_id)
    if mode in PRIVATE_DELIVERY_MODES:
        resolved_private = resolve_private_mode_chat_id(mode, explicit_chat_id)
        if not resolved_private:
            _safe_write_receipt(
                effective_mode, False, None, now,
                target_chat_id=explicit_chat_id or clean_env_value(os.getenv("TELEGRAM_CHAT_ID")),
            )
            return False
        chat_id = resolved_private
    else:
        chat_id = explicit_chat_id or clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))

    channel = _format_channel_for_send(mode, chat_id)
    formatted = format_for_channel(strip_boilerplate(text), channel)
    if not token or not chat_id:
        warn(
            "TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set. Printing message instead of sending "
            f"(chat_id={mask_chat_id(chat_id)})."
        )
        import sys as _sys
        def _p(s: str) -> None:
            try:
                print(s)
            except UnicodeEncodeError:
                print(s.encode(_sys.stdout.encoding or "ascii", errors="replace").decode(_sys.stdout.encoding or "ascii"))
        _p("----- TELEGRAM MESSAGE -----")
        _p(formatted)
        if reply_markup:
            _p(f"[reply_markup] {json.dumps(reply_markup, ensure_ascii=False)}")
        _p("----------------------------")
        _safe_write_receipt(effective_mode, False, None, now, target_chat_id=chat_id)
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok_any = False
    last_message_id: int | str | None = None
    parts = chunk(formatted, channel=channel)
    for idx, part in enumerate(parts):
        payload = {
            "chat_id": chat_id,
            "text": part,
            "disable_web_page_preview": "true",
        }
        if channel in {"telegram_private", "telegram_public"}:
            payload["parse_mode"] = "HTML"
        if disable_notification:
            payload["disable_notification"] = "true"
        # attach buttons only to the final chunk so the action is unambiguous
        if reply_markup and idx == len(parts) - 1:
            payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        target = mask_chat_id(chat_id)
        try:
            pace_telegram_send()
            log(f"Telegram API sendMessage target chat_id={target} chunk={idx + 1}/{len(parts)}")
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 200 and resp.status < 300:
                    ok_any = True
                    msg_id = _extract_message_id(body)
                    if msg_id is not None:
                        last_message_id = msg_id
                    log(
                        f"Telegram API sendMessage OK chat_id={target} "
                        f"status={resp.status} response={body[:300]}"
                    )
                else:
                    warn(
                        f"Telegram API sendMessage non-2xx chat_id={target} "
                        f"status={resp.status} response={body[:300]}"
                    )
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            warn(
                f"Telegram API sendMessage HTTP {e.code} chat_id={target} "
                f"response={(detail or str(e.reason))[:300]}"
            )
            if e.code == 400 and "chat not found" in (detail or "").lower():
                warn("Hint: add this bot to the target group/channel (or make it admin for channels), or set TELEGRAM_CHAT_ID to a chat the bot has already seen.")
        except Exception as e:
            warn(f"Telegram API sendMessage FAILED chat_id={target} error={e}")

    _safe_write_receipt(
        effective_mode, ok_any, last_message_id, now, target_chat_id=chat_id
    )
    return ok_any


def send_voice(
    audio_path: str | Path,
    caption: str | None = None,
    chat_id: str | None = None,
    *,
    disable_notification: bool = False,
    respect_quiet_hours: bool = True,
    now=None,
    mode: str | None = None,
) -> bool:
    """Send a Telegram voice note via sendVoice using multipart/form-data (stdlib only).

    Returns False on missing token/chat/file or API error; never raises for network issues.
    For the Morning Command Package audio briefing, chat_id is pinned to TELEGRAM_CHAT_ID
    (AI SPACE) only; falling back to TELEGRAM_CHANNEL_ID or TELEGRAM_HQ_CHAT_ID is
    refused with a clear warning so the private channel is never accidentally exposed.
    Delivery is 24/7; respect_quiet_hours is accepted for backward compatibility only.
    """
    token = clean_env_value(os.getenv("TELEGRAM_BOT_TOKEN"))
    effective_mode = mode or "voice"
    # Morning Command Package audio briefing: pin target to TELEGRAM_CHAT_ID (AI SPACE)
    # and refuse to fall back to the public channel or Social HQ.
    # Match case-insensitively and ignore leading/trailing whitespace.
    is_morning_briefing = (
        caption
        and "Morning Command Package audio briefing".lower()
        in (caption or "").strip().lower()
    )
    forbidden = _forbidden_chat_targets()
    if mode in PRIVATE_DELIVERY_MODES:
        # Strict AI SPACE isolation for voice/focus modes: never send to the
        # public channel, Social HQ, or any other fallback chat.
        resolved = resolve_private_mode_chat_id(mode, chat_id)
        if not resolved:
            _safe_write_receipt(
                effective_mode, False, None, now,
                target_chat_id=clean_env_value(chat_id) or clean_env_value(os.getenv("TELEGRAM_CHAT_ID")),
            )
            return False
        chat_id = resolved
    elif is_morning_briefing:
        enforced = clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))
        if not enforced:
            warn(
                "Morning audio briefing aborted: TELEGRAM_CHAT_ID not set; "
                "refusing to send to TELEGRAM_CHANNEL_ID or TELEGRAM_HQ_CHAT_ID."
            )
            _safe_write_receipt(effective_mode, False, None, now, target_chat_id="")
            return False
        if enforced.lower() in forbidden:
            warn(
                f"Morning audio briefing aborted: TELEGRAM_CHAT_ID {enforced} "
                f"matches forbidden chat_id; refusing to send."
            )
            _safe_write_receipt(effective_mode, False, None, now, target_chat_id=enforced)
            return False
        chat_id = enforced
    else:
        # Original fallback order for non-briefing usage. Explicit/private
        # config still must not resolve to a known public/Social HQ target.
        chat_id = (
            clean_env_value(chat_id)
            or clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID"))
            or clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))
        )
    path = Path(audio_path)
    if not token or not chat_id:
        warn("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set. Skipping voice send.")
        _safe_write_receipt(effective_mode, False, None, now, target_chat_id=chat_id)
        return False
    if not path.exists() or not path.is_file():
        warn(f"Audio file not found: {path}")
        _safe_write_receipt(effective_mode, False, None, now, target_chat_id=chat_id)
        return False

    boundary = f"----LifeAgentVoice{uuid.uuid4().hex}"
    fields: list[tuple[str, str]] = [("chat_id", str(chat_id))]
    if disable_notification:
        fields.append(("disable_notification", "true"))
    if caption:
        fields.append(("caption", caption[:1024]))
    body = bytearray()
    for name, value in fields:
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        body.extend(value.encode("utf-8"))
        body.extend(b"\r\n")
    audio_name = path.name.replace('"', "")
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(f'Content-Disposition: form-data; name="voice"; filename="{audio_name}"\r\n'.encode("utf-8"))
    ctype = "audio/mpeg" if path.suffix.lower() in {".mp3", ".mpeg"} else ("audio/ogg" if path.suffix.lower() in {".ogg", ".oga"} else "audio/wav")
    body.extend(f"Content-Type: {ctype}\r\n\r\n".encode())
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    url = f"https://api.telegram.org/bot{token}/sendVoice"
    req = urllib.request.Request(
        url,
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        pace_telegram_send()
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                log("Voice note sent via sendVoice.")
                msg_id = _extract_message_id(resp_body)
                _safe_write_receipt(
                    effective_mode, True, msg_id, now, target_chat_id=chat_id
                )
                return True
            warn(f"Telegram sendVoice non-2xx: {resp.status} {resp_body[:200]}")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        warn(f"Telegram sendVoice HTTP {e.code}: {detail[:200] or e.reason}")
    except Exception as e:
        warn(f"Failed to send voice note: {e}")
    # Write delivery receipt on failure too
    _safe_write_receipt(effective_mode, False, None, now, target_chat_id=chat_id)
    return False


def latest_report() -> str | None:
    if not REPORTS_DIR.exists():
        return None
    files = sorted(REPORTS_DIR.glob("*.md"))
    if not files:
        return None
    return files[-1].read_text(encoding="utf-8", errors="replace").strip()


def _focus_action_id(text: str) -> str:
    """Stable id for a focus check-in (day-based) so callbacks map to today's report."""
    import re as _re
    m = _re.search(r"Focus Check-in \((\d{4}-\d{2}-\d{2})\)", text or "")
    if m:
        return short_id("focus:" + m.group(1))
    # fallback: hash the text
    return short_id("focus:" + (text or "")[:200])


def focus_window_key(now=None) -> str:
    """Deterministic per-(EAT date, check-in window) idempotency key."""
    override = clean_env_value(os.getenv("FOCUS_WINDOW_KEY"))
    if override:
        return f"{eat.eat_date(now)}|{override[:32]}"
    hour = eat.to_eat(now).hour
    if 5 <= hour < 12:
        slot = "morning"
    elif 12 <= hour < 17:
        slot = "afternoon"
    elif 17 <= hour < 21:
        slot = "evening"
    else:
        slot = "night"
    return f"{eat.eat_date(now)}|{slot}"


def reconcile_focus_summary(text: str) -> str:
    """Reconcile system-status counts in a focus check-in against actual CSV rows."""
    try:
        import build_focus_report as bfr
        counts = bfr.reconcile_queue_counts(read_csv(CONTENT_QUEUE), read_csv(JOB_TRACKER))
        line = (
            f"- New jobs: {counts['new_jobs']} | Drafted jobs: {counts['drafted_jobs']} | "
            f"Pending content: {counts['pending_content']}"
        )
        return re.sub(
            r"^-\s*New jobs:\s*\d+\s*\|\s*Drafted jobs:\s*\d+\s*\|\s*Pending content:\s*\d+.*$",
            lambda _m: line,
            text or "",
            count=1,
            flags=re.MULTILINE,
        )
    except Exception as e:
        warn(f"Could not reconcile focus summary counts: {e}")
        return text or ""


def _call_send_message(text: str, *, mode: str, **kwargs):
    """Call send_message with mode when the (possibly mocked) callable accepts it."""
    try:
        params = inspect.signature(send_message).parameters.values()
        accepts_mode = any(
            p.name == "mode" or p.kind == inspect.Parameter.VAR_KEYWORD
            for p in params
        )
    except (TypeError, ValueError):
        accepts_mode = False
    if accepts_mode:
        kwargs["mode"] = mode
    return send_message(text, **kwargs)


def send_focus(message: str | None = None, *, now=None) -> int:
    text = message or latest_report()
    if not text:
        warn("No focus message or report found.")
        return 0
    text = reconcile_focus_summary(text)
    header = "ADHD Focus Check-in\n\n"
    window_key = focus_window_key(now)
    fid = _focus_action_id(text)

    # Idempotency guard: never send two Focus Check-in blocks for the same
    # date+window key, even across duplicate workflow runs/retries/fallbacks.
    state = load_state()
    sent_windows = state.get("focus_sent", {})
    if not isinstance(sent_windows, dict):
        sent_windows = {}
    if sent_windows.get(window_key):
        log(f"Focus check-in for {window_key} already sent; skipping duplicate send.")
        pl.record_skip(window_key, detail="duplicate focus window (already sent)", source="send_telegram")
        return 0
    log(f"focus action id: {fid} window={window_key}")
    ok = _call_send_message(
        header + text, mode="focus", reply_markup=focus_keyboard(fid), now=now
    )
    if ok:
        sent_windows[window_key] = True
        state["focus_sent"] = dict(list(sent_windows.items())[-200:])
        save_state(state)
        pl.record_publish(fid, detail=f"focus check-in sent for window {window_key}", source="send_telegram")
        log(f"Focus check-in for {window_key} recorded as sent.")
    else:
        pl.record_block(fid, detail=f"focus check-in send failed for window {window_key}", source="send_telegram")
    return 0


def send_jobs(
    *,
    min_score: float | None = None,
    disable_notification: bool | None = None,
    now=None,
    respect_quiet_hours: bool = True,
) -> int:
    run_mode = (os.getenv("RUN_MODE") or "").strip().lower()
    if min_score is None:
        min_score = 8.0 if run_mode == "flash" else 7.0
    if disable_notification is None:
        disable_notification = run_mode == "flash"
    rows = read_csv(JOB_TRACKER)
    if not rows:
        warn("No job tracker found.")
        return 0
    state = load_state()
    alerted = set(state.get("alerted_jobs", []))
    job_action_map = state.get("job_action_map", {})  # short_id -> {key,url,title}
    changed = False
    for r in rows:
        url = (r.get("Job URL") or "").strip()
        score_raw = (r.get("Match Score") or "").strip()
        status = (r.get("Status") or "").strip()
        try:
            score = float(score_raw)
        except Exception:
            continue
        if score < min_score or status.lower() not in {"drafted", "ready", "scored"}:
            continue
        title = (r.get("Job Title") or "").strip()
        platform = (r.get("Platform") or "").strip()
        key = fi.dedupe_key(url, title, platform)
        legacy_key = url or f"{platform}|{title}"
        if key in alerted or legacy_key in alerted:
            continue
        jid = short_id(key)
        job_action_map[jid] = {
            "key": key,
            "legacy_key": legacy_key,
            "url": url,
            "title": title[:120],
            "platform": platform[:60],
            "track": (r.get("Skill Track") or "").strip()[:60],
        }
        msg = (
            f"[{(r.get('Skill Track') or 'track').strip()} | {score:g}/10] {(r.get('Job Title') or '').strip()}\n"
            f"Platform: {(r.get('Platform') or '').strip()}\n"
            f"URL: {url or '(no url)'}\n"
            f"Missing: {(r.get('Missing Requirements') or 'None').strip()}\n\n"
            f"Draft cover letter (review before sending):\n{(r.get('Tailored Cover Letter') or '(no draft)').strip()}\n\n"
            f"Manual action only: review/edit and submit yourself. No auto-apply."
        )
        if _call_send_message(
            msg,
            mode="jobs",
            reply_markup=job_keyboard(jid),
            disable_notification=bool(disable_notification),
            respect_quiet_hours=respect_quiet_hours,
            now=now,
        ):
            alerted.add(key)
            alerted.add(legacy_key)
            changed = True
        else:
            # still mark as alerted locally to avoid spam in dry-run? no.
            pass
    if changed:
        state["alerted_jobs"] = sorted(alerted)[-500:]
        # keep map bounded to ids we still know about
        state["job_action_map"] = {k: v for k, v in job_action_map.items() if v.get("key") in set(state["alerted_jobs"])}
        save_state(state)
        log("Job alerts state updated.")
    else:
        # still persist map if it grew (ids may be useful for manual re-send cases) but avoid noisy writes
        if job_action_map != state.get("job_action_map", {}):
            state["job_action_map"] = {k: v for k, v in list(job_action_map.items())[-500:]}
            save_state(state)
        log("No new high-score job alerts to send.")
    return 0


def _digest_hash(items: list[dict[str, str]]) -> str:
    # Stable hash of the digest payload so partial Layer A success doesn't resend in fallback.
    import hashlib
    norm = []
    for it in items[:8]:
        if isinstance(it, dict):
            norm.append({
                "from": fi.clean_text(str(it.get("from") or ""), 120).strip(),
                "subject": fi.clean_text(str(it.get("subject") or ""), 180).strip(),
                "snippet": fi.clean_text(str(it.get("snippet") or ""), 160).strip(),
                "suggested_action": fi.clean_text(str(it.get("suggested_action") or ""), 200).strip(),
            })
    raw = json.dumps(norm, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def send_digest(force: bool = False, *, now=None) -> int:
    if not DAILY_EMAILS_JSON.exists():
        warn("daily_emails.json not found.")
        return 0
    try:
        items = json.loads(DAILY_EMAILS_JSON.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"Could not read daily_emails.json: {e}")
        return 0
    if not isinstance(items, list):
        items = []
    state = load_state()
    try:
        buckets = fi.triage_gmail_items(items)
        visible = buckets["MONEY_CLIENT"] + buckets["INTERVIEW_INVITE"] + buckets["LEARNING_GRANT"]
        noise_count = len(buckets["NOISE_DROP"])
    except Exception:
        visible = [it for it in items if isinstance(it, dict)]
        noise_count = 0
    digest_hash = _digest_hash(visible)
    if not force and state.get("last_digest_hash") == digest_hash:
        log(f"Digest unchanged (hash {digest_hash[:12]}). Skipping duplicate send.")
        return 0
    if not visible:
        text = "Priority digest: no actionable priority emails (noise dropped). Pick your #1 focus and do a 25-minute block."
    else:
        lines = ["ADHD-Friendly Priority Email Digest", "", "Top items (act small):"]
        for i, it in enumerate(visible[:8], 1):
            subj = fi.clean_text(str(it.get("subject") or ""), 180).strip() or "(no subject)"
            frm = fi.clean_text(str(it.get("from") or ""), 120).strip()
            snippet = fi.clean_text(str(it.get("snippet") or ""), 160).strip()
            bucket = (it.get("bucket") or "PRIORITY").strip()
            action = fi.clean_text(
                str(it.get("suggested_action") or "Decide: reply / archive / schedule (2 min)."), 200
            ).strip() or "Decide: reply / archive / schedule (2 min)."
            lines.append(f"{i}. [{bucket}] {subj} - {frm}")
            if snippet:
                lines.append(f"   - {snippet}")
            lines.append(f"   - Next: {action}")
        if noise_count:
            lines.append(f"\n({noise_count} noise item(s) dropped: receipts/2FA/newsletters/promos)")
        lines += ["", "Rule: handle #1 now (<=25 min), then stop. No inbox rabbit hole."]
        text = "\n".join(lines)
    if _call_send_message(text, mode="digest", now=now):
        state["last_digest_hash"] = digest_hash
        state["last_digest_sent_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        save_state(state)
        log("Digest sent and state updated.")
    else:
        warn("Digest not sent; state not updated (will retry).")
    return 0


def _social_target_name() -> str:
    """Public channel handle from config, with env override winning."""
    env_name = clean_env_value(os.getenv("TELEGRAM_CHANNEL_NAME"))
    if env_name:
        return env_name
    cfg_path = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")
    candidates = [cfg_path, cfg_path.with_name("social-channels.example.json")]
    for path in candidates:
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for ch in obj.get("channels") or []:
            if isinstance(ch, dict) and str(ch.get("kind", "")).lower() == "telegram_channel":
                handle = (ch.get("handle") or "").strip()
                if handle:
                    return handle
    return "@as_hakimo"


def _direct_publish_active() -> bool:
    """Return True when TELEGRAM_AI_POST_DIRECT is enabled (direct publish to @as_hakimo)."""
    return clean_env_value(os.getenv("TELEGRAM_AI_POST_DIRECT", "true")).lower() in {"1", "true", "yes", "on"}


def _as_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _direct_post_max_per_run() -> int:
    """Per-run direct @as_hakimo send cap (default 1)."""
    raw = clean_env_value(os.getenv("TELEGRAM_AI_POST_MAX_PER_RUN", "1")) or "1"
    try:
        return max(0, int(raw))
    except Exception:
        return 1


def _direct_post_min_interval_minutes() -> int:
    """Minimum spacing between direct @as_hakimo posts (default 120 min)."""
    raw = clean_env_value(os.getenv("TELEGRAM_AI_POST_MIN_INTERVAL_MINUTES", "120")) or "120"
    try:
        return max(0, int(raw))
    except Exception:
        return 120


def _direct_post_slot_gate_enabled() -> bool:
    return clean_env_value(os.getenv("TELEGRAM_AI_POST_SLOT_GATE", "false")).lower() in {
        "1", "true", "yes", "on",
    }


def _last_public_post_at() -> datetime | None:
    """Latest @as_hakimo publish time from the ledger or persisted state."""
    latest = pl.last_publish_at(channel=PUBLIC_CHANNEL_CHAT_ID)
    try:
        state = load_state()
        raw = state.get("last_public_post_at")
        if raw:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            if latest is None or dt > latest:
                latest = dt
    except Exception:
        pass
    return latest


def _direct_post_pacing_block_reason(now: datetime | None, force: bool) -> str:
    """Return a non-empty reason when pacing throttles a direct @as_hakimo post."""
    if force:
        return ""
    now_utc = _as_utc(now)
    last = _last_public_post_at()
    if last is None:
        return ""
    last_utc = last.astimezone(timezone.utc)
    min_interval = _direct_post_min_interval_minutes()
    elapsed_min = (now_utc - last_utc).total_seconds() / 60.0
    if min_interval > 0 and elapsed_min < min_interval:
        return (
            f"min spacing {min_interval}m: last public post "
            f"{elapsed_min:.0f}m ago"
        )
    if (
        _direct_post_slot_gate_enabled()
        and eat.direct_post_slot_key(now_utc) == eat.direct_post_slot_key(last_utc)
    ):
        return f"already posted in EAT slot {eat.direct_post_slot(now_utc)}"
    return ""


def _row_fingerprints(row: dict[str, str]) -> dict[str, str]:
    """Canonical URL/title/topic/content fingerprints for persistent dedupe."""
    topic = _row_field(row, "Topic or Certificate")
    tg_text = _row_field(row, "Telegram Text") or ""
    url = _row_field(row, "Reference URL", "URL", "Link")
    return pl.fingerprints(url=url, title=topic, text=tg_text)


def _row_content_hash(row: dict[str, str]) -> str:
    """Deterministic hash of row content for repeat-send dedupe."""
    return _row_fingerprints(row)["content_hash"]


def _row_url_hash(row: dict[str, str]) -> str:
    """Hash of canonical row URL for dedupe."""
    canon = pl.normalize_url(_row_field(row, "Reference URL", "URL", "Link"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest() if canon else ""


_hash_map: dict[str, str] = {}  # content_hash -> iso_ts


def _prune_hashes() -> None:
    """Remove entries older than CONTENT_HASH_TTL_DAYS from _hash_map."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=CONTENT_HASH_TTL_DAYS)
    for h in list(_hash_map.keys()):
        try:
            ts = datetime.fromisoformat(_hash_map[h])
            if ts < cutoff:
                del _hash_map[h]
        except Exception:
            del _hash_map[h]


def _recently_sent_hashes() -> set[str]:
    """Return set of content hashes still within TTL (memory + ledger)."""
    _prune_hashes()
    try:
        recent = pl.recent_publish_index(days=CONTENT_HASH_TTL_DAYS)
        return set(_hash_map.keys()) | recent["content_hashes"]
    except Exception:
        return set(_hash_map.keys())


def _remember_hashes(content_hash: str, *, now: datetime | None = None) -> None:
    """Record that we recently sent this content hash."""
    if now is None:
        now = datetime.now(timezone.utc)
    _hash_map[content_hash] = now.isoformat()


def _social_hook_notes(row: dict[str, str]) -> tuple[str, str]:
    """Hook + visual note so the HQ card is actionable without rewriting the draft."""
    topic = (row.get("Topic or Certificate") or "").strip()[:120]
    track = (row.get("Skill Track") or "general").strip()
    hook = f"Hook: lead with the outcome of '{topic}' plus one concrete detail from the {track} work."
    visual = "Visual: real proof (screenshot/terminal capture of the change), cropped tight. No stock art."
    return hook, visual


def _row_field(row: dict[str, str], *names: str) -> str:
    """Read the first populated field among names (supports schema variants)."""
    for name in names:
        value = (row.get(name) or "").strip()
        if value:
            return value
    return ""


def _source_domain(url: str) -> str:
    """Extract the root domain from a URL for back-to-back dedup."""
    try:
        parsed = urllib.parse.urlparse(url)
        netloc = (parsed.netloc or "").lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc
    except Exception:
        return ""


def _last_selected_domain() -> str | None:
    global _LAST_SELECTED_DOMAIN
    return _LAST_SELECTED_DOMAIN


def _set_last_selected_domain(domain: str | None) -> None:
    global _LAST_SELECTED_DOMAIN
    _LAST_SELECTED_DOMAIN = domain


def _row_has_draft_text(row: dict[str, str]) -> bool:
    return bool(
        _row_field(row, "Telegram Text")
        or _row_field(row, "IG_TikTok Caption", "TikTok Caption", "Instagram Caption", "Facebook Caption")
        or _row_field(row, "YouTube Shorts Hook", "YouTube Shorts Outline")
        or _row_field(row, "YouTube Long-Form Hook", "YouTube Long Form Hook", "YouTube Long-Form Outline", "YouTube Long Form Outline")
        or _row_field(row, "LinkedIn Draft")
    )


def _content_preview_key(row: dict[str, str]) -> str:
    body = (
        _row_field(row, "Telegram Text")
        or _row_field(row, "IG_TikTok Caption", "TikTok Caption", "Instagram Caption")
        or _row_field(row, "YouTube Shorts Hook")
    )
    return (
        (row.get("Date") or "")
        + "|"
        + (row.get("Topic or Certificate") or "")
        + "|"
        + body[:60]
    ).strip()


def _select_content_rows(
    rows: list[dict[str, str]],
    posted: set[str],
    *,
    include_drafted: bool = False,
    force_latest: int | None = None,
) -> list[tuple[int, dict[str, str]]]:
    """Pick preview rows without resending anything already in posted_content.

    Normal mode keeps the historical Ready/Approved/Drafted selection. If none of
    those are waiting for preview (e.g. Buffer already drafted every row in
    draft-only mode, or the only rows are DraftedInBuffer), fall back to the newest
    unposted DraftedInBuffer row so HQ still gets one review card.
    include_drafted adds all unposted DraftedInBuffer rows so HQ can still review
    newer drafts. force_latest N narrows that to the newest N DraftedInBuffer rows
    by Date (ties keep CSV order, newest row last).
    """
    normal_statuses = {"ready", "approved", "drafted"}
    selected: list[tuple[int, dict[str, str]]] = []
    drafted_buffer: list[tuple[int, dict[str, str]]] = []
    if force_latest is not None:
        drafted = [
            (idx, row)
            for idx, row in enumerate(rows)
            if (row.get("Status") or "").strip().lower() == "draftedinbuffer"
            and _row_has_draft_text(row)
            and _content_preview_key(row) not in posted
        ]
        drafted.sort(key=lambda pair: ((pair[1].get("Date") or "").strip(), pair[0]), reverse=True)
        limit = max(0, int(force_latest))
        selected = sorted(drafted[:limit], key=lambda pair: pair[0])
        return selected
    for idx, row in enumerate(rows):
        if not _row_has_draft_text(row):
            continue
        key = _content_preview_key(row)
        if key in posted:
            continue
        status = (row.get("Status") or "").strip().lower()
        if status in normal_statuses:
            selected.append((idx, row))
        elif status == "draftedinbuffer":
            drafted_buffer.append((idx, row))
            if include_drafted:
                selected.append((idx, row))
    if not selected and drafted_buffer:
        drafted_buffer.sort(key=lambda pair: ((pair[1].get("Date") or "").strip(), pair[0]), reverse=True)
        selected = [drafted_buffer[0]]
    return selected


def send_content(
    *,
    include_drafted: bool = False,
    force_latest: int | None = None,
    disable_notification: bool = False,
    now=None,
    respect_quiet_hours: bool = True,
    force: bool = False,
) -> int:
    """Send HQ preview cards only (never auto-publish to the public channel).

    Preview goes ONLY to TELEGRAM_HQ_CHAT_ID. There is intentionally no fallback to
    TELEGRAM_CHAT_ID / TELEGRAM_DM_CHAT_ID so AI SPACE and My Life & Agent HQ never
    receive social previews. Publishing to the public channel (@as_hakimo) is a
    manual human action after Approve; this function may post to
    TELEGRAM_CHANNEL_ID when TELEGRAM_AI_POST_DIRECT is enabled.

    include_drafted / force_latest let operators preview DraftedInBuffer rows that
    are not already in posted_content (for example after Buffer has drafted them).
    HQ routing guards apply to all of these modes. Delivery is 24/7 (no night mute).
    Cards cover Telegram (for @as_hakimo approval publishing), TikTok, Instagram,
    YouTube Shorts, and YouTube Long-Form. LinkedIn Draft remains in the queue for
    Buffer but is intentionally omitted from the HQ preview card.
    """
    rows = read_csv(CONTENT_QUEUE)
    if not rows:
        warn("No content queue found.")
        return 0
    state = load_state()
    posted = set(state.get("posted_content", []))
    social_action_map = state.get("social_action_map", {})  # short_id -> {key,topic,track}
    hq_chat = clean_env_value(os.getenv("TELEGRAM_HQ_CHAT_ID"))
    if not hq_chat:
        warn("TELEGRAM_HQ_CHAT_ID not set; refusing to send HQ social previews to any fallback chat.")
        return 0
    if hq_chat != SOCIAL_HQ_CHAT_ID:
        warn(
            "HQ preview chat env does not match pinned Social HQ target "
            f"({mask_chat_id(SOCIAL_HQ_CHAT_ID)}); ignoring override "
            f"({mask_chat_id(hq_chat)}) and refusing to send previews."
        )
        return 0
    public_channel = clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID"))
    other_chats = {
        clean_env_value(os.getenv(k))
        for k in ("TELEGRAM_CHAT_ID", "TELEGRAM_DM_CHAT_ID", "TELEGRAM_WATCHDOG_CHAT_ID")
    }
    other_chats.discard("")
    if (public_channel and hq_chat == public_channel) or hq_chat in other_chats:
        # Never send HQ previews/approval buttons to the public channel, AI SPACE,
        # or My Life & Agent HQ even if env values are misconfigured.
        warn(
            "HQ preview chat resolves to a non-HQ target (channel/AI SPACE/HQ DM); "
            f"refusing to send previews (target_chat_id={mask_chat_id(hq_chat)})."
        )
        return 0
    selected = _select_content_rows(
        rows, posted, include_drafted=include_drafted, force_latest=force_latest
    )
    # Enforce no back-to-back same-domain selection
    last_domain = _last_selected_domain()
    filtered: list[tuple[int, dict[str, str]]] = []
    for _idx, r in selected:
        ref_url = (r.get("Reference URL") or "").strip()
        domain = _source_domain(ref_url) if ref_url else ""
        if domain and domain == last_domain:
            log(f"Skipping same-domain content back-to-back: {domain}")
            continue
        filtered.append((_idx, r))
    # Update the last selected domain from the first filtered row
    if filtered:
        first_ref = (filtered[0][1].get("Reference URL") or "").strip()
        _set_last_selected_domain(_source_domain(first_ref))
    selected = filtered
    log(
        f"HQ content preview target_chat_id={mask_chat_id(hq_chat)} "
        f"(source=TELEGRAM_HQ_CHAT_ID) candidates={len(selected)}"
    )
    for _idx, r in selected:
        status = (r.get("Status") or "").strip().lower()
        # Defect 1: never send rows with Status in {example, published, sent, posted}
        if status in {"example", "published", "sent", "posted"}:
            continue
        # Run safety checks on topic and draft text fields
        topic = strip_boilerplate((r.get("Topic or Certificate") or "").strip())
        try:
            reject_placeholder_topic(topic)
        except ValueError:
            continue
        try:
            reject_social_blocklist(topic)
        except ValueError:
            continue
        # Also check draft text fields for blocked content
        tg_text = strip_boilerplate((_row_field(r, "Telegram Text") or "").strip())
        if tg_text:
            try:
                reject_placeholder_topic(tg_text)
            except ValueError:
                continue
            try:
                reject_social_blocklist(tg_text)
            except ValueError:
                continue
        if not _row_has_draft_text(r) or status not in {"ready", "approved", "drafted", "draftedinbuffer"}:
            continue
        key = _content_preview_key(r)
        if key in posted:
            pl.record_skip(key, detail="already previewed", source="send_telegram")
            continue
        sid = short_id(key)
        social_action_map[sid] = {
            "key": key,
            "date": (r.get("Date") or "").strip(),
            "topic": (r.get("Topic or Certificate") or "").strip()[:160],
            "track": (r.get("Skill Track") or "").strip()[:60],
            "status": (r.get("Status") or "").strip(),
        }
        hook, visual = _social_hook_notes(r)
        def _clean_preview(field: str, *names: str, profile: str = "buffer_draft") -> str:
            value = strip_boilerplate(_row_field(r, field, *names))
            return format_for_channel(strip_meta_preamble(value), profile)
        text = _clean_preview("Telegram Text", profile="telegram_public")
        combined_caption = _clean_preview("IG_TikTok Caption")
        tiktok = _clean_preview("TikTok Caption") or combined_caption
        instagram = _clean_preview("Instagram Caption") or combined_caption
        facebook = _clean_preview("Facebook Caption") or instagram or combined_caption
        shorts_hook = _clean_preview("YouTube Shorts Hook")
        shorts_outline = _clean_preview("YouTube Shorts Outline")
        long_hook = _clean_preview(
            "YouTube Long-Form Hook", "YouTube Long Form Hook", "YouTube Longform Hook"
        )
        long_outline = _clean_preview(
            "YouTube Long-Form Outline",
            "YouTube Long Form Outline",
            "YouTube Longform Outline",
        )
            # Header reflects direct-publish mode when enabled
        _direct = (
            clean_env_value(os.getenv("TELEGRAM_AI_POST_DIRECT", "true")).lower()
            in {"1", "true", "yes", "on"}
        )
        _header = "HQ MANUAL PACKS (Buffer + @as_hakimo auto-published)" if _direct else "HQ SOCIAL PREVIEW (draft only - not published)"
        preview = (
            f"{_header}\n"
            f"Target: {_social_target_name()}\n"
            f"Track: {(r.get('Skill Track') or 'general').strip()}\n"
            f"Topic: {topic[:160]}\n\n"
            f"Telegram draft:\n{text or '(no Telegram draft)'}\n\n"
            f"TikTok draft:\n{tiktok or '(no TikTok draft)'}\n\n"
            f"Instagram draft:\n{instagram or '(no Instagram draft)'}\n\n"
            f"Facebook draft:\n{facebook or '(no Facebook draft)'}\n\n"
            f"YouTube Shorts hook:\n{shorts_hook or '(no YouTube Shorts hook)'}\n\n"
            f"YouTube Shorts outline:\n{shorts_outline or '(no YouTube Shorts outline)'}\n\n"
            f"YouTube Long-Form hook:\n{long_hook or '(no YouTube Long-Form hook)'}\n\n"
            f"YouTube Long-Form outline:\n{long_outline or '(no YouTube Long-Form outline)'}\n\n"
            f"{hook}\n{visual}\n\n"
        )
        # Compute footer based on direct publish mode
        if _direct:
            footer = ""
        else:
            footer = "Approve = mark ready for manual publish. Skip = drop this draft. Rewrite = request changes."
        f"{footer}\n"
        if _direct:
            send_kwargs = {"chat_id": hq_chat}
        else:
            send_kwargs = {"chat_id": hq_chat, "reply_markup": social_keyboard(sid)}
        if disable_notification:
            send_kwargs["disable_notification"] = True
        if now is not None:
            send_kwargs["now"] = now
        if _call_send_message(preview, mode="content", **send_kwargs):
            posted.add(key)
            pl.record_publish(key, detail=f"HQ preview sent for id={sid}", source="send_telegram")
            log(f"HQ preview recorded id={sid} target_chat_id={mask_chat_id(hq_chat)}")
            # Do not change Status here: Buffer still needs this row to remain queue-eligible.
            # Duplicate previews are prevented by posted_content state, not by Status.
        else:
            log(f"HQ preview not sent id={sid} target_chat_id={mask_chat_id(hq_chat)}")
            pl.record_block(key, detail=f"HQ preview send failed for id={sid}", source="send_telegram")
    if posted:
        state["posted_content"] = sorted(posted)[-500:]
        state["social_action_map"] = {k: v for k, v in social_action_map.items() if v.get("key") in set(state["posted_content"])}
        save_state(state)
        log(f"Telegram posts recorded in state: {len(posted)}")
    else:
        if social_action_map != state.get("social_action_map", {}):
            state["social_action_map"] = {k: v for k, v in list(social_action_map.items())[-500:]}
            save_state(state)
        log("No new content posts to send.")

    # --- Direct auto-publish of telegram_ai_post to @as_hakimo when enabled ---
    if clean_env_value(os.getenv("TELEGRAM_AI_POST_DIRECT", "true")).lower() in {"1", "true", "yes", "on"}:
        _direct_ai_post_to_channel(posted, now, respect_quiet_hours, force=force)

    return 0


def _direct_ai_post_to_channel(
    posted: set[str],
    now: datetime | None,
    respect_quiet_hours: bool,
    *,
    force: bool = False,
) -> None:
    """When TELEGRAM_AI_POST_DIRECT is enabled, publish the critic-approved telegram_ai_post
    to TELEGRAM_CHANNEL_ID (@as_hakimo), deduped by canonical URL, normalized title/topic
    hash, and content hash persisted in the publish ledger for 30 days. AI SPACE
    (TELEGRAM_CHAT_ID) is completely untouched."""
    from_content_queue = read_csv(CONTENT_QUEUE)
    channel_id = clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID"))
    if not channel_id:
        warn("TELEGRAM_CHANNEL_ID not set; skipping direct AI post publish.")
        return
    if not from_content_queue:
        return
    max_per_run = _direct_post_max_per_run()
    seen: set[str] = set()
    changed_rows = False
    published_any = False
    posted_changed = False
    sent_this_run = 0
    last_public_iso = ""
    skip_statuses = {
        "published", "posted", "sent", "skipped", "rewriterequested", "example",
    }
    allowed_statuses = {"ready", "approved", "drafted", "draftedinbuffer", ""}
    for idx, r in enumerate(from_content_queue):
        key = _content_preview_key(r)
        if key in posted or key in seen:
            continue
        status = (r.get("Status") or "").strip().lower()
        if status in skip_statuses or status not in allowed_statuses:
            continue
        tg_text = _row_field(r, "Telegram Text")
        if not tg_text:
            continue
        seen.add(key)
        fp = _row_fingerprints(r)
        # Check persistent ledger BEFORE sending (canonical URL OR normalized topic hash OR content hash).
        if pl.is_recently_published(
            url=fp["url"],
            title=fp["normalized_title"],
            topic_hash=fp["topic_hash"],
            content_hash=fp["content_hash"],
            channel=PUBLIC_CHANNEL_CHAT_ID,
            now=now,
        ):
            log(
                "Direct AI post skipped (published within 30d TTL): "
                f"topic={fp['normalized_title'][:60]!r} url={fp['url'][:80]}"
            )
            pl.record_skip(
                key,
                detail="already published within 30-day TTL (url/topic/content hash)",
                source="send_telegram",
                channel=PUBLIC_CHANNEL_CHAT_ID,
                platform="telegram_ai_post",
                **fp,
            )
            if status not in {"published", "posted"}:
                r["Status"] = "Posted"
                changed_rows = True
            if key not in posted:
                posted.add(key)
                posted_changed = True
            continue
        # Per-run send cap (default 1 direct @as_hakimo post per run).
        if not force and sent_this_run >= max_per_run:
            log(
                f"Direct AI post skipped (per-run cap reached: {sent_this_run}/{max_per_run}); "
                f"leaving row pending for next slot: key={key[:60]}"
            )
            pl.record_skip(
                key,
                detail=f"per-run cap reached ({max_per_run}/run)",
                source="send_telegram",
                channel=PUBLIC_CHANNEL_CHAT_ID,
                platform="telegram_ai_post",
                **fp,
            )
            break
        # Minimum spacing / optional EAT slot guard across runs.
        pacing_reason = _direct_post_pacing_block_reason(now, force)
        if pacing_reason:
            log(
                f"Direct AI post skipped (pacing guard: {pacing_reason}); "
                f"leaving row pending for next slot: key={key[:60]}"
            )
            pl.record_skip(
                key,
                detail=f"pacing guard: {pacing_reason}",
                source="send_telegram",
                channel=PUBLIC_CHANNEL_CHAT_ID,
                platform="telegram_ai_post",
                **fp,
            )
            break
        formatted = format_for_channel(
            strip_boilerplate(strip_meta_preamble(tg_text)), "telegram_public"
        )
        if not formatted:
            continue
        published_at = _as_utc(now)
        published_iso = published_at.isoformat()
        ok = send_message(
            formatted,
            chat_id=channel_id,
            mode="content",
            now=now if now is not None else published_at,
        )
        if not ok:
            warn(
                "Direct AI post send failed; leaving row status unchanged for retry: "
                f"key={key[:60]}"
            )
            pl.record_block(
                key,
                detail="direct @as_hakimo send failed",
                source="send_telegram",
                channel=PUBLIC_CHANNEL_CHAT_ID,
                platform="telegram_ai_post",
                **fp,
            )
            continue
        published_any = True
        sent_this_run += 1
        last_public_iso = published_iso
        posted.add(key)
        posted_changed = True
        r["Status"] = "Published"
        bs = (r.get("Buffer Status") or "").strip()
        if not bs or bs.lower() in {"notqueued", "approvedbytelegram"}:
            r["Buffer Status"] = "TelegramDirectPublished"
        changed_rows = True
        pl.record_publish(
            key,
            detail="direct @as_hakimo publish",
            source="send_telegram",
            channel=PUBLIC_CHANNEL_CHAT_ID,
            platform="telegram_ai_post",
            target_chat_id=channel_id,
            ts=published_iso,
            slot_key=eat.direct_post_slot_key(published_at),
            **fp,
        )
        log(f"Direct AI post published to TELEGRAM_CHANNEL_ID (@as_hakimo): key={key[:60]}")
        if not force and sent_this_run >= max_per_run:
            break

    if changed_rows:
        write_csv(CONTENT_QUEUE, from_content_queue)
    if posted_changed or published_any:
        state = load_state()
        state["posted_content"] = sorted(
            set(state.get("posted_content", [])) | set(posted)
        )[-500:]
        if last_public_iso:
            state["last_public_post_at"] = last_public_iso
        save_state(state)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--mode",
        choices=["focus", "jobs", "digest", "content", "test", "voice", "morning", "flash"],
        required=True,
    )
    ap.add_argument("--message", help="Optional message for focus/test mode")
    ap.add_argument("--force", action="store_true", help="Force send even if dedupe/hash says already sent")
    ap.add_argument(
        "--include-drafted",
        action="store_true",
        help="For --mode content: also preview DraftedInBuffer rows not yet in posted_content",
    )
    ap.add_argument(
        "--force-latest",
        type=int,
        default=None,
        metavar="N",
        help="For --mode content: preview only the newest N DraftedInBuffer rows not yet in posted_content",
    )
    ap.add_argument("--audio-path", default="", help="Audio file for --mode voice")
    ap.add_argument("--caption", default="", help="Optional caption for --mode voice")
    args = ap.parse_args()

    if args.mode == "focus":
        return send_focus(args.message)
    if args.mode == "jobs":
        return send_jobs()
    if args.mode == "digest":
        return send_digest(force=args.force)
    if args.mode == "content":
        content_kwargs = {
            "include_drafted": args.include_drafted,
            "force_latest": args.force_latest,
        }
        if args.force:
            content_kwargs["force"] = True
        return send_content(**content_kwargs)
    if args.mode == "test":
        send_message(args.message or "✅ Life Agent Telegram test: working.", mode=args.mode)
        return 0
    if args.mode == "voice":
        if not args.audio_path:
            warn("--audio-path required for --mode voice")
            return 0
        run_mode = (os.getenv("RUN_MODE") or "").strip().lower()
        if run_mode and run_mode != "morning":
            warn(f"Audio briefing skipped: RUN_MODE={run_mode} (audio is morning-window only).")
            return 0
        is_retry = (os.getenv("MORNING_AUDIO_RETRY") or "").strip().lower() in {"1", "true", "yes"}
        if not eat.should_send_audio(run_mode or "morning", enabled=True, is_retry=is_retry):
            warn("Audio briefing skipped: outside 05:00-06:00 EAT morning window or retry.")
            return 0
        send_voice(args.audio_path, caption=args.caption or None, mode=args.mode)
        return 0
    if args.mode == "morning":
        from morning_command import run_morning
        return run_morning()
    if args.mode == "flash":
        from morning_command import run_flash
        return run_flash()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
