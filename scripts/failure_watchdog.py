#!/usr/bin/env python3
"""Smart failure watchdog (Phase 4).

Sends a concise Telegram diagnostic alert when a GitHub Actions workflow fails.
Designed to be safe in CI: never prints secrets, never crashes the workflow.

Target chat resolution (private "My Life & Agent HQ" preferred):
  1) TELEGRAM_WATCHDOG_CHAT_ID
  2) TELEGRAM_DM_CHAT_ID
  3) TELEGRAM_CHAT_ID only when WATCHDOG_FALLBACK_TO_TELEGRAM_CHAT_ID is truthy
If no target is resolved, logs a warning and exits 0 (no-op).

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
    args = ap.parse_args(argv)

    try:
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
        print(message)
        return 0
    except Exception as e:
        warn(f"Watchdog error (non-fatal): {redact(str(e), 300)}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
