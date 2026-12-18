#!/usr/bin/env python3
"""Send Telegram notifications for this system (stdlib only).

Modes:
  --mode focus    : send latest focus/checklist report or a provided message
  --mode jobs     : send high-match (>=7) drafted jobs not yet alerted
  --mode digest   : send ADHD-friendly digest from data/daily_emails.json
  --mode content  : send approved Telegram posts from content-queue
  --mode test     : send a small test message

Env:
  TELEGRAM_BOT_TOKEN (required to actually send)
  TELEGRAM_CHAT_ID   (fallback destination)
  TELEGRAM_CHANNEL_ID (optional; used for content posts)
  JOB_TRACKER, CONTENT_QUEUE, DAILY_EMAILS_JSON, REPORTS_DIR
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
DAILY_EMAILS_JSON = ROOT / os.getenv("DAILY_EMAILS_JSON", "data/daily_emails.json")
REPORTS_DIR = ROOT / os.getenv("REPORTS_DIR", "reports")
STATE_FILE = ROOT / "data/.telegram_state.json"


def log(msg: str) -> None:
    print(f"[telegram] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[telegram][WARN] {msg}", file=sys.stderr, flush=True)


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


def chunk(text: str, limit: int = 3800) -> list[str]:
    text = (text or "").strip()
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


def send_message(text: str, chat_id: str | None = None) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        warn("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set. Printing message instead of sending.")
        print("----- TELEGRAM MESSAGE -----")
        print(text)
        print("----------------------------")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok_any = False
    for part in chunk(text):
        payload = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": part,
            "disable_web_page_preview": "true",
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                if resp.status >= 200 and resp.status < 300:
                    ok_any = True
                else:
                    warn(f"Telegram API non-2xx: {resp.status} {body}")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            warn(f"Telegram API HTTP {e.code}: {detail or e.reason}")
            if e.code == 400 and "chat not found" in (detail or "").lower():
                warn("Hint: add this bot to the target group/channel (or make it admin for channels), or set TELEGRAM_CHAT_ID to a chat the bot has already seen.")
        except Exception as e:
            warn(f"Failed to send Telegram message: {e}")
    return ok_any


def latest_report() -> str | None:
    if not REPORTS_DIR.exists():
        return None
    files = sorted(REPORTS_DIR.glob("*.md"))
    if not files:
        return None
    return files[-1].read_text(encoding="utf-8", errors="replace").strip()


def send_focus(message: str | None = None) -> int:
    text = message or latest_report()
    if not text:
        warn("No focus message or report found.")
        return 0
    header = "🎯 ADHD Focus Check-in\n\n"
    send_message(header + text)
    return 0


def send_jobs() -> int:
    rows = read_csv(JOB_TRACKER)
    if not rows:
        warn("No job tracker found.")
        return 0
    state = load_state()
    alerted = set(state.get("alerted_jobs", []))
    changed = False
    for r in rows:
        url = (r.get("Job URL") or "").strip()
        score_raw = (r.get("Match Score") or "").strip()
        status = (r.get("Status") or "").strip()
        try:
            score = float(score_raw)
        except Exception:
            continue
        if score < 7 or status.lower() not in {"drafted", "ready", "scored"}:
            continue
        key = url or f"{r.get('Platform','')}|{r.get('Job Title','')}"
        if key in alerted:
            continue
        msg = (
            f"💼 [{(r.get('Skill Track') or 'track').strip()} | {score:g}/10] {(r.get('Job Title') or '').strip()}\n"
            f"Platform: {(r.get('Platform') or '').strip()}\n"
            f"URL: {url or '(no url)'}\n"
            f"Missing: {(r.get('Missing Requirements') or 'None').strip()}\n\n"
            f"Draft cover letter (review before sending):\n{(r.get('Tailored Cover Letter') or '(no draft)').strip()}\n\n"
            f"⚠️ Manual action only: review/edit and submit yourself. No auto-apply."
        )
        if send_message(msg):
            alerted.add(key)
            changed = True
        else:
            # still mark as alerted locally to avoid spam in dry-run? no.
            pass
    if changed:
        state["alerted_jobs"] = sorted(alerted)[-500:]
        save_state(state)
        log("Job alerts state updated.")
    else:
        log("No new high-score job alerts to send.")
    return 0


def _digest_hash(items: list[dict[str, str]]) -> str:
    # Stable hash of the digest payload so partial Layer A success doesn't resend in fallback.
    import hashlib
    norm = []
    for it in items[:8]:
        if isinstance(it, dict):
            norm.append({
                "from": (it.get("from") or "").strip(),
                "subject": (it.get("subject") or "").strip(),
                "snippet": (it.get("snippet") or "").strip(),
                "suggested_action": (it.get("suggested_action") or "").strip(),
            })
    raw = json.dumps(norm, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def send_digest(force: bool = False) -> int:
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
    digest_hash = _digest_hash(items)
    if not force and state.get("last_digest_hash") == digest_hash:
        log(f"Digest unchanged (hash {digest_hash[:12]}). Skipping duplicate send.")
        return 0
    if not items:
        text = "📬 Priority digest: no new priority emails found. Pick your #1 focus and do a 25-minute block."
    else:
        lines = ["📬 ADHD-Friendly Priority Email Digest", "", "Top items (act small):"]
        for i, it in enumerate(items[:8], 1):
            subj = (it.get("subject") or "(no subject)").strip()
            frm = (it.get("from") or "").strip()
            snippet = (it.get("snippet") or "").strip()
            action = (it.get("suggested_action") or "Decide: reply / archive / schedule (2 min).").strip()
            lines.append(f"{i}. {subj} — {frm}")
            if snippet:
                lines.append(f"   - {snippet[:160]}")
            lines.append(f"   - Next: {action}")
        lines += ["", "Rule: handle #1 now (<=25 min), then stop. No inbox rabbit hole."]
        text = "\n".join(lines)
    if send_message(text):
        state["last_digest_hash"] = digest_hash
        state["last_digest_sent_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        save_state(state)
        log("Digest sent and state updated.")
    else:
        warn("Digest not sent; state not updated (will retry).")
    return 0


def send_content() -> int:
    rows = read_csv(CONTENT_QUEUE)
    if not rows:
        warn("No content queue found.")
        return 0
    state = load_state()
    posted = set(state.get("posted_content", []))
    channel = os.getenv("TELEGRAM_CHANNEL_ID") or os.getenv("TELEGRAM_CHAT_ID")
    for r in rows:
        status = (r.get("Status") or "").strip().lower()
        text = (r.get("Telegram Text") or "").strip()
        if not text or status not in {"ready", "approved", "drafted"}:
            continue
        key = (r.get("Date","") + "|" + r.get("Topic or Certificate","") + "|" + text[:60]).strip()
        if key in posted:
            continue
        msg = f"📣 {(r.get('Skill Track') or 'general').strip()}\n\n{text}"
        if send_message(msg, chat_id=channel):
            posted.add(key)
            # Do not change Status here: Buffer still needs this row to remain queue-eligible.
            # Duplicate Telegram sends are prevented by posted_content state, not by Status.
    if posted:
        state["posted_content"] = sorted(posted)[-500:]
        save_state(state)
        log(f"Telegram posts recorded in state: {len(posted)}")
    else:
        log("No new content posts to send.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["focus", "jobs", "digest", "content", "test"], required=True)
    ap.add_argument("--message", help="Optional message for focus/test mode")
    ap.add_argument("--force", action="store_true", help="Force send even if dedupe/hash says already sent")
    args = ap.parse_args()

    if args.mode == "focus":
        return send_focus(args.message)
    if args.mode == "jobs":
        return send_jobs()
    if args.mode == "digest":
        return send_digest(force=args.force)
    if args.mode == "content":
        return send_content()
    if args.mode == "test":
        send_message(args.message or "✅ Life Agent Telegram test: working.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
