# Gemini Live Voice Bridge (Phase 6)

This package connects a Gemini Live voice session to the shared GitHub repository memory created by Phases 0–5. It is a **bridge**, not a replacement for your GitHub Actions agents.

## Boundary: standard Gemini app vs. this bridge

**Standard Gemini web/mobile app (including Gemini Live on mobile):**
- Does **not** automatically sync to a GitHub repository.
- Does **not** automatically trigger GitHub Actions workflows.
- You can import a GitHub snapshot or paste text into chat, but there is no live repo/tool connection by itself.

**This bridge:**
- Uses the **Gemini Live API** via the `google-genai` SDK.
- Uses **Function Calling** tools implemented in Python.
- Calls the **GitHub REST API** with a fine-grained `GITHUB_PAT` / `GITHUB_TOKEN`.
- Reads `reports/*.md`, `data/*.csv`, and `memory/lessons-learned.md`.
- Updates a strict allowlist (`reports/`, `data/`, `memory/`) with optional SHA conflict checks.
- Dispatches allowlisted workflows via `workflow_dispatch`.

## Architecture

```
[GitHub Actions Agents: Phases 0-5]
  -> reports/focus-*.md
  -> data/*.csv
  -> memory/lessons-learned.md

[You (voice)] <-> [Gemini Live API + google-genai SDK]
                       |
                       v
              [live_bridge/tools.py]
                       |
                       v
        [live_bridge/github_client.py]
                       |
                       v
              [GitHub REST API]
```

## Safety model

- Path allowlist: `reports/`, `data/`, `memory/` only.
- File extensions allowlist: `.md`, `.csv`, `.json`, `.txt`.
- Path traversal rejected (`..`, absolute paths, blank segments).
- `update_state_file()` accepts an explicit `sha` and fails on conflict (optimistic concurrency).
- `workflow_dispatch` accepts only `*.yml`/`*.yaml` file names.
- Tokens are read from env vars and never logged/printed.
- `--dry-run` and `--text-prompt` modes perform no network/live calls.

## Fine-grained GitHub PAT setup (least privilege)

1. GitHub Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens.
2. Resource owner: `real1editor`.
3. Repository access: **Only select repositories** -> `life-command-automation`.
4. Permissions:
   - Contents: Read and write (read reports/CSVs, commit allowlisted updates)
   - Actions: Read and write (workflow_dispatch)
5. Store locally as `GITHUB_PAT` (or `GITHUB_TOKEN`). Do **not** commit it.
6. Optional: set `GITHUB_REPOSITORY=real1editor/life-command-automation`.

## Run

```bash
python -m pip install google-genai
export GEMINI_API_KEY=...        # or GOOGLE_API_KEY
export GITHUB_PAT=...            # fine-grained PAT
export GEMINI_LIVE_MODEL=gemini-live-1

python live_bridge/voice_cli.py --dry-run --text-prompt "summarize my agents"
python live_bridge/voice_cli.py --dry-run --text-prompt 'tool:trigger_github_workflow:{"workflow_file":"job-scout.yml","ref":"master"}'
python live_bridge/voice_cli.py --prompt "What did my agents find today?"
```

PowerShell local env example (run in terminal; do not commit these values):

```powershell
$env:GEMINI_API_KEY = "..."
$env:GITHUB_PAT = "..."
python live_bridge/voice_cli.py --dry-run --text-prompt "summarize my agents"
```

## MCP notes (optional expansion)

An MCP client/server setup can replace the direct Python tool handlers later (e.g., Gemini Live MCP client + GitHub MCP server). Keep the same allowlists, SHA conflict checks, and least-privilege PAT boundaries. Do not grant broad filesystem/repo admin access to a voice session.

## Dry-run offline fixtures

`--dry-run` reads local `reports/`, `data/`, and `memory/` files from this repo and returns mock SHA values. `tools.py` can be imported for unit tests without network access.

## Phase 6.5 safety hardening

The bridge is **read-only by default**. Mutating tools are blocked unless explicitly enabled:

```bash
export VOICE_ENABLE_WRITES=false
export VOICE_ENABLE_WORKFLOW_DISPATCH=false
export VOICE_UNLOCK_PHRASE="unlock agent control"
export VOICE_ALLOWED_WORKFLOWS="life-focus-coach.yml,daily-digest-social.yml,job-scout.yml,weekly-retro.yml"
export VOICE_AUDIT_LOG="memory/voice-actions.jsonl"
```

Rules:

- `get_latest_agent_reports()` and `read_state_file()` are always allowed.
- `update_state_file()` requires `VOICE_ENABLE_WRITES=true`.
- `trigger_github_workflow()` requires `VOICE_ENABLE_WORKFLOW_DISPATCH=true`.
- If `VOICE_UNLOCK_PHRASE` is set, include that phrase in the first CLI prompt or pass `--unlock` for local testing:
  ```bash
  python live_bridge/voice_cli.py --prompt "unlock agent control. summarize my agents"
  python live_bridge/voice_cli.py --dry-run --unlock --text-prompt 'tool:update_state_file:{"path":"memory/notes.md","content":"test","message":"voice test"}'
  ```
- `trigger_github_workflow()` only accepts workflows from `VOICE_ALLOWED_WORKFLOWS`.
- Every tool call is appended to `VOICE_AUDIT_LOG` (`memory/voice-actions.jsonl` by default). Contents and secrets are never logged.

## Command Center

Run:

```bash
python scripts/generate_command_center.py
```

This writes `reports/command-center.md`, a compact briefing from the latest focus report, memory hints, job leads, social queue, activity counts, and recent voice actions. Gemini Live should read this file first:

> “Gemini, read command center and tell me the one thing to do now.”

The morning workflow (`life-focus-coach.yml`) now regenerates this file automatically.

## Verified SDK/API details

Official docs checked during implementation:

- Gemini Live API requires `http_options={"api_version": "v1beta"}` at client level for `google-genai >= 3.0.0`.
- Current model default is `gemini-live-1`.
- Text turns use `send_client_content(turns=..., turn_complete=True)` or `send_realtime_input(text=...)`.
- Tool results use `response.tool_call.function_calls` and `session.send_tool_response(function_responses=[types.FunctionResponse(...)])`.
- Telegram `sendVoice` accepts multipart/form-data uploads (mp3/m4a/ogg), caption max 1024 chars.
- Cloudflare secrets must be set with `wrangler secret put` / dashboard secrets and read via `env`.

## Optional local browser UI

A minimal localhost-only UI is included:

```bash
python live_bridge/control_ui.py --dry-run
python live_bridge/control_ui.py --dry-run --unlock
```

Open `http://127.0.0.1:8765`. It uses the same allowlists, policy flags, and audit log as the voice CLI. Do not expose it to the internet.
