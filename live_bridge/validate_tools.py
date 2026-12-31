#!/usr/bin/env python3
"""Validate Gemini Live tool schemas against the registry handlers."""
from __future__ import annotations

try:
    from .github_client import GitHubClient
    from .tools import TOOL_SCHEMAS, ToolRegistry
except ImportError:
    from github_client import GitHubClient
    from tools import TOOL_SCHEMAS, ToolRegistry

EXPECTED = {
    "get_latest_agent_reports",
    "read_state_file",
    "update_state_file",
    "trigger_github_workflow",
    "parse_telegram_command",
    "execute_dispatch",
    "get_bot_directives",
    "ideas_backlog",
    "read_calendar",
}


def main() -> int:
    names = {t.get("name") for t in TOOL_SCHEMAS}
    assert names == EXPECTED, names
    for t in TOOL_SCHEMAS:
        assert t.get("description"), t
        params = t.get("parameters") or {}
        assert params.get("type") == "object", t
        assert isinstance(params.get("properties"), dict), t
    handlers = ToolRegistry(GitHubClient(dry_run=True)).handlers
    assert set(handlers) == EXPECTED, set(handlers)
    print("TOOL SCHEMA OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
