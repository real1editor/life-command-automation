#!/usr/bin/env python3
"""Handle Telegram inline-button callbacks dispatched from Cloudflare Worker.

Input (env):
  CALLBACK_PAYLOAD_JSON - JSON payload from repository_dispatch client_payload
  CALLBACK_PAYLOAD_PATH - optional path to JSON file (fallback)

Payload shape (expected):
  {domain, action, id, callback_data, telegram:{...}, received_at}

This script updates local state/CSV/Markdown files safely and idempotently.
It never prints secrets. It exits 0 for unknown/duplicate IDs (logged).
Approved posts publish immediately 24/7 (no 20:00-05:00 EAT night mute).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from content_safety import format_for_channel
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import publish_ledger as pl
except ImportError:  # imported as part of the scripts package
    from scripts import publish_ledger as pl

try:
    import eat_schedule as eat
except ImportError:  # imported as part of the scripts package
    from scripts import eat_schedule as eat

ROOT = Path(__file__).resolve().parents[1]
STATE_FILE = ROOT / "data/.telegram_state.json"
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
ACTIVITY_LOG = ROOT / "data/activity-log.csv"
REPORTS_DIR = ROOT / "reports"
SOCIAL_HQ_CHAT_ID = "-1005664780089"
AI_POST_CHANNEL_ID = "-1006031780707"
AI_POST_CHANNEL_HANDLE = "@as_hakimo"

JOB_HEADERS = [
    "Date", "Skill Track", "Platform", "Job Title", "Job URL", "Description",
    "Match Score", "Missing Requirements", "Tailored Cover Letter", "Status",
]

def dedupe_key(url: str, title: str = "", source: str = "") -> str:
    u = (url or "").strip()
    if u:
        return f"url:{u.rstrip('/')}"
    t = " ".join((title or "").lower().split())
    s = " ".join((source or "").lower().split())
    return f"title:{t}|source:{s}"
CONTENT_HEADERS = [
    "Date", "Skill Track", "Topic or Certificate", "Reference URL",
    "LinkedIn Draft", "IG_TikTok Caption", "TikTok Caption", "Instagram Caption",
    "Facebook Caption",
    "Telegram Text",
    "YouTube Shorts Hook", "YouTube Shorts Outline",
    "YouTube Long-Form Hook", "YouTube Long-Form Outline",
    "Buffer Status", "Status",
]
ACT_HEADERS = [
    "Date", "Area_or_Track", "Planned_Task", "Actual_Outcome",
    "Status (Done/Partial/Dropped/Missed)", "Energy_or_Focus_Note", "Next_Step",
]


def log(msg: str) -> None:
    print(f"[telegram-callback] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[telegram-callback][WARN] {msg}", file=sys.stderr, flush=True)


def clean_env_value(value: object) -> str:
    """Trim env/config values and strip accidental surrounding quotes."""
    s = str(value or "").strip()
    while True:
        cleaned = s.strip().strip("\"'").strip()
        if cleaned == s:
            return cleaned
        s = cleaned


def mask_chat_id(chat_id: object) -> str:
    s = clean_env_value(chat_id)
    if not s:
        return "(unset)"
    if len(s) <= 4:
        return "*" * len(s)
    if len(s) <= 8:
        return f"{s[:1]}...{s[-2:]}"
    return f"{s[:4]}...{s[-4:]}"


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict[str, str]], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in headers})


def short_id(value: str, length: int = 16) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()[:max(6, min(length, 32))]


def now_local_date() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def parse_payload() -> dict:
    raw = os.getenv("CALLBACK_PAYLOAD_JSON")
    path = os.getenv("CALLBACK_PAYLOAD_PATH")
    if not raw and path:
        raw = Path(path).read_text(encoding="utf-8")
    if not raw:
        raise SystemExit("No CALLBACK_PAYLOAD_JSON/CALLBACK_PAYLOAD_PATH provided")
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise SystemExit("Callback payload must be a JSON object")
    return obj


def normalize_payload(payload: dict) -> dict:
    # support either client_payload directly or wrapper
    if "client_payload" in payload and isinstance(payload["client_payload"], dict):
        payload = payload["client_payload"]
    domain = str(payload.get("domain") or "").strip().lower()
    action = str(payload.get("action") or "").strip().lower()
    item_id = str(payload.get("id") or "").strip().lower()
    cb = str(payload.get("callback_data") or "").strip()
    if not (domain and action and item_id) and cb:
        parts = cb.split(":")
        if len(parts) == 3:
            domain, action, item_id = [p.strip().lower() for p in parts]
    return {
        "domain": domain,
        "action": action,
        "id": item_id,
        "callback_data": cb or f"{domain}:{action}:{item_id}",
        "telegram": payload.get("telegram") if isinstance(payload.get("telegram"), dict) else {},
        "received_at": payload.get("received_at") or "",
    }


def already_processed(state: dict, key: str) -> bool:
    seen = state.get("processed_callbacks", [])
    return key in seen if isinstance(seen, list) else False


def mark_processed(state: dict, key: str) -> None:
    seen = state.get("processed_callbacks", [])
    if not isinstance(seen, list):
        seen = []
    if key not in seen:
        seen.append(key)
    state["processed_callbacks"] = seen[-1000:]


def find_focus_date(item_id: str) -> str | None:
    # try map in state first (future-proof)
    state = load_json(STATE_FILE)
    fmap = state.get("focus_action_map", {})
    if isinstance(fmap, dict) and item_id in fmap:
        v = fmap[item_id]
        if isinstance(v, dict) and v.get("date"):
            return str(v["date"])
        if isinstance(v, str):
            return v
    # reconstruct from recent report files
    if REPORTS_DIR.exists():
        files = sorted(REPORTS_DIR.glob("focus-*.md"), reverse=True)[:30]
        for p in files:
            m = re.search(r"focus-(\d{4}-\d{2}-\d{2})\.md$", p.name)
            if not m:
                continue
            date = m.group(1)
            if short_id("focus:" + date) == item_id:
                return date
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                text = ""
            if short_id("focus:" + (text[:200])) == item_id:
                return date
    # fallback: today
    today = now_local_date()
    if short_id("focus:" + today) == item_id:
        return today
    return None


def handle_focus(action: str, item_id: str) -> bool:
    date = find_focus_date(item_id)
    if not date:
        warn(f"Unknown focus id {item_id}; no matching report found.")
        return False
    rows = read_csv(ACTIVITY_LOG)
    # ensure headers if file exists but empty/malformed
    if not rows and ACTIVITY_LOG.exists():
        # keep file as-is except maybe header; we'll append properly below
        pass

    marker = f"[telegram-callback focus:{action}:{item_id}]"
    # idempotent: if an identical marker already logged for same date/action, skip
    for r in rows:
        if (r.get("Date") or "") == date and marker in (r.get("Energy_or_Focus_Note") or ""):
            log(f"Focus action already recorded for {date} ({action}).")
            return False

    if action == "done":
        row = {
            "Date": date,
            "Area_or_Track": "focus",
            "Planned_Task": "Focus check-in #1 priority",
            "Actual_Outcome": "Marked done via Telegram button",
            "Status (Done/Partial/Dropped/Missed)": "Done",
            "Energy_or_Focus_Note": marker,
            "Next_Step": "Pick next tiny step from focus report.",
        }
    elif action == "snooze":
        snooze_until = (datetime.now(timezone.utc).astimezone() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M %Z")
        row = {
            "Date": date,
            "Area_or_Track": "focus",
            "Planned_Task": "Focus check-in #1 priority",
            "Actual_Outcome": f"Snoozed via Telegram button until {snooze_until}",
            "Status (Done/Partial/Dropped/Missed)": "Partial",
            "Energy_or_Focus_Note": marker,
            "Next_Step": f"Resume after snooze ({snooze_until}).",
        }
    else:
        warn(f"Unknown focus action: {action}")
        return False

    rows.append(row)
    # preserve existing headers if present; else use canonical
    headers = ACT_HEADERS
    if ACTIVITY_LOG.exists():
        try:
            with ACTIVITY_LOG.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                if reader.fieldnames:
                    headers = list(reader.fieldnames)
        except Exception:
            pass
    write_csv(ACTIVITY_LOG, rows, headers)
    log(f"Recorded focus action '{action}' for {date} in activity-log.csv")
    return True


def _job_key(row: dict[str, str]) -> str:
    url = (row.get("Job URL") or "").strip()
    title = (row.get("Job Title") or "").strip()
    source = (row.get("Platform") or "").strip()
    # canonical key (matches fetch_inputs)
    return dedupe_key(url, title, source)


def _job_legacy_key(row: dict[str, str]) -> str:
    url = (row.get("Job URL") or "").strip()
    return url or f"{(row.get('Platform') or '').strip()}|{(row.get('Job Title') or '').strip()}"


def handle_job(action: str, item_id: str) -> bool:
    state = load_json(STATE_FILE)
    job_map = state.get("job_action_map", {}) if isinstance(state.get("job_action_map"), dict) else {}
    meta = job_map.get(item_id, {}) if isinstance(job_map.get(item_id), dict) else {}
    rows = read_csv(JOB_TRACKER)
    if not rows:
        warn("job-tracker.csv not found or empty.")
        return False

    target_idx = None
    for i, r in enumerate(rows):
        key = _job_key(r)
        legacy = _job_legacy_key(r)
        if meta.get("key") and key == meta.get("key"):
            target_idx = i
            break
        if meta.get("legacy_key") and legacy == meta.get("legacy_key"):
            target_idx = i
            break
        if short_id(key) == item_id or short_id(legacy) == item_id:
            target_idx = i
            break
    if target_idx is None:
        warn(f"Unknown job id {item_id}; no matching tracker row.")
        return False

    row = rows[target_idx]
    current = (row.get("Status") or "").strip()
    current_lower = current.lower()
    note = (row.get("Missing Requirements") or "").strip()

    if action in {"skip", "ignore"}:
        if current_lower in {"skipped", "ignored"}:
            log(f"Job already skipped/ignored (id={item_id}).")
            return False
        row["Status"] = "Skipped"
        marker = "[telegram] proposal skipped"
        if marker not in note:
            row["Missing Requirements"] = (note + ("; " if note else "") + marker)[:500]
    elif action in {"approve", "apply"}:
        # Manual-only system: approval marks draft as approved for manual sending. NEVER auto-apply/submit.
        if current_lower in {"approved", "apply_requested", "draft_requested", "proposal_approved"}:
            log(f"Job already approved/requested (id={item_id}).")
            return False
        if not (row.get("Tailored Cover Letter") or "").strip():
            warn(f"Cannot approve job {item_id}: no drafted proposal present.")
            return False
        row["Status"] = "Approved"
        marker = "[telegram] proposal approved for manual send"
        if marker not in note:
            row["Missing Requirements"] = (note + ("; " if note else "") + marker)[:500]
    else:
        warn(f"Unknown job action: {action}")
        return False

    rows[target_idx] = row
    headers = JOB_HEADERS
    try:
        with JOB_TRACKER.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                # preserve existing columns, append any missing canonical ones
                headers = list(reader.fieldnames)
                for h in JOB_HEADERS:
                    if h not in headers:
                        headers.append(h)
    except Exception:
        pass
    write_csv(JOB_TRACKER, rows, headers)
    log(f"Updated job row status -> {row.get('Status')} (id={item_id})")
    return True


def _content_key(row: dict[str, str]) -> str:
    return ((row.get("Date") or "") + "|" + (row.get("Topic or Certificate") or "") + "|" + ((row.get("Telegram Text") or "")[:60])).strip()


def direct_publish_enabled() -> bool:
    return clean_env_value(os.getenv("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE")).lower() in {"1", "true", "yes", "on"}


def telegram_ai_post_direct_enabled() -> bool:
    """Check if telegram_ai_post should auto-publish directly to @as_hakimo.

    Returns False when TELEGRAM_AI_POST_DIRECT=false is explicitly set,
    allowing operators to gate direct auto-publish independently of the
    general TELEGRAM_DIRECT_PUBLISH_ON_APPROVE flag.
    """
    val = clean_env_value(os.getenv("TELEGRAM_AI_POST_DIRECT"))
    if val.lower() in {"0", "false", "no", "off"}:
        return False
    # If not set, default to enabled (matching previous behavior)
    return True


def approval_from_hq(source_chat_id: str | None) -> bool:
    # Match send_telegram HQ preview target ONLY (TELEGRAM_HQ_CHAT_ID; no fallback
    # to AI SPACE / My Life & Agent HQ chats), and never accept the public channel.
    hq = clean_env_value(os.getenv("TELEGRAM_HQ_CHAT_ID"))
    public = clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID"))
    non_hq = {
        clean_env_value(os.getenv(k))
        for k in ("TELEGRAM_CHAT_ID", "TELEGRAM_DM_CHAT_ID", "TELEGRAM_WATCHDOG_CHAT_ID")
    }
    non_hq.discard("")
    src = clean_env_value(source_chat_id)
    if not hq or hq != SOCIAL_HQ_CHAT_ID or not src or hq in non_hq or (public and hq == public):
        return False
    return hq == src


def _public_post_pacing_reason(now: datetime | None, force: bool) -> str:
    """Return a non-empty reason when public channel pacing throttles a publish."""
    if force:
        return ""
    now_utc = now or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    now_utc = now_utc.astimezone(timezone.utc)
    last = pl.last_publish_at(channel=AI_POST_CHANNEL_HANDLE)
    try:
        state = load_json(STATE_FILE)
        raw = state.get("last_public_post_at")
        if raw:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            if last is None or dt > last:
                last = dt
    except Exception:
        pass
    if last is None:
        return ""
    raw_min = clean_env_value(os.getenv("TELEGRAM_AI_POST_MIN_INTERVAL_MINUTES", "120")) or "120"
    try:
        min_interval = max(0, int(raw_min))
    except Exception:
        min_interval = 120
    elapsed_min = (now_utc - last.astimezone(timezone.utc)).total_seconds() / 60.0
    if min_interval > 0 and elapsed_min < min_interval:
        return f"min spacing {min_interval}m: last public post {elapsed_min:.0f}m ago"
    slot_gate = clean_env_value(os.getenv("TELEGRAM_AI_POST_SLOT_GATE", "false")).lower() in {
        "1", "true", "yes", "on",
    }
    if slot_gate and eat.direct_post_slot_key(now_utc) == eat.direct_post_slot_key(last):
        return f"already posted in EAT slot {eat.direct_post_slot(now_utc)}"
    return ""


def publish_social_to_telegram(
    row: dict[str, str],
    *,
    now: datetime | None = None,
    force: bool = False,
) -> tuple[bool, str]:
    """Publish one approved social draft to TELEGRAM_CHANNEL_ID. Never Buffer/AI SPACE.

    Delivers immediately 24/7; there is no night-mute gate on approval publishes.
    Persistent dedupe (30-day TTL) and public-channel pacing still apply.
    """
    token = clean_env_value(os.getenv("TELEGRAM_BOT_TOKEN"))
    channel = clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID"))
    import content_safety as safety
    try:
        text = safety.sanitize_post_text(row.get("Telegram Text") or "", reject_code=True)
    except ValueError as e:
        warn(f"Direct publish refused: {e}")
        return False, "code_density_rejected"
    text = format_for_channel(text, "telegram_public")
    if not token or not channel:
        warn("Direct publish skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_ID missing.")
        return False, "missing_env"
    non_channel = {
        clean_env_value(os.getenv(k))
        for k in ("TELEGRAM_CHAT_ID", "TELEGRAM_DM_CHAT_ID", "TELEGRAM_WATCHDOG_CHAT_ID")
    }
    non_channel.discard("")
    allow_dm_publish = clean_env_value(os.getenv("TELEGRAM_ALLOW_DM_PUBLISH")).lower() in {"1", "true", "yes", "on"}
    if channel in non_channel and not allow_dm_publish:
        warn(
            "Direct publish refused: TELEGRAM_CHANNEL_ID resolves to a non-channel chat "
            "(AI SPACE/HQ DM); not publishing."
        )
        return False, "channel_is_non_public_chat"
    if not text:
        warn("Direct publish skipped: empty Telegram Text.")
        return False, "empty_text"
    fp = pl.fingerprints(
        url=row.get("Reference URL") or "",
        title=row.get("Topic or Certificate") or "",
        text=row.get("Telegram Text") or "",
    )
    if pl.is_recently_published(
        url=fp["url"],
        title=fp["normalized_title"],
        topic_hash=fp["topic_hash"],
        content_hash=fp["content_hash"],
        channel=AI_POST_CHANNEL_HANDLE,
        now=now,
    ):
        warn(
            "Direct publish skipped: item already published to "
            f"{AI_POST_CHANNEL_HANDLE} within 30-day TTL "
            f"topic={fp['normalized_title'][:60]!r} url={fp['url'][:80]}"
        )
        try:
            pl.record_skip(
                _content_key(row),
                detail="already published within 30-day TTL (url/topic/content hash)",
                source="handle_telegram_callback",
                channel=AI_POST_CHANNEL_HANDLE,
                platform="telegram_ai_post",
                **fp,
            )
        except Exception:
            pass
        return False, "already_published"
    pacing_reason = _public_post_pacing_reason(now, force)
    if pacing_reason:
        warn(
            f"Direct publish skipped (pacing guard: {pacing_reason}); "
            f"leaving draft Approved for next slot topic={fp['normalized_title'][:60]!r}"
        )
        try:
            pl.record_skip(
                _content_key(row),
                detail=f"pacing guard: {pacing_reason}",
                source="handle_telegram_callback",
                channel=AI_POST_CHANNEL_HANDLE,
                platform="telegram_ai_post",
                **fp,
            )
        except Exception:
            pass
        return False, "throttled"
    targets = [channel]
    if channel == AI_POST_CHANNEL_ID:
        targets.append(AI_POST_CHANNEL_HANDLE)
    last_error = ""
    for idx, target_chat in enumerate(targets):
        payload = urllib.parse.urlencode({
            "chat_id": target_chat,
            "text": text[:4000],
            "disable_web_page_preview": "true",
            "parse_mode": "HTML",
        }).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        target = mask_chat_id(target_chat)
        try:
            log(f"Telegram direct publish target channel={target} source=TELEGRAM_CHANNEL_ID")
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = ""
                try:
                    body = resp.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                if 200 <= resp.status < 300:
                    log(
                        f"Telegram direct publish OK channel={target} "
                        f"status={resp.status} response={body[:300]}"
                    )
                    try:
                        published_at = (
                            now if now is not None else datetime.now(timezone.utc)
                        )
                        if published_at.tzinfo is None:
                            published_at = published_at.replace(tzinfo=timezone.utc)
                        published_at = published_at.astimezone(timezone.utc)
                        pl.record_publish(
                            _content_key(row),
                            detail="direct @as_hakimo publish",
                            source="handle_telegram_callback",
                            channel=AI_POST_CHANNEL_HANDLE,
                            platform="telegram_ai_post",
                            target_chat_id=target_chat,
                            ts=published_at.isoformat(),
                            slot_key=eat.direct_post_slot_key(published_at),
                            **fp,
                        )
                    except Exception as e:
                        warn(f"Could not record publish ledger entry: {e}")
                    return True, "ok"
                warn(
                    f"Telegram direct publish non-2xx channel={target} "
                    f"status={resp.status} response={body[:300]}"
                )
                last_error = f"http_{resp.status}"
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            warn(
                f"Telegram direct publish HTTP {e.code} channel={target} "
                f"response={(detail or str(e.reason))[:300]}"
            )
            last_error = str(e)[:200]
            chat_not_found = e.code == 400 and "chat not found" in (detail or "").lower()
            if chat_not_found and idx + 1 < len(targets):
                warn(
                    f"Direct publish chat not found for pinned channel id; retrying with "
                    f"{AI_POST_CHANNEL_HANDLE} (bot must be channel admin)."
                )
                continue
            if chat_not_found:
                warn(
                    f"Hint: add the bot to {AI_POST_CHANNEL_HANDLE} as an admin with post rights, "
                    "or verify TELEGRAM_CHANNEL_ID."
                )
            return False, last_error
        except Exception as e:
            warn(f"Telegram direct publish FAILED channel={target} error={e}")
            return False, str(e)[:200]
    return False, last_error


def handle_social(action: str, item_id: str, source_chat_id: str | None = None, allow_direct_publish: bool = True) -> bool:
    state = load_json(STATE_FILE)
    smap = state.get("social_action_map", {}) if isinstance(state.get("social_action_map"), dict) else {}
    meta = smap.get(item_id, {}) if isinstance(smap.get(item_id), dict) else {}
    rows = read_csv(CONTENT_QUEUE)
    if not rows:
        warn("content-queue.csv not found or empty.")
        return False

    target_idx = None
    for i, r in enumerate(rows):
        key = _content_key(r)
        if meta.get("key") and key == meta.get("key"):
            target_idx = i
            break
        if short_id(key) == item_id:
            target_idx = i
            break
    if target_idx is None:
        warn(f"Unknown social id {item_id}; no matching content row.")
        return False

    row = rows[target_idx]
    status = (row.get("Status") or "").strip().lower()
    if action == "approve":
        existing_bs = (row.get("Buffer Status") or "").strip()
        buffer_locked = status == "draftedinbuffer" or existing_bs.startswith(
            ("Drafted:", "Queued:", "PartialQueueError:")
        )
        telegram_direct_published = existing_bs.startswith("TelegramDirectPublished")
        if status in {"approved", "queued", "posted"} or telegram_direct_published:
            log(f"Social row already {row.get('Status') or existing_bs} (id={item_id}); approve ignored.")
            return False
        can_direct_publish = (
            direct_publish_enabled() and allow_direct_publish and approval_from_hq(source_chat_id)
        )
        # A Buffer draft lock must not block an HQ-approved direct Telegram publish.
        # When direct publish is not eligible, keep the existing Buffer protection.
        if buffer_locked and not can_direct_publish:
            log(
                f"Social row already sent to Buffer ({row.get('Status') or existing_bs}); "
                f"approve ignored (id={item_id})."
            )
            return False
        row["Status"] = "Approved"
        bs = (row.get("Buffer Status") or "").strip()
        if not bs or bs.lower() == "notqueued":
            row["Buffer Status"] = "ApprovedByTelegram"
        if can_direct_publish:
            ok, info = publish_social_to_telegram(row)
            if ok:
                row["Status"] = "Posted"
                row["Buffer Status"] = "TelegramDirectPublished"
                log(
                    f"Approved draft published directly to Telegram channel "
                    f"(id={item_id}, hq={mask_chat_id(source_chat_id)}, "
                    f"channel={mask_chat_id(os.getenv('TELEGRAM_CHANNEL_ID'))})."
                )
            elif info == "already_published":
                row["Status"] = "Posted"
                row["Buffer Status"] = "TelegramDirectPublished"
                log(
                    f"Approved draft already published to Telegram channel within TTL; "
                    f"marked Posted without resending (id={item_id})."
                )
            elif info == "throttled":
                log(
                    f"Approved draft throttled by public-channel pacing; draft stays "
                    f"Approved for next staggered slot (id={item_id})."
                )
            else:
                warn(f"Direct Telegram publish failed ({info}); draft stays Approved, not retried automatically.")
        elif direct_publish_enabled():
            if not allow_direct_publish:
                log("Direct publish ignored: only repository_dispatch (verified Telegram callback) may publish; draft stays Approved.")
            elif not approval_from_hq(source_chat_id):
                log("Direct publish opt-in ignored: approve did not originate in TELEGRAM_HQ_CHAT_ID; draft stays Approved.")
    elif action == "skip":
        bs = (row.get("Buffer Status") or "").strip()
        if status in {"skipped", "posted", "queued", "draftedinbuffer"} or bs.startswith(
            ("Drafted:", "Queued:", "PartialQueueError:")
        ):
            # Never orphan an existing Buffer draft or erase its recorded post IDs.
            log(f"Social row already sent to Buffer ({row.get('Status') or bs}); cannot skip (id={item_id}).")
            return False
        row["Status"] = "Skipped"
        if not bs or bs.lower() in {"notqueued", "approvedbytelegram"}:
            row["Buffer Status"] = "Skipped"
    elif action == "rewrite":
        if status == "rewrite_requested":
            log(f"Social row already marked rewrite requested (id={item_id}).")
            return False
        row["Status"] = "RewriteRequested"
        row["Buffer Status"] = "RewriteRequested"
    else:
        warn(f"Unknown social action: {action}")
        return False

    rows[target_idx] = row
    headers = CONTENT_HEADERS
    try:
        with CONTENT_QUEUE.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                headers = list(reader.fieldnames)
                for h in CONTENT_HEADERS:
                    if h not in headers:
                        headers.append(h)
    except Exception:
        pass
    write_csv(CONTENT_QUEUE, rows, headers)
    log(f"Updated content row status -> {row.get('Status')} (id={item_id})")
    return True


def main() -> int:
    payload = normalize_payload(parse_payload())
    domain = payload["domain"]
    action = payload["action"]
    item_id = payload["id"]
    if not domain or not action or not item_id:
        warn(f"Invalid callback payload after normalization: {payload.get('callback_data')!r}")
        return 0
    if not re.fullmatch(r"[a-z]+", domain) or not re.fullmatch(r"[a-z0-9_-]+", action) or not re.fullmatch(r"[a-f0-9]{6,32}", item_id):
        warn(f"Rejecting malformed callback fields: {domain}:{action}:{item_id}")
        return 0

    state = load_json(STATE_FILE)
    dedupe_key = f"{domain}:{action}:{item_id}"
    if already_processed(state, dedupe_key):
        log(f"Duplicate callback ignored: {dedupe_key}")
        return 0

    changed = False
    if domain == "focus":
        changed = handle_focus(action, item_id)
    elif domain == "job":
        changed = handle_job(action, item_id)
    elif domain == "social":
        tg_meta = payload.get("telegram") if isinstance(payload.get("telegram"), dict) else {}
        event_name = (os.getenv("CALLBACK_EVENT_NAME") or "repository_dispatch").strip().lower()
        allow_direct = event_name == "repository_dispatch"
        changed = handle_social(action, item_id, str(tg_meta.get("chat_id") or ""), allow_direct)
    else:
        warn(f"Unknown callback domain: {domain}")
        # still mark processed to avoid loops on bad payloads
        mark_processed(state, dedupe_key)
        save_json(STATE_FILE, state)
        return 0

    # mark processed when handled OR when it was a safe no-op/unknown-id inside handler? 
    # For unknown IDs we return False but do not mark as processed so a future state sync can recover.
    if changed:
        mark_processed(state, dedupe_key)
        save_json(STATE_FILE, state)
    else:
        # no state change; keep idempotent/no-crash behavior
        log(f"No state change for {dedupe_key} (unknown/duplicate/already-applied).")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as e:
        warn(f"Unhandled error: {e}")
        # Do not crash the workflow into a confusing state; logs show the issue.
        raise
