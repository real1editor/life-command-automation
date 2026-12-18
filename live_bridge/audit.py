#!/usr/bin/env python3
"""Append-only audit log for Gemini Live bridge actions (Phase 6.5).

No secrets or file contents are logged. The default path is
memory/voice-actions.jsonl. Set VOICE_AUDIT_LOG to override for tests.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG = ROOT / "memory/voice-actions.jsonl"

SECRET_PATTERNS = [
    re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
]
SECRET_ENV_KEYS = (
    "GITHUB_PAT",
    "GITHUB_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "BUFFER_API_KEY",
    "IMAP_PASS",
)


def audit_path() -> Path:
    return Path(os.getenv("VOICE_AUDIT_LOG") or DEFAULT_LOG)


def audit_disabled() -> bool:
    return str(os.getenv("VOICE_AUDIT_DISABLED") or "").strip().lower() in {"1", "true", "yes", "on"}


def redact(value: Any, limit: int = 300) -> str:
    s = "" if value is None else str(value)
    for key in SECRET_ENV_KEYS:
        secret = os.getenv(key) or ""
        if len(secret) >= 8:
            s = s.replace(secret, "[REDACTED]")
    for pat in SECRET_PATTERNS:
        s = pat.sub("[REDACTED]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def append_event(event: dict[str, Any]) -> None:
    if audit_disabled():
        return
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **{k: redact(v) for k, v in event.items()},
    }
    path = audit_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except Exception:
        # Auditing must never break the bridge.
        return
