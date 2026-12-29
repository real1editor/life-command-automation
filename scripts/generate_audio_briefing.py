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

_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "\U000E0000-\U000E007F"
    "]+"
)

_PATH_PHRASES: tuple[tuple[str, str], ...] = (
    (r"\bdata[/\\]activity[-_ ]?log\.csv\b", "the activity log"),
    (r"\bactivity[-_ ]?log\.csv\b", "the activity log"),
    (r"\bdata[/\\]job[-_ ]?tracker\.csv\b", "the job tracker"),
    (r"\bjob[-_ ]?tracker\.csv\b", "the job tracker"),
    (r"\bdata[/\\]content[-_ ]?queue\.csv\b", "the content queue"),
    (r"\bcontent[-_ ]?queue\.csv\b", "the content queue"),
    (r"\bdata[/\\]daily_emails\.json\b", "the email digest"),
    (r"\bdaily_emails\.json\b", "the email digest"),
    (r"\bdata[/\\]source_health\.json\b", "the source health file"),
    (r"\bsource_health\.json\b", "the source health file"),
    (r"\bLIFE_GOALS\.md\b", "the life goals file"),
    (r"\breports[/\\]focus-\d{4}-\d{2}-\d{2}\.md\b", "the focus report"),
    (r"\bmemory[/\\]lessons-learned\.md\b", "the lessons learned file"),
)

_KNOWN_DIRS = {
    "data", "reports", "memory", "scripts", "tests", "profiles",
    "live_bridge", "webhook", ".github", ".opencode",
}

_TRACK_PHRASES: tuple[tuple[str, str], ...] = (
    (r"\bAI[-_ ]?ML[-_ ]?data\b", "AI and ML data"),
    (r"\bAI[-_ ]?ML\b", "AI and ML"),
    (r"\bqa[-_ ]testing\b", "Q A testing"),
    (r"\bfullstack[-_ ]web\b", "fullstack web"),
    (r"\bpython[-_ ]automation\b", "python automation"),
    (r"\bvideo[-_ ]editing\b", "video editing"),
    (r"\bece[-_ ]exit[-_ ](\d{4})\b", r"E C E exit \1"),
)

_PROMO_RE = re.compile(
    r"\b(?:"
    r"unsubscribe|sponsored|promotion|promotional|promo\s*code|"
    r"limited[- ]time|special offer|flash sale|on sale|buy now|shop now|"
    r"click here|sign up|register now|subscribe now|"
    r"newsletter|webinar|free trial|free time|new hobby|pick up a new hobby|"
    r"enroll now|intern with|leading brands|leading companies|"
    r"referral (?:bonus|program)|giveaway|prize draw|"
    r"course wants to spend|got a minute|ignoring us|we.ll stop these emails|"
    r"unlock more|first (?:6|six) months|discount|voucher|coupon"
    r")\b|\b\d+\s*(?:%|percent)\s*off\b",
    re.I,
)

_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

_SECTION_LABELS: tuple[str, ...] = (
    r"Focus\s+check-in",
    r"Priority\s+(?:one|1)\s*:",
    r"If\s+blocked(?:,|\s*:)",
    r"Next\s+(?:five|5)[- ]minute\s+step\s*:",
    r"Memory\s+note\s*:",
    r"Inbox\s+highlights\s*:",
    r"Keep\s+the\s+scope\s+small",
)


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


def _canon_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _path_to_phrase(raw: str) -> str:
    base = re.split(r"[\\/]", raw.rstrip("/\\"))[-1]
    base = re.sub(r"\.(?:csv|md|json|txt|ya?ml|xlsx?|py)\b", "", base, flags=re.I)
    words = re.sub(r"[-_]+", " ", base)
    words = re.sub(r"\s+", " ", words).strip()
    return f"the {words}" if words else "the file"


def _clean_inbox_highlights(text: str) -> str:
    pattern = re.compile(
        r"(?is)\b(Inbox\s+highlights\s*:)\s*(.*?)"
        r"(?=\n{2,}|\b(?:Keep\s+the\s+scope\s+small|Memory\s+note\s*:|"
        r"Next\s+(?:five|5)[- ]minute\s+step\s*:|Final\s+note)\b|$)"
    )
    match = pattern.search(text)
    if not match:
        return text
    label, body = match.group(1), match.group(2)
    kept: list[str] = []
    for raw_seg in re.split(r"(?<=[.!?])\s+|\n+", body):
        seg = raw_seg.strip(" \t\r\n-*+-•·–—")
        if not seg:
            continue
        # Strip leading email-style tags and slug prefixes such as "[GitHub]"
        # or "newsletter-2026: ...".
        while True:
            new_seg = re.sub(r"^\[[^\]]{1,40}\]\s*", "", seg)
            if new_seg == seg:
                break
            seg = new_seg
        seg = re.sub(r"^(?:re|fwd?):\s*", "", seg, flags=re.I)
        seg = re.sub(
            r"^[a-z0-9]+(?:[-_][a-z0-9]+)+(?:\s*[:|]\s*|\s+-\s+)",
            "",
            seg,
            flags=re.I,
        )
        seg = re.sub(r"(?<=\w)[-_](?=\w)", " ", seg)
        seg = re.sub(r"\s+", " ", seg).strip()
        if not seg or _PROMO_RE.search(seg):
            continue
        if seg.casefold() in {k.casefold() for k in kept}:
            continue
        kept.append(seg)
    cleaned = " ".join(kept) if kept else "no priority updates"
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return text[: match.start()] + f"{label} {cleaned} " + text[match.end():]


