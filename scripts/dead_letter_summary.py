#!/usr/bin/env python3
"""Dead-letter summary (Milestone 4).

Reads data/publish-ledger.jsonl and prints a summary of the non-success
outcomes (skip / block) so per-channel/per-step failures are isolated into a
summary instead of failing the workflow after Telegram cards were sent.

Always exits 0: a dead-letter report is data, not a job failure.
"""
from __future__ import annotations

import sys


def build_summary() -> str:
    try:
        import publish_ledger as pl
    except ImportError:
        from scripts import publish_ledger as pl

    entries = pl.read_ledger()
    summary = pl.summarize_ledger()
    lines: list[str] = []
    lines.append(
        f"[dead-letter] total={summary.get('total', 0)} "
        f"publish={summary.get('by_type', {}).get(pl.PUBLISH, 0)} "
        f"skip={summary.get('by_type', {}).get(pl.SKIP, 0)} "
        f"block={summary.get('by_type', {}).get(pl.BLOCK, 0)} "
        f"command={summary.get('by_type', {}).get(pl.COMMAND, 0)}"
    )
    for entry in entries:
        kind = str(entry.get("type") or "unknown")
        if kind not in {pl.SKIP, pl.BLOCK}:
            continue
        subject = str(entry.get("subject") or "")
        status = str(entry.get("status") or "")
        detail = str(entry.get("detail") or "")
        lines.append(f"[dead-letter] {kind} status={status} subject={subject} detail={detail}")
    return "\n".join(lines)


def main() -> int:
    try:
        text = build_summary()
        if text:
            print(text)
    except Exception as e:  # never fail the workflow on a ledger read issue
        print(f"[dead-letter] ledger summary unavailable: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
