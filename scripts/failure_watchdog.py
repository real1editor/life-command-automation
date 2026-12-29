#!/usr/bin/env python3
"""Smart failure watchdog (Phase 4).

Sends a concise Telegram diagnostic alert when a GitHub Actions workflow fails.
Designed to be safe in CI: never prints secrets, never crashes the workflow.

Target chat resolution (private "My Life & Agent HQ" preferred):
  1) TELEGRAM_WATCHDOG_CHAT_ID
  2) TELEGRAM_DM_CHAT_ID
  3) TELEGRAM_CHAT_ID only when WATCHDOG_FALLBACK_TO_TELEGRAM_CHAT_ID is truthy
If no target is resolved, logs a warning and exits 0 (no-op).

Delivery receipt guard (Phase 5): verifies that the most recent Telegram
delivery for the given mode was successful within max-age-hours and, for
focus/voice modes, that the target chat matches TELEGRAM_CHAT_ID (AI SPACE).

State (optional dedup/cooldown): data/.watchdog_state.json (ephemeral in CI unless committed).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import eat_schedule as eat

ROOT = Path(__file__).resolve().parents[1]
STATE_FILE = ROOT / "data/.watchdog_state.json"
TELEGRAM_STATE_FILE = ROOT / "data/.telegram_state.json"
RECEIPT_FILE = ROOT / "data/.telegram_delivery_receipt.json"

AI_SPACE_CHAT_ID = "-1005632504727"
SOCIAL_HQ_CHAT_ID = "-1005664780089"
PUBLIC_CHANNEL_CHAT_ID = "@as_hakimo"
PUBLIC_CHANNEL_NUMERIC_ID = "-1006031780707"
PRIVATE_DELIVERY_MODES = ("focus", "voice")

SECRET_PATTERNS = [
    re.compile(r"(bot\d+:[A-Za-z0-9_-]{20,})"),  # telegram bot token
    re.compile(r"(ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"(github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(xox[baprs]-[A-Za-z0-9-]{10,})"),
    re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"),
    re.compile(r"(sk-[A-Za-z0-9]{20,})"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE),
]
ENV_SECRET_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "GITHUB_PAT",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENERATIVE_AI_API_KEY",
    "OPENROUTER_API_KEY",
    "IMAP_PASS",
    "BUFFER_API_KEY",
)


def log(msg: str) -> None:
    print(f"[watchdog] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[watchdog][WARN] {msg}", file=sys.stderr, flush=True)


def _is_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def redact(text: str, max_len: int = 500) -> str:
    if not text:
        return ""
    out = str(text)
    # redact known env secret values if present
    for key in ENV_SECRET_KEYS:
        val = os.getenv(key)
        if val and len(val) >= 8:
            out = out.replace(val, "[REDACTED]")
    for pat in SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    # redact key=value token-like pairs
    out = re.sub(r"(?i)(token|secret|password|api[_-]?key|authorization)=([^\s&]+)", r"\1=[REDACTED]", out)
    out = re.sub(r"\s+", " ", out).strip()
    if len(out) > max_len:
        out = out[: max_len - 3] + "..."
    return out


def load_state() -> dict:
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        warn(f"Could not save watchdog state (non-fatal): {e}")


def resolve_chat_id() -> tuple[str | None, str]:
    for key in ("TELEGRAM_WATCHDOG_CHAT_ID", "TELEGRAM_DM_CHAT_ID"):
        val = (os.getenv(key) or "").strip()
        if val:
            return val, key
    if _is_truthy(os.getenv("WATCHDOG_FALLBACK_TO_TELEGRAM_CHAT_ID")):
        val = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
        if val:
            return val, "TELEGRAM_CHAT_ID(fallback-enabled)"
    return None, "none"


def queue_overnight_alert(workflow: str, message: str, key: str) -> None:
    """Queue failure alerts during night mute (20:00-05:00 EAT) for the 05:00 package."""
    try:
        state = {}
        if TELEGRAM_STATE_FILE.exists():
            state = json.loads(TELEGRAM_STATE_FILE.read_text(encoding="utf-8") or "{}")
        if not isinstance(state, dict):
            state = {}
        queue = state.get("overnight_alerts") if isinstance(state.get("overnight_alerts"), list) else []
        if not any(isinstance(x, dict) and x.get("key") == key for x in queue):
            queue.append({
                "key": key,
                "workflow": redact(workflow, 120),
                "message": redact(message, 400),
                "queued_at": datetime.now(timezone.utc).isoformat(),
            })
        state["overnight_alerts"] = queue[-50:]
        TELEGRAM_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        TELEGRAM_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        warn(f"Could not queue overnight alert (non-fatal): {redact(str(e), 200)}")


def build_run_url(args: argparse.Namespace) -> str:
    explicit = (args.run_url or "").strip()
    if explicit:
        return redact(explicit, 300)
    server = (args.server_url or os.getenv("GITHUB_SERVER_URL") or "https://github.com").strip().rstrip("/")
    repo = (args.repository or os.getenv("GITHUB_REPOSITORY") or "").strip()
    run_id = (args.run_id or os.getenv("GITHUB_RUN_ID") or "").strip()
    if repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return "(run URL unavailable)"


def build_message(args: argparse.Namespace, run_url: str) -> str:
    workflow = redact(args.workflow or os.getenv("GITHUB_WORKFLOW") or "unknown-workflow", 120)
    job = redact(args.job or os.getenv("GITHUB_JOB") or "unknown-job", 120)
    ref = redact(args.ref or os.getenv("GITHUB_REF_NAME") or os.getenv("GITHUB_REF") or "unknown-ref", 120)
    sha = redact(args.sha or os.getenv("GITHUB_SHA") or "", 40)
    run_id = redact(args.run_id or os.getenv("GITHUB_RUN_ID") or "unknown", 40)
    event = redact(args.event_name or os.getenv("GITHUB_EVENT_NAME") or "unknown", 40)
    failing_step = redact(args.failing_step or os.getenv("FAILING_STEP") or "unknown (see run log)", 200)
    hint = redact(args.hint or "", 300)

    short_sha = sha[:12] if sha else "n/a"
    lines = [
        "ALERT: GitHub Actions workflow failed",
        f"Workflow: {workflow}",
        f"Job: {job}",
        f"Failing step: {failing_step}",
        f"Ref: {ref} | SHA: {short_sha} | Event: {event}",
        f"Run: {run_id}",
        f"URL: {run_url}",
    ]
    if hint:
        lines.append(f"Hint: {hint}")
    lines.append("Action: open URL, inspect failed step logs, rerun after fix.")
    return "\n".join(lines)


def dedupe_key(message: str) -> str:
    # key on stable failure identity (not timestamp)
    base = re.sub(r"Run: .*", "Run:", message)
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def should_send(state: dict, key: str, cooldown_seconds: int) -> tuple[bool, str]:
    now = datetime.now(timezone.utc)
    entry = (state.get("watchdog") or {}).get(key)
    if not isinstance(entry, dict):
        return True, "new"
    last = entry.get("last_sent_at")
    if not last:
        return True, "new"
    try:
        last_dt = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
    except Exception:
        return True, "bad-state"
    age = (now - last_dt.astimezone(timezone.utc)).total_seconds()
    if age < cooldown_seconds:
        return False, f"cooldown({int(cooldown_seconds - age)}s_left)"
    return True, "cooldown-expired"


def mark_sent(state: dict, key: str, meta: dict) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    root = state.setdefault("watchdog", {})
    if not isinstance(root, dict):
        root = {}
        state["watchdog"] = root
    root[key] = {"last_sent_at": now, **meta}
    # bound state
    if len(root) > 200:
        # keep newest by insertion order (Py3.7+ dict preserves order)
        for k in list(root.keys())[:-200]:
            del root[k]
    return state


def send_telegram(token: str, chat_id: str, text: str, timeout: int = 15) -> tuple[bool, str]:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": "false",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if 200 <= resp.status < 300:
                return True, "ok"
            return False, f"http_{resp.status}:{redact(body, 200)}"
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return False, f"http_{e.code}:{redact(detail or str(e), 200)}"
    except Exception as e:
        return False, redact(str(e), 200)


def clean_env_value(value: object) -> str:
    s = str(value or "").strip()
    while True:
        cleaned = s.strip().strip("\"'").strip()
        if cleaned == s:
            return s
        s = cleaned


def _send_delivery_alert(mode: str, reason: str, receipt_path: Path) -> bool:
    """Send a concise watchdog alert for a failed delivery receipt check."""
    text = redact(
        "ALERT: Telegram delivery receipt check failed\n"
        f"Mode: {mode}\n"
        f"Reason: {reason}\n"
        f"Receipt: {receipt_path.name}\n"
        "Action: inspect the latest workflow send and delivery receipt.",
        800,
    )
    chat_id, source = resolve_chat_id()
    token = clean_env_value(os.getenv("TELEGRAM_BOT_TOKEN"))
    if not chat_id or not token:
        warn("Delivery receipt alert not sent: watchdog chat target or TELEGRAM_BOT_TOKEN is missing.")
        return False
    sent, info = send_telegram(token, chat_id, text)
    if sent:
        log(f"Delivery receipt alert sent (target source={source}).")
    else:
        warn(f"Delivery receipt alert failed: {redact(info, 200)}")
    return sent


def check_delivery_mode(
    mode: str,
    receipt_path: Path,
    max_age_hours: int = 24,
    strict_exit: bool = False,
) -> bool:
    """Verify the delivery receipt for the given mode.

    Returns True only when the mode's last send was ok, fresh, and (for
    focus/voice) targeted at AI SPACE. Any failure triggers a watchdog alert
    and returns False; callers map False to exit code 1 with --strict-exit.
    """
    receipt_path = Path(receipt_path)

    def _fail(reason: str) -> bool:
        warn(reason)
        _send_delivery_alert(mode, reason, receipt_path)
        return False

    if not receipt_path.exists():
        return _fail(f"Receipt file not found: {receipt_path}")

    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception as e:
        return _fail(f"Could not read receipt file: {e}")

    if not isinstance(receipt, dict):
        return _fail("Receipt file is not a valid JSON object.")

    # Check the mode-specific entry
    modes = receipt.get("modes", {})
    if not isinstance(modes, dict):
        return _fail("Receipt 'modes' field is not a valid JSON object.")
    mode_entry = modes.get(mode)
    if not isinstance(mode_entry, dict):
        return _fail(f"No delivery receipt entry for mode '{mode}'.")

    # Check ok=True
    if not mode_entry.get("ok", False):
        return _fail(f"Mode '{mode}' last send had ok=False.")

    # Check age within max-age-hours
    delivered_at_utc = str(mode_entry.get("delivered_at_utc") or "").strip()
    delivered_at_eat = str(mode_entry.get("delivered_at_eat") or "").strip()
    delivered_dt = None
    if delivered_at_utc:
        try:
            delivered_dt = datetime.fromisoformat(delivered_at_utc.replace("Z", "+00:00"))
        except Exception as e:
            return _fail(f"Could not parse delivered_at_utc: {e}")
    elif delivered_at_eat:
        try:
            delivered_dt = datetime.strptime(delivered_at_eat, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=eat.EAT
            )
        except Exception as e:
            return _fail(f"Could not parse delivered_at_eat: {e}")
    else:
        return _fail(f"Mode '{mode}' receipt is missing a delivery timestamp.")

    if delivered_dt.tzinfo is None:
        delivered_dt = delivered_dt.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    age_hours = (now - delivered_dt.astimezone(timezone.utc)).total_seconds() / 3600
    if age_hours > max_age_hours:
        return _fail(
            f"Mode '{mode}' delivery is {age_hours:.1f}h old, "
            f"exceeding max-age-hours={max_age_hours}."
        )

    # For focus/voice modes, enforce AI SPACE (TELEGRAM_CHAT_ID) isolation.
    if mode in PRIVATE_DELIVERY_MODES:
        receipt_chat_id = clean_env_value(mode_entry.get("target_chat_id"))
        telegram_chat_id = clean_env_value(os.getenv("TELEGRAM_CHAT_ID"))
        forbidden = {
            PUBLIC_CHANNEL_CHAT_ID.lower(),
            PUBLIC_CHANNEL_NUMERIC_ID,
            SOCIAL_HQ_CHAT_ID,
            clean_env_value(os.getenv("TELEGRAM_CHANNEL_ID")).lower(),
            clean_env_value(os.getenv("TELEGRAM_HQ_CHAT_ID")).lower(),
        }
        forbidden.discard("")
        expected_chat_id = telegram_chat_id or AI_SPACE_CHAT_ID
        if not receipt_chat_id:
            return _fail(
                f"Mode '{mode}' receipt is missing target_chat_id (AI SPACE isolation check failed)."
            )
        if receipt_chat_id.lower() in forbidden or receipt_chat_id != expected_chat_id:
            return _fail(
                f"Mode '{mode}' receipt target_chat_id={receipt_chat_id} does not match "
                f"AI SPACE TELEGRAM_CHAT_ID={expected_chat_id} (misrouted delivery)."
            )

    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Send CI failure watchdog alert to Telegram (safe no-op on misconfig).")
    ap.add_argument("--workflow", default="")
    ap.add_argument("--job", default="")
    ap.add_argument("--ref", default="")
    ap.add_argument("--sha", default="")
    ap.add_argument("--run-id", default="")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--server-url", default="")
    ap.add_argument("--repository", default="")
    ap.add_argument("--event-name", default="")
    ap.add_argument("--failing-step", default="")
    ap.add_argument("--hint", default="")
    ap.add_argument("--cooldown-seconds", type=int, default=int(os.getenv("WATCHDOG_COOLDOWN_SECONDS", "600")))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--check-delivery-mode",
        type=str,
        default="",
        metavar="MODE",
        help="Verify the latest delivery receipt for MODE (e.g. voice, focus)",
    )
    ap.add_argument("--max-age-hours", type=int, default=24, help="Maximum age in hours for delivery receipt validation")
    ap.add_argument("--receipt-path", default=str(RECEIPT_FILE), help="Path to delivery receipt JSON file")
    ap.add_argument("--strict-exit", action="store_true", help="Exit with code 1 if delivery check fails")
    args = ap.parse_args(argv)

    try:
        if (args.check_delivery_mode or "").strip():
            delivery_ok = check_delivery_mode(
                args.check_delivery_mode.strip(),
                Path(args.receipt_path),
                args.max_age_hours,
                args.strict_exit,
            )
            if not delivery_ok and args.strict_exit:
                return 1

        run_url = build_run_url(args)
        message = build_message(args, run_url)
        key = dedupe_key(message)
        log(f"dedupe_key={key}")

        state = load_state()
        ok_to_send, reason = should_send(state, key, max(0, args.cooldown_seconds))
        if not ok_to_send:
            log(f"Suppressed alert ({reason}) to avoid spam.")
            print(message)
            return 0

        chat_id, source = resolve_chat_id()
        token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()

        if args.dry_run:
            log(f"dry-run: would send via chat source={source} (chat id redacted)")
            print(message)
            return 0

        if eat.quiet_hours_blocked():
            queue_overnight_alert(
                args.workflow or os.getenv("GITHUB_WORKFLOW") or "unknown-workflow",
                message, key,
            )
            log("Night mute active (20:00-05:00 EAT); failure alert queued for 05:00 Morning Command Package.")
            print(message)
            return 0

        if not chat_id:
            warn("No watchdog chat target configured. Set TELEGRAM_WATCHDOG_CHAT_ID (preferred) or TELEGRAM_DM_CHAT_ID. No alert sent.")
            print(message)
            return 0
        if not token:
            warn("TELEGRAM_BOT_TOKEN missing. No alert sent.")
            print(message)
            return 0

        sent, info = send_telegram(token, chat_id, message)
        if sent:
            mark_sent(state, key, {"source": source, "workflow": redact(args.workflow or os.getenv("GITHUB_WORKFLOW") or "", 80)})
            save_state(state)
            log(f"Alert sent (target source={source}).")
            return 0

        warn(f"Alert delivery failed (non-fatal): {info}")
        return 0
    except Exception as e:
        warn(f"Watchdog error (non-fatal): {redact(str(e), 300)}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
