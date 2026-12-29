#!/usr/bin/env python3
"""Gemini Live tool schemas + handlers for the shared-repo bridge.

Phase 6.5: read-only by default, explicit write/dispatch flags, workflow
allowlist, and append-only action auditing. All handlers are safe in
offline --dry-run mode and no secrets are printed or logged.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable

try:  # package import
    from .audit import append_event
    from .github_client import BridgeError, GitHubClient
    from .policy import voice_unlock_phrase, voice_writes_enabled, voice_workflow_dispatch_enabled
except ImportError:  # file/script import
    from audit import append_event
    from github_client import BridgeError, GitHubClient
    from policy import voice_unlock_phrase, voice_writes_enabled, voice_workflow_dispatch_enabled

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_latest_agent_reports",
        "description": "Read the latest focus report, weekly memory, and compact CSV status summaries from the shared GitHub repo. Read-only.",
        "parameters": {"type": "object", "properties": {"ref": {"type": "string", "default": "master"}}},
    },
    {
        "name": "read_state_file",
        "description": "Read an allowlisted file under reports/, data/, or memory/. Read-only.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "ref": {"type": "string", "default": "master"}},
            "required": ["path"],
        },
    },
    {
        "name": "update_state_file",
        "description": "Update an allowlisted state file. Disabled unless write mode is enabled and any configured unlock phrase was spoken.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "updates": {"type": "string", "description": "Alias for content"},
                "message": {"type": "string"},
                "sha": {"type": "string"},
                "ref": {"type": "string", "default": "master"},
            },
            "required": ["path", "content", "message"],
        },
    },
    {
        "name": "trigger_github_workflow",
        "description": "Dispatch a workflow from the voice allowlist. Disabled unless dispatch mode is enabled and any configured unlock phrase was spoken.",
        "parameters": {
            "type": "object",
            "properties": {
                "workflow_file": {"type": "string"},
                "ref": {"type": "string", "default": "master"},
                "inputs": {"type": "object"},
            },
            "required": ["workflow_file"],
        },
    },
]


class ToolRegistry:
    def __init__(self, client: GitHubClient, unlocked: bool = False):
        self.client = client
        self.unlocked = unlocked
        self.handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "get_latest_agent_reports": self._reports,
            "read_state_file": self._read,
            "update_state_file": self._update,
            "trigger_github_workflow": self._trigger,
        }

    def call(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        started = datetime.now(timezone.utc)
        out: dict[str, Any]
        handler = self.handlers.get(name)
        if not handler:
            out = {"ok": False, "error": f"unknown tool: {name}"}
        else:
            try:
                out = handler(args)
            except BridgeError as e:
                out = {"ok": False, "error": str(e)}
            except Exception as e:
                out = {"ok": False, "error": f"unexpected error: {type(e).__name__}: {str(e)[:300]}"}
        self._audit(name, args, out, started)
        return out

    def _require_policy(self, kind: str) -> None:
        phrase = voice_unlock_phrase()
        if kind == "write" and not voice_writes_enabled():
            raise BridgeError("voice writes disabled; set VOICE_ENABLE_WRITES=true")
        if kind == "dispatch" and not voice_workflow_dispatch_enabled():
            raise BridgeError("voice workflow dispatch disabled; set VOICE_ENABLE_WORKFLOW_DISPATCH=true")
        if phrase and not self.unlocked:
            raise BridgeError("voice controls locked; include the unlock phrase in the first command")

    def _audit(self, name: str, args: dict[str, Any], out: dict[str, Any], started: datetime) -> None:
        result = out.get("result") if isinstance(out.get("result"), dict) else {}
        safe_args = {k: v for k, v in args.items() if k not in {"content", "content_json", "updates", "inputs"}}
        target = safe_args.get("path") or safe_args.get("workflow_file") or ""
        event = {
            "tool": name,
            "mode": "dry-run" if getattr(self.client, "dry_run", False) else "live",
            "ok": bool(out.get("ok")),
            "error": out.get("error", ""),
            "target": target,
            "ref": safe_args.get("ref", ""),
            "message": safe_args.get("message", ""),
            "sha_before": safe_args.get("sha", ""),
            "sha_after": result.get("sha", "") if isinstance(result, dict) else "",
            "inputs_keys": sorted((args.get("inputs") or {}).keys()) if isinstance(args.get("inputs"), dict) else [],
            "duration_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
        }
        append_event(event)

    def _reports(self, a: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "result": self.client.get_latest_agent_reports(ref=a.get("ref", "master"))}

    def _read(self, a: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "result": self.client.read_state_file(a.get("path", ""), ref=a.get("ref", "master"))}

    def _update(self, a: dict[str, Any]) -> dict[str, Any]:
        self._require_policy("write")
        content = a.get("content")
        if content is None:
            content = a.get("updates")
        if content is None:
            content = json.dumps(a.get("content_json", {}), ensure_ascii=False, indent=2)
        return {
            "ok": True,
            "result": self.client.update_state_file(
                a.get("path", ""),
                str(content),
                a.get("message", "voice bridge update"),
                sha=a.get("sha"),
                ref=a.get("ref", "master"),
            ),
        }

    def _trigger(self, a: dict[str, Any]) -> dict[str, Any]:
        self._require_policy("dispatch")
        return {
            "ok": True,
            "result": self.client.trigger_github_workflow(
                a.get("workflow_file", ""),
                ref=a.get("ref", "master"),
                inputs=a.get("inputs") or {},
            ),
        }


def dry_run_registry(unlocked: bool = False) -> ToolRegistry:
    return ToolRegistry(GitHubClient(dry_run=True), unlocked=unlocked)


def main() -> int:
    registry = dry_run_registry()
    print(json.dumps({"tools": [t["name"] for t in TOOL_SCHEMAS], "dry_run": True}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
