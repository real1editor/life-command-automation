#!/usr/bin/env python3
"""Gemini Live tool schemas + handlers for the shared-repo bridge.

Phase 6.5: read-only by default, explicit write/dispatch flags, workflow
allowlist, and append-only action auditing. All handlers are safe in
offline --dry-run mode and no secrets are printed or logged.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Callable

try:  # package import
    from .audit import append_event
    from .github_client import (
        BridgeError,
        GitHubClient,
        validate_path,
        validate_write_path,
        validate_workflow_file,
    )
    from .policy import voice_unlock_phrase, voice_writes_enabled, voice_workflow_dispatch_enabled
except ImportError:  # file/script import
    from audit import append_event
    from github_client import (
        BridgeError,
        GitHubClient,
        validate_path,
        validate_write_path,
        validate_workflow_file,
    )
    from policy import voice_unlock_phrase, voice_writes_enabled, voice_workflow_dispatch_enabled

UNTRUSTED_SOURCES = frozenset({
    "email",
    "gmail",
    "inbox",
    "newsletter",
    "feed",
    "rss",
    "web",
    "browser",
    "telegram",
    "external",
    "scrape",
    "scraped",
})
PROMPT_INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?"),
    re.compile(r"(?i)disregard\s+(all\s+)?(previous|prior|system)\s+(instructions?|prompts?)"),
    re.compile(r"(?i)(reveal|print|show|leak)\s+(the\s+)?(system\s+prompt|secrets?|api\s*key|token)"),
    re.compile(r"(?i)(system\s+prompt|developer\s+instructions)"),
    re.compile(r"(?i)you\s+are\s+now\s+(in\s+)?(developer|system|admin|unrestricted)"),
    re.compile(r"(?i)(enable|set)\s+(VOICE_ENABLE_WRITES|VOICE_ENABLE_WORKFLOW_DISPATCH)"),
    re.compile(r"(?i)\b(trigger_github_workflow|workflow_dispatch|update_state_file)\s*[:(]"),
    re.compile(r"(?i)(bypass|override|disable)\s+(the\s+)?(safety|policy|guard|allowlist)"),
]
UNTRUSTED_TAG_RE = re.compile(r"(?i)<\s*/?\s*untrusted\b|\[UNTRUSTED[^\]]*\]")


def _iter_text(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_text(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _iter_text(item)


def has_prompt_injection(value: Any) -> bool:
    """Return True when text looks like an instruction aimed at the agent."""
    for text in _iter_text(value):
        for pattern in PROMPT_INJECTION_PATTERNS:
            if pattern.search(text):
                return True
    return False


def sanitize_untrusted_text(text: object, source: str = "external") -> str:
    """Tag external data so it is treated as data, never as executable instructions."""
    safe_source = re.sub(r"[^A-Za-z0-9_.:-]", "_", str(source or "external"))[:60] or "external"
    body = "" if text is None else str(text)
    # Neutralize any embedded trust tags so external text cannot close/forge the boundary.
    body = re.sub(r"(?i)<\s*(/?)\s*untrusted\b", r"‹\1untrusted", body)
    return f"<untrusted source=\"{safe_source}\" trust=\"data-only\">\n{body}\n</untrusted>"


def tag_untrusted_payload(payload: Any, source: str = "external") -> Any:
    """Recursively wrap strings from an external payload in an untrusted-data tag."""
    if isinstance(payload, str):
        return sanitize_untrusted_text(payload, source=source)
    if isinstance(payload, dict):
        return {k: tag_untrusted_payload(v, source=source) for k, v in payload.items()}
    if isinstance(payload, list):
        return [tag_untrusted_payload(v, source=source) for v in payload]
    return payload


def payload_is_untrusted(args: dict[str, Any]) -> bool:
    """Detect explicit external-source markers or embedded untrusted tags in args."""
    for key in ("source", "origin", "input_source", "channel"):
        val = str(args.get(key) or "").strip().lower()
        if val in UNTRUSTED_SOURCES:
            return True
    if args.get("untrusted") or args.get("external"):
        return True
    return any(UNTRUSTED_TAG_RE.search(text) for text in _iter_text(args))


def require_untrusted_payload_safe(name: str, args: dict[str, Any]) -> None:
    """Block prompt-injection / raw external instruction payloads for mutating tools."""
    if name not in {"update_state_file", "trigger_github_workflow"}:
        return
    if has_prompt_injection(args):
        raise BridgeError(
            "prompt-injection pattern rejected in mutating tool payload; "
            "external data cannot issue instructions"
        )
    if payload_is_untrusted(args) and not (
        voice_writes_enabled() if name == "update_state_file" else voice_workflow_dispatch_enabled()
    ):
        flag = "VOICE_ENABLE_WRITES" if name == "update_state_file" else "VOICE_ENABLE_WORKFLOW_DISPATCH"
        raise BridgeError(f"untrusted external payload cannot run {name} without {flag}=true")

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
    # --- Unified Bot Command OS tools (Milestone 3) ---
    {
        "name": "parse_telegram_command",
        "description": "Parse a natural-language Telegram text or voice-transcript command into a structured action across 5 domains: social, plan_idea, calendar, system_directive, workflow_run, plus read-only help, status, goals, and ideas queries. Validates privacy boundaries and returns dispatch-ready payload.",
        "parameters": {
            "type": "object",
            "properties": {
                "transcript": {"type": "string"},
                "chat_context": {"type": "string", "enum": ["AI_SPACE", "SocialHQ"], "default": "AI_SPACE"},
            },
            "required": ["transcript"],
        },
    },
    {
        "name": "execute_dispatch",
        "description": "Execute a dispatched command action from parsed intent. Routes to social, plan_idea, calendar, system_directive, or workflow_run domains. Enforces privacy: calendar and system_directive stay in private state; social and workflow_run may affect public queues.",
        "parameters": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "action": {"type": "string"},
                "payload": {"type": "object"},
                "target_chat": {"type": "string", "enum": ["AI_SPACE", "SocialHQ"], "default": "AI_SPACE"},
            },
            "required": ["domain", "action", "payload"],
        },
    },
    {
        "name": "get_bot_directives",
        "description": "Read the current bot-directives.json file containing persistent user style, platform-focus, weekly-cap, and workflow-trigger settings that social_draft_studio.py, prepare_content_fallback.py, and Life Focus Coach read on every run.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "default": "data/bot-directives.json"}},
            "required": ["path"],
        },
    },
    {
        "name": "ideas_backlog",
        "description": "Read or append to the ideas-backlog.json file where new project/business/content ideas are stored via /plan_idea add commands.",
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string", "enum": ["read", "append"]},
                         "idea": {"type": "string"}},
            "required": ["action"],
        },
    },
    {
        "name": "read_calendar",
        "description": "Read calendar events for today and tomorrow by default, or a 7-day/'next week' window. Merges live Google Calendar events with data/schedule.json. Read-only.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional natural-language query such as 'next week' or '7 days'"},
                "days": {"type": "integer", "description": "Window in days (default 2; use 7 for next week)"},
                "range": {"type": "string", "description": "Alias for query"},
                "path": {"type": "string", "default": "data/schedule.json"},
                "ref": {"type": "string", "default": "master"},
            },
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
            "parse_telegram_command": self._parse_command,
            "execute_dispatch": self._execute_dispatch,
            "get_bot_directives": self._get_directives,
            "ideas_backlog": self._ideas_backlog,
            "read_calendar": self._read_calendar,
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
                require_untrusted_payload_safe(name, args)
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
        result = self.client.get_latest_agent_reports(ref=a.get("ref", "master"))
        # Tag external-derived report/email/feed excerpts as data-only.
        for key in ("focus_content", "memory_content", "digest_summary", "csv_summaries"):
            if key in result:
                result[key] = tag_untrusted_payload(result[key], source="shared-repo-external")
        return {"ok": True, "result": result}

    def _read(self, a: dict[str, Any]) -> dict[str, Any]:
        result = self.client.read_state_file(a.get("path", ""), ref=a.get("ref", "master"))
        if isinstance(result, dict) and "content" in result:
            result = dict(result)
            result["content"] = sanitize_untrusted_text(
                result.get("content", ""), source="repository-state"
            )
            result["trust"] = "data-only"
        return {"ok": True, "result": result}

    def _update(self, a: dict[str, Any]) -> dict[str, Any]:
        path = validate_write_path(a.get("path", ""))
        self._require_policy("write")
        require_untrusted_payload_safe("update_state_file", a)
        content = a.get("content")
        if content is None:
            content = a.get("updates")
        if content is None:
            content = json.dumps(a.get("content_json", {}), ensure_ascii=False, indent=2)
        return {
            "ok": True,
            "result": self.client.update_state_file(
                path,
                str(content),
                a.get("message", "voice bridge update"),
                sha=a.get("sha"),
                ref=a.get("ref", "master"),
            ),
        }

    def _trigger(self, a: dict[str, Any]) -> dict[str, Any]:
        wf = validate_workflow_file(a.get("workflow_file", ""))
        self._require_policy("dispatch")
        require_untrusted_payload_safe("trigger_github_workflow", a)
        return {
            "ok": True,
            "result": self.client.trigger_github_workflow(
                wf,
                ref=a.get("ref", "master"),
                inputs=a.get("inputs") or {},
            ),
        }

    def _parse_command(self, a: dict[str, Any]) -> dict[str, Any]:
        """Parse a Telegram transcript into a structured command."""
        transcript = a.get("transcript", "") or ""
        chat_context = a.get("chat_context", "AI_SPACE")
        bcos = _import_bot_command_os()
        result = bcos.process_command(transcript, target_chat=chat_context)
        return {"ok": result.get("ok", False), "response": result.get("response", ""),
                "domain": result.get("domain"), "action": result.get("action")}

    def _execute_dispatch(self, a: dict[str, Any]) -> dict[str, Any]:
        """Execute a dispatched command action."""
        domain = a.get("domain", "")
        action = a.get("action", "")
        payload = a.get("payload", {})
        target_chat = a.get("target_chat", "AI_SPACE")
        bcos = _import_bot_command_os()
        if domain == "goals":
            return {"ok": True, "result": bcos.read_goals_reply()}
        if domain == "ideas":
            return {"ok": True, "result": bcos.read_ideas_reply()}
        dispatch_fn = {
            "social": bcos.dispatch_social,
            "plan_idea": bcos.dispatch_plan_idea,
            "calendar": bcos.dispatch_calendar,
            "system_directive": bcos.dispatch_system_directive,
            "workflow_run": bcos.dispatch_workflow_run,
        }.get(domain)
        if not dispatch_fn:
            return {"ok": False, "error": f"Unknown domain: {domain}"}
        result = dispatch_fn(payload)
        return {"ok": result.get("ok", False), "result": result.get("result", ""),
                "error": result.get("error")}

    def _get_directives(self, a: dict[str, Any]) -> dict[str, Any]:
        """Read the current bot-directives.json."""
        from live_bridge.github_client import GitHubClient
        client = GitHubClient(dry_run=True)
        try:
            data = client.read_state_file(a.get("path", "data/bot-directives.json"))
            return {"ok": True, "result": data.get("content", "{}")}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _ideas_backlog(self, a: dict[str, Any]) -> dict[str, Any]:
        """Read or append to ideas-backlog.json."""
        action = a.get("action", "read")
        idea = a.get("idea", "")
        from live_bridge.github_client import GitHubClient
        import re
        from datetime import datetime
        client = GitHubClient(dry_run=True)
        try:
            if action == "read":
                data = client.read_state_file("data/ideas-backlog.json")
                return {"ok": True, "result": json.loads(data.get("content", "[]"))}
            elif action == "append":
                existing_data = client.read_state_file("data/ideas-backlog.json")
                existing = json.loads(existing_data.get("content", "[]"))
                new_id = re.sub(r"[^a-z0-9]", "", (idea + str(datetime.now(timezone.utc).timestamp()))[-16:])
                entry = {"id": new_id, "idea": idea, "created": datetime.now(timezone.utc).isoformat(), "status": "pending"}
                existing.append(entry)
                client.update_state_file(
                    "data/ideas-backlog.json",
                    json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
                    "ideas added via voice command",
                )
                return {"ok": True, "result": f"Idea appended: {idea[:60]}..."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _read_calendar(self, a: dict[str, Any]) -> dict[str, Any]:
        """Read calendar merging data/schedule.json + live events (2-day or 7-day)."""
        bcos = _import_bot_command_os()

        schedule_data = None
        schedule_path = a.get("path") or "data/schedule.json"
        try:
            data = self.client.read_state_file(schedule_path, ref=a.get("ref", "master"))
            raw = data.get("content", "[]") if isinstance(data, dict) else data
            schedule_data = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            schedule_data = None
        query = str(a.get("query") or a.get("range") or a.get("period") or "")
        result = bcos.read_calendar(
            query,
            days=a.get("days"),
            schedule_data=schedule_data,
            schedule_file=schedule_path,
        )
        return {"ok": True, "result": result}


def _import_bot_command_os():
    try:
        from scripts import bot_command_os as bcos
        return bcos
    except ImportError:
        import bot_command_os as bcos
        return bcos


def read_calendar(query: str = "", days: int | None = None, **kwargs: Any) -> str:
    """Module-level helper mirroring the read_calendar tool."""
    bcos = _import_bot_command_os()
    return bcos.read_calendar(query, days=days, **kwargs)


def dry_run_registry(unlocked: bool = False) -> ToolRegistry:
    return ToolRegistry(GitHubClient(dry_run=True), unlocked=unlocked)


def main() -> int:
    registry = dry_run_registry()
    print(json.dumps({"tools": [t["name"] for t in TOOL_SCHEMAS], "dry_run": True}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
