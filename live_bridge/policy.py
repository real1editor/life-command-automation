#!/usr/bin/env python3
"""Voice-control safety policy for the Gemini Live bridge (Phase 6.5).

Default posture is read-only. Mutating tools must be explicitly enabled and,
optionally, unlocked with a spoken phrase detected in the first CLI prompt.
"""
from __future__ import annotations

import os

DEFAULT_ALLOWED_WORKFLOWS = (
    "life-focus-coach.yml",
    "daily-digest-social.yml",
    "job-scout.yml",
    "weekly-retro.yml",
)


def truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def voice_writes_enabled() -> bool:
    return truthy(os.getenv("VOICE_ENABLE_WRITES"))


def voice_workflow_dispatch_enabled() -> bool:
    return truthy(os.getenv("VOICE_ENABLE_WORKFLOW_DISPATCH"))


def voice_unlock_phrase() -> str:
    return (os.getenv("VOICE_UNLOCK_PHRASE") or "").strip()


def allowed_workflows() -> set[str]:
    raw = (os.getenv("VOICE_ALLOWED_WORKFLOWS") or "").strip()
    if not raw:
        return set(DEFAULT_ALLOWED_WORKFLOWS)
    return {item.strip() for item in raw.split(",") if item.strip()}


def status() -> dict[str, object]:
    return {
        "writes_enabled": voice_writes_enabled(),
        "workflow_dispatch_enabled": voice_workflow_dispatch_enabled(),
        "unlock_phrase_required": bool(voice_unlock_phrase()),
        "allowed_workflows": sorted(allowed_workflows()),
    }