def _fix_blocked_fallback(text: str) -> str:
    pm = re.search(
        r"Priority\s+(?:one|1)\s*:\s*(.+?)(?:\.(?=\s|$)|\n|$)",
        text,
        re.I,
    )
    priority_key = _canon_key(pm.group(1)) if pm else ""
    blocked = re.search(r"\bIf\s+blocked\b", text, re.I)
    if not blocked or not priority_key:
        return text
    start = blocked.start()
    after = text[start + len(blocked.group(0)):]
    end_m = re.search(
        r"\b(?:Next\s+(?:five|5)[- ]minute\s+step|Memory\s+note\s*:|"
        r"Inbox\s+highlights\s*:|Keep\s+the\s+scope\s+small)\b",
        after,
        re.I,
    )
    end = start + len(blocked.group(0)) + (end_m.start() if end_m else len(after))
    block = text[start:end]
    if priority_key in _canon_key(block):
        replacement = (
            "If blocked, log the blocker in the activity log within two minutes."
        )
        return (text[:start].rstrip() + " " + replacement + " " + text[end:].lstrip()).strip()
    return text


def _dedupe_sentences(text: str) -> str:
    chunks = re.split(r"(\n+)", text)
    out: list[str] = []
    for chunk in chunks:
        if not chunk:
            continue
        if chunk.startswith("\n"):
            out.append(chunk)
            continue
        sentences = re.split(r"(?<=[.!?])\s+", chunk.strip())
        kept: list[str] = []
        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            key = _canon_key(sent)
            if not key:
                continue
            duplicate = False
            for prev in kept[-2:]:
                prev_key = _canon_key(prev)
                if key == prev_key:
                    duplicate = True
                    break
                if len(key) >= 24 and (key in prev_key or prev_key in key):
                    duplicate = True
                    break
            if not duplicate:
                kept.append(sent)
        out.append(" ".join(kept))
    return "".join(out)


