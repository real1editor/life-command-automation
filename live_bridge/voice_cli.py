#!/usr/bin/env python3
"""Gemini Live voice CLI bridge (Phase 6 + 6.5 hardening).

Uses google-genai Live API when available. Without mic/SDK/network, use
--dry-run or --text-prompt to verify tool wiring offline.

Environment:
  GEMINI_API_KEY / GOOGLE_API_KEY - Gemini API key (never printed)
  GEMINI_LIVE_MODEL - default "gemini-live-1" (official current Live model)
  GITHUB_PAT / GITHUB_TOKEN - GitHub token used by github_client tools
  VOICE_ENABLE_WRITES / VOICE_ENABLE_WORKFLOW_DISPATCH - default false
  VOICE_UNLOCK_PHRASE - optional spoken unlock phrase
  VOICE_ALLOWED_WORKFLOWS - optional comma list override
  VOICE_AUDIT_LOG - optional audit log path
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import sys
from typing import Any

try:  # package import
    from .github_client import GitHubClient
    from .policy import status as policy_status, voice_unlock_phrase
    from .tools import TOOL_SCHEMAS, ToolRegistry
except ImportError:  # file/script import
    from github_client import GitHubClient
    from policy import status as policy_status, voice_unlock_phrase
    from tools import TOOL_SCHEMAS, ToolRegistry


def log(msg: str) -> None:
    print(f"[voice-cli] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[voice-cli][WARN] {msg}", file=sys.stderr, flush=True)


def sdk_available() -> bool:
    return importlib.util.find_spec("google.genai") is not None


def registry_from_args(args: argparse.Namespace) -> ToolRegistry:
    phrase = voice_unlock_phrase()
    combined = f"{getattr(args, 'prompt', '')} {getattr(args, 'text_prompt', '')}"
    unlocked = bool(getattr(args, "unlock", False)) or bool(phrase and phrase.lower() in combined.lower())
    return ToolRegistry(GitHubClient(dry_run=args.dry_run), unlocked=unlocked)


def print_policy() -> None:
    log(f"policy={json.dumps(policy_status(), ensure_ascii=False, sort_keys=True)}")


def format_tool_result(name: str, result: dict[str, Any]) -> str:
    payload = json.dumps(result, ensure_ascii=False)
    if len(payload) > 6000:
        payload = payload[:6000] + "...[truncated]"
    return f"TOOL {name}: {payload}"


async def run_text_prompt(args: argparse.Namespace) -> int:
    print_policy()
    registry = registry_from_args(args)
    prompt = args.text_prompt.strip()
    if not prompt:
        warn("--text-prompt is empty")
        return 0
    if prompt.startswith("tool:"):
        try:
            _, name, raw = prompt.split(":", 2)
            tool_args = json.loads(raw) if raw.strip() else {}
        except Exception as e:
            warn(f"Invalid tool prompt: {e}")
            return 0
        out = registry.call(name, tool_args)
    else:
        out = registry.call("get_latest_agent_reports", {})
    print(format_tool_result("offline", out))
    log("text-prompt dry run complete (Gemini Live SDK not contacted).")
    return 0


async def run_live(args: argparse.Namespace) -> int:
    print_policy()
    if not sdk_available():
        warn("google-genai SDK not installed. Install: pip install google-genai. No live session started.")
        return 0
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        warn("GEMINI_API_KEY/GOOGLE_API_KEY not set. No live session started.")
        return 0
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except Exception as e:
        warn(f"Could not import google.genai: {e}")
        return 0

    registry = registry_from_args(args)
    model = os.getenv("GEMINI_LIVE_MODEL", "gemini-live-1")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    try:
        # google-genai >=3 defaults to v1; Live API requires v1beta at client level.
        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        declarations = []
        for t in TOOL_SCHEMAS:
            decl = {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}
            if t["name"] in {"update_state_file", "trigger_github_workflow"}:
                decl["behavior"] = "BLOCKING"
            declarations.append(decl)
        config = {
            "response_modalities": ["AUDIO"],
            "output_audio_transcription": {},
            "tools": [{"function_declarations": declarations}],
        }
        log(f"connecting to Gemini Live model={model} (v1beta)")
        async with client.aio.live.connect(model=model, config=config) as session:
            initial = args.prompt or "Summarize my agent state and ask what I want to do next."
            await session.send_client_content(
                turns={"role": "user", "parts": [{"text": initial}]},
                turn_complete=True,
            )
            async for response in session.receive():
                sc = getattr(response, "server_content", None)
                if sc and getattr(sc, "output_transcription", None):
                    tx = getattr(sc.output_transcription, "text", "")
                    if tx:
                        print(f"Gemini: {tx}", flush=True)

                tool_call = getattr(response, "tool_call", None)
                if tool_call:
                    function_responses = []
                    for fc in getattr(tool_call, "function_calls", []) or []:
                        name = getattr(fc, "name", "")
                        call_args = getattr(fc, "args", {}) or {}
                        result = registry.call(name, dict(call_args))
                        print(format_tool_result(name, result), flush=True)
                        if not result.get("ok") and "locked" in str(result.get("error", "")).lower():
                            print("Voice controls are locked. Repeat the unlock phrase, then retry.", flush=True)
                        function_responses.append(
                            types.FunctionResponse(
                                id=getattr(fc, "id", ""),
                                name=name,
                                response={"result": result},
                            )
                        )
                    if function_responses:
                        await session.send_tool_response(function_responses=function_responses)
    except Exception as e:
        warn(f"Live session error (non-fatal): {type(e).__name__}: {str(e)[:500]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Offline mode using local fixture files")
    ap.add_argument("--text-prompt", default="", help="Offline test prompt; supports tool:<name>:<json>")
    ap.add_argument("--prompt", default="", help="Initial live prompt when SDK/network available")
    ap.add_argument("--unlock", action="store_true", help="Unlock mutating tools for this CLI run (local use only)")
    args = ap.parse_args(argv)
    try:
        if args.dry_run or args.text_prompt:
            return asyncio.run(run_text_prompt(args))
        return asyncio.run(run_live(args))
    except Exception as e:
        warn(f"voice-cli error (non-fatal): {type(e).__name__}: {str(e)[:300]}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
