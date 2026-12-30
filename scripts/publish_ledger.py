#!/usr/bin/env python3
"""Closed-loop publish ledger (Milestone 4).

Appends structured outcome records to ``data/publish-ledger.jsonl``:
  - ``publish``  : a post/delivery was created/sent successfully
  - ``skip``     : an item was intentionally not dispatched (dedupe, cap, empty)
  - ``block``    : a dispatch was refused/blocked (safety gate, API failure, routing guard)
  - ``command``  : a bot command OS command was parsed/dispatched/rejected

Every record is one JSON object per line (JSONL) with a stable schema:

  {"ts": <iso-8601 UTC>, "type": <publish|skip|block|command>,
   "source": <module that recorded it>, "subject": <id>, "status": <ok|error|skipped|blocked>, "detail": <optional>}

The ledger is append-only and never overwrites existing Buffer drafts/state.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_default_ledger = ROOT / "data" / "publish-ledger.jsonl"
# data/publish-ledger.jsonl by default; PUBLISH_LEDGER_FILE overrides (tests).
LEDGER_FILE = Path(os.getenv("PUBLISH_LEDGER_FILE") or _default_ledger)

# Alias for callers that prefer the explicit name.
PUBLISH_LEDGER_FILE = LEDGER_FILE

# Outcome kinds
PUBLISH = "publish"
SKIP = "skip"
BLOCK = "block"
COMMAND = "command"

# Status values
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_SKIPPED = "skipped"
STATUS_BLOCKED = "blocked"


def ledger_path() -> Path:
    """Return the ledger file path (PUBLISH_LEDGER_FILE override or default)."""
    override = os.getenv("PUBLISH_LEDGER_FILE")
    if override:
        return Path(override)
    return _default_ledger


def record_outcome(kind: str, source: str, subject: str, status: str, detail: str | None = None, **extra) -> dict:
    """Append one structured outcome record to the ledger."""
    entry: dict = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "type": kind,
        "source": source,
        "subject": subject,
        "status": status,
        "detail": detail,
    }
    for key, value in extra.items():
        entry[key] = value
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def record_publish(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(PUBLISH, source, subject, STATUS_OK, detail, **extra)


def record_skip(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(SKIP, source, subject, STATUS_SKIPPED, detail, **extra)


def record_block(subject: str, detail: str | None = None, source: str = "publish_buffer", **extra) -> dict:
    return record_outcome(BLOCK, source, subject, STATUS_BLOCKED, detail, **extra)


def record_command(subject: str, status: str = STATUS_OK, detail: str | None = None, source: str = "bot_command_os", **extra) -> dict:
    return record_outcome(COMMAND, source, subject, status, detail, **extra)


def read_ledger() -> list[dict]:
    """Read all ledger records (missing file -> empty list)."""
    path = ledger_path()
    if not path.exists():
        return []
    entries: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def summarize_ledger() -> dict:
    """Return counts per type/status for the dead-letter summary."""
    summary: dict = {"total": 0, "by_type": {}, "by_status": {}}
    for entry in read_ledger():
        summary["total"] += 1
        t = str(entry.get("type") or "unknown")
        s = str(entry.get("status") or "unknown")
        summary["by_type"][t] = summary["by_type"].get(t, 0) + 1
        summary["by_status"][s] = summary["by_status"].get(s, 0) + 1
    return summary