def _finalize_speech(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    for label in _SECTION_LABELS:
        text = re.sub(r"\s*(" + label + r")", r"\n\n\1", text, count=1, flags=re.I)
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    text = re.sub(r"\n+", "\n\n", text)
    paragraphs: list[str] = []
    for para in text.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        para = re.sub(r"\.{2,}", ".", para)
        para = re.sub(r",\s*(?=[.!?])", "", para)
        para = re.sub(r"\s+([.,!?;:])", r"\1", para)
        para = re.sub(r",\s*,+", ",", para)
        para = re.sub(r"[,;:]\s*[,;:]+", lambda m: m.group(0)[0], para)
        para = re.sub(r"\s+", " ", para).strip()
        para = re.sub(r"^[,\s]+", "", para).rstrip(" ,;:-")
        if not para:
            continue
        if not re.search(r"[.!?]$", para):
            para += "."
        paragraphs.append(para)
    return "\n\n".join(paragraphs).strip()


def format_for_speech(text: str) -> str:
    """Sanitize briefing text into natural, concise TTS-ready speech."""
    if text is None:
        return ""
    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    # Strip markdown/code wrappers and control characters.
    s = re.sub(r"```.*?```", " ", s, flags=re.S)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    s = re.sub(r"\*\*|__|~~", "", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", s)
    s = _EMOJI_RE.sub(" ", s).replace("\ufffd", " ")
    s = re.sub(r"\bdY[`'\"]?\s*", "", s)
    # URLs should not be read as slash-separated paths.
    s = re.sub(r"\b(?:https?://|www\.)\S+", " the link ", s, flags=re.I)
    # Explicit file paths -> natural nouns.
    for pattern, repl in _PATH_PHRASES:
        s = re.sub(pattern, repl, s, flags=re.I)
    # Generic path tokens containing a known directory or file extension.
    path_re = re.compile(
        r"(?<![\w/\\])(?:[A-Za-z0-9_.-]+[\\/])+[A-Za-z0-9_.-]+(?:\.[A-Za-z0-9]+)?"
    )

    def _replace_path(m: re.Match) -> str:
        raw = m.group(0)
        parts = re.split(r"[\\/]", raw)
        first = parts[0].lower()
        has_ext = bool(re.search(r"\.[A-Za-z0-9]{1,8}$", parts[-1]))
        if first in _KNOWN_DIRS or has_ext:
            return _path_to_phrase(raw)
        return raw

    s = path_re.sub(_replace_path, s)
    # Bare filenames.
    s = re.sub(
        r"\b([A-Za-z0-9][A-Za-z0-9_-]*)\.(?:csv|md|json|txt|ya?ml|xlsx?|py)\b",
        lambda m: "the " + re.sub(r"[-_]+", " ", m.group(1)).strip(),
        s,
        flags=re.I,
    )
    # Clean Inbox Highlights before generic symbol/slug normalization.
    s = _clean_inbox_highlights(s)
    # Acronym/track slugs.
    for pattern, repl in _TRACK_PHRASES:
        s = re.sub(pattern, repl, s, flags=re.I)
    s = re.sub(r"\bQA\b", "Q A", s, flags=re.I)
    # Dates -> speakable form.
    def _replace_date(m: re.Match) -> str:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{_MONTHS[mo - 1]} {d}, {y}"
        return m.group(0)

    s = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", _replace_date, s)
    # Protect the phonetic name from hyphen-to-space slug cleanup.
    name_token = "\x00NAME\x00"
    s = re.sub(r"\bAb[-\s]?dre[-\s]?zak\b|\bAbdrezak\b", name_token, s, flags=re.I)
    # Remaining hyphens/underscores in slugs and compounds.
    s = re.sub(r"(?<=\w)[-_](?=\w)", " ", s)
    # Symbols and punctuation that TTS reads awkwardly.
    s = s.replace("->", " to ").replace("=>", " to ")
    s = re.sub(r">=", " at least ", s)
    s = re.sub(r"<=", " at most ", s)
    s = re.sub(r"#\s*1\s+Priority\b", "priority one", s, flags=re.I)
    s = re.sub(r"#\s*(\d+)", r"number \1", s)
    s = re.sub(r"\b([A-Za-z]+)\(s\)", r"\1s", s)
    s = re.sub(r"\(([^()]*)\)", r", \1, ", s)
    s = re.sub(r"[\[\]{}]", " ", s)
    s = s.replace("|", ", ").replace("&", " and ").replace("%", " percent")
    s = s.replace("@", " at ").replace("=", " equals ")
    s = s.replace("•", " ").replace("·", " ").replace("—", ", ").replace("–", ", ")
    s = re.sub(r"[*#]+", " ", s)
    # Slash handling: paths are already gone; handle word pairs.
    s = re.sub(r"\band\s*/\s*or\b", "or", s, flags=re.I)
    s = re.sub(
        r"\bdone\s*/\s*partial\s*/\s*dropped\s*/\s*missed\b",
        "done, partial, dropped, or missed",
        s,
        flags=re.I,
    )
    s = re.sub(
        r"\bdone\s*/\s*partial\s*/\s*missed\b",
        "done, partial, or missed",
        s,
        flags=re.I,
    )
    s = re.sub(r"\bqueue\s*/\s*post\b", "queue and post", s, flags=re.I)
    s = re.sub(r"\bslash\b", " or ", s, flags=re.I)

    def _slash_repl(m: re.Match) -> str:
        token = m.group(0)
        return " or " if (" " in token or "\t" in token) else " and "

    s = re.sub(r"[ \t]*/[ \t]*", _slash_repl, s)
    s = s.replace("\\", " ").replace("/", " and ")
    # Extension strip for any leftovers.
    s = re.sub(r"\.(?:csv|md|json|txt|ya?ml|xlsx?|py)\b", "", s, flags=re.I)
    # Deduplicate repeated fallback blocks and sentences.
    s = _fix_blocked_fallback(s)
    s = _dedupe_sentences(s)
    s = s.replace(name_token, "Ab-dre-zak")
    return _finalize_speech(s)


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

    text = "\n\n".join(strip_markdown(p) for p in parts if p and p.strip())
    text = format_for_speech(text)
    if len(text) > max_chars:
        cut = text[: max_chars - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
        text = format_for_speech(cut)
    return text.strip()


def edge_tts_available() -> bool:
    if importlib.util.find_spec("edge_tts") is not None:
        return True
    return subprocess.run(["bash", "-lc", "command -v edge-tts >/dev/null 2>&1"], check=False).returncode == 0


def synthesize(text: str, output: Path, voice: str) -> tuple[bool, str]:
    try:
        text = format_for_speech(text)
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
