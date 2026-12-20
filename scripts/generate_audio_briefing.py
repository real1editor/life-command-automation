#!/usr/bin/env python3
"""Generate a concise morning audio briefing (Phase 5).

Builds a clean TTS script from the latest reports/focus-*.md plus optional
digest/memory hints, then synthesizes with edge-tts when available.

Stdlib only except optional edge-tts. TTS/network failures are strictly non-fatal.
Generated audio should go to ${RUNNER_TEMP} in CI (never committed).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import eat_schedule as eat

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "reports"
MEMORY_FILE = ROOT / "memory/lessons-learned.md"
DAILY_EMAILS = ROOT / "data/daily_emails.json"
DEFAULT_OUTPUT = ROOT / "data/audio-briefing.mp3"
MAX_CHARS = 3500


def log(msg: str) -> None:
    print(f"[audio-briefing] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[audio-briefing][WARN] {msg}", file=sys.stderr, flush=True)


def strip_markdown(text: str) -> str:
    if not text:
        return ""
    s = text
    s = re.sub(r"```.*?```", " ", s, flags=re.S)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"^#{1,6}\s*", "", s, flags=re.M)
    s = re.sub(r"^\s*[-*+]\s+", "", s, flags=re.M)
    s = re.sub(r"^\s*\d+\.\s+", "", s, flags=re.M)
    s = s.replace("**", "").replace("__", "").replace("|", " ").replace(">", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def latest_focus_report() -> Path | None:
    if not REPORTS_DIR.exists():
        return None
    files = sorted(REPORTS_DIR.glob("focus-*.md"))
    return files[-1] if files else None


def _bullets(text: str, prefixes: tuple[str, ...], limit: int) -> list[str]:
    out: list[str] = []
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            low = line.lower()
            if "priority" in low:
                section = "priority"
            elif "tiny backup" in low or "strength" in low or "next 5" in low or "memory" in low:
                section = "support"
            else:
                section = None
            continue
        if section and line.startswith("- "):
            item = strip_markdown(line[2:])
            if item and item not in out:
                out.append(item)
            if len(out) >= limit:
                break
    return out[:limit]


def memory_hints(limit: int = 2) -> list[str]:
    if not MEMORY_FILE.exists():
        return []
    try:
        text = MEMORY_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    hints: list[str] = []
    in_monday = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.lower().startswith("### monday adjustments"):
            in_monday = True
            continue
        if in_monday and line.startswith("### "):
            break
        if in_monday and (line.startswith("- ") or line.startswith("  - ")):
            h = strip_markdown(line.lstrip("- "))
            h = re.sub(r"^(Life Commander|Job Scout|Social):\s*", "", h)
            if h and h not in hints:
                hints.append(h)
            if len(hints) >= limit:
                break
    return hints


def digest_topics(limit: int = 2) -> list[str]:
    if not DAILY_EMAILS.exists():
        return []
    try:
        items = json.loads(DAILY_EMAILS.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for it in items[:limit]:
        if not isinstance(it, dict):
            continue
        subject = strip_markdown(str(it.get("subject") or ""))
        action = strip_markdown(str(it.get("suggested_action") or ""))
        if subject:
            out.append(f"{subject}. Next: {action}" if action else subject)
    return out


def build_script(max_chars: int = MAX_CHARS) -> str:
    report = latest_focus_report()
    parts: list[str] = ["Good morning. Here is your daily briefing."]
    if report:
        try:
            raw = report.read_text(encoding="utf-8", errors="replace")
        except Exception:
            raw = ""
        date = ""
        m = re.search(r"focus-(\d{4}-\d{2}-\d{2})", report.name)
        if m:
            date = m.group(1)
        parts.append(f"Focus check-in for {date}." if date else "Latest focus check-in.")
        priority = _bullets(raw, ("priority",), 1)
        if priority:
            parts.append("Priority one: " + priority[0] + ".")
        backups = _bullets(raw, ("tiny backup",), 2)
        if backups:
            parts.append("If blocked: " + " Also, ".join(backups) + ".")
        next5 = []
        in_next = False
        for line in raw.splitlines():
            if line.strip().lower().startswith("## next 5"):
                in_next = True
                continue
            if in_next and line.strip().startswith("- "):
                next5.append(strip_markdown(line.strip()[2:]))
                break
        if next5:
            parts.append("Next five minute step: " + next5[0] + ".")
    else:
        parts.append("No focus report is available yet. Pick one 25 minute priority from your goals.")

    hints = memory_hints(2)
    if hints:
        parts.append("Memory note: " + " ".join(hints) + ".")
    topics = digest_topics(2)
    if topics:
        parts.append("Inbox highlights: " + " ".join(topics) + ".")

    parts.append("Keep the scope small. Start one timer, do the first physical step, and log the outcome.")

    text = strip_markdown(" ".join(parts))
    # TTS-friendly replacements
    text = text.replace("%", " percent").replace("&", " and ").replace(">=7", "seven or higher")
    text = re.sub(r"\s+([.,!?])", r"\1", text)
    text = text.strip()
    if len(text) > max_chars:
        cut = text[: max_chars - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
        text = cut + "..."
    return text.strip()


def edge_tts_available() -> bool:
    if importlib.util.find_spec("edge_tts") is not None:
        return True
    return subprocess.run(["bash", "-lc", "command -v edge-tts >/dev/null 2>&1"], check=False).returncode == 0


def synthesize(text: str, output: Path, voice: str) -> tuple[bool, str]:
    try:
        cmd = ["edge-tts", "--voice", voice, "--text", text, "--write-media", str(output)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        if proc.returncode == 0 and output.exists() and output.stat().st_size > 0:
            return True, "ok"
        return False, (proc.stderr or proc.stdout or f"edge-tts exit {proc.returncode}")[:500]
    except FileNotFoundError:
        return False, "edge-tts not installed"
    except Exception as e:
        return False, str(e)[:500]


def audio_gate_allowed(now=None, run_mode: str | None = None, is_retry: bool = False) -> bool:
    """Audio briefings: morning window only; never on retries or flash runs."""
    enabled = os.getenv("ENABLE_AUDIO_BRIEFING", "true").strip().lower() not in {"0", "false", "no", "off"}
    return eat.should_send_audio(
        run_mode if run_mode is not None else os.getenv("RUN_MODE"),
        now=now, enabled=enabled, is_retry=is_retry,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Print briefing and TTS availability; no files/network")
    ap.add_argument("--text-only", action="store_true", help="Print briefing text and exit 0")
    ap.add_argument("--morning-gated", action="store_true", help="Generate only inside 05:00-06:00 EAT first morning run")
    ap.add_argument("--output", default=os.getenv("AUDIO_BRIEFING_OUTPUT", str(DEFAULT_OUTPUT)))
    ap.add_argument("--voice", default=os.getenv("EDGE_TTS_VOICE", "en-US-AvaNeural"))
    ap.add_argument("--max-chars", type=int, default=MAX_CHARS)
    args = ap.parse_args(argv)

    try:
        if args.morning_gated:
            is_retry = os.getenv("MORNING_AUDIO_RETRY", "").strip().lower() in {"1", "true", "yes"}
            if not audio_gate_allowed(is_retry=is_retry):
                reasons = f"RUN_MODE={os.getenv('RUN_MODE','')} window={eat.eat_window()} retry={is_retry}"
                warn(f"Audio briefing gated off ({reasons}); only 05:00-06:00 EAT first morning run. Skipping.")
                return 0
        text = build_script(max_chars=max(200, args.max_chars))
        log(f"script_chars={len(text)}")
        if args.dry_run:
            print(text)
            log(f"edge_tts_available={edge_tts_available()}")
            return 0
        if args.text_only:
            print(text)
            return 0
        if not edge_tts_available():
            warn("edge-tts not available. Skipping synthesis (non-fatal).")
            print(text)
            return 0

        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        ok, info = synthesize(text, output, args.voice)
        if not ok:
            warn(f"TTS synthesis failed (non-fatal): {info}")
            print(text)
            return 0
        log(f"wrote {output} ({output.stat().st_size} bytes)")
        print(str(output))
        return 0
    except Exception as e:
        warn(f"Audio briefing error (non-fatal): {str(e)[:500]}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
