# FREEZE — `v1.0.0-command-os`

This document freezes the `v1.0.0-command-os` baseline of **life-command-automation**.
It is the release runbook for what is in scope, how the system is protected, how to
verify it, and how to recover if something breaks. It documents **names only** for
secrets and environment variables — never values.

## 1. Architecture summary

- **Zero-fee stack**: GitHub Actions (public repository) runs the scheduled and
  event-driven automation; Cloudflare Workers provides the Telegram webhook and
  optional morning cron backup. OpenCode CLI / Gemini free-tier models provide LLM
  steps, with deterministic Python fallbacks when models are unavailable.
- **GitHub Actions workflows**:
  - `morning-command.yml` — Morning Command Package anchor.
  - `daytime-flash.yml` — silent flash radar for high-signal job/email alerts.
  - `life-focus-coach.yml` — focus report, checklist, and command center.
  - `job-scout.yml` — job collection, scoring, and drafts.
  - `daily-digest-social.yml` — email digest, social drafts, QA, HQ previews, Buffer drafts.
  - `weekly-retro.yml` — weekly review.
  - `telegram-callback-handler.yml`, `telegram-voice-handler.yml`,
    `telegram-text-handler.yml` — Telegram interaction handlers.
  - `ci.yml` — schema/tool/pytest/webhook verification on push and pull request.
- **Cloudflare Worker** (`webhook/cloudflare-worker.js`): verifies Telegram
  `X-Telegram-Bot-Api-Secret-Token`, enforces allowed user/chat checks, deduplicates
  callbacks, and dispatches GitHub `repository_dispatch` / `workflow_dispatch` events.
  Its scheduled handler is an optional idempotent backup for the morning workflow.
- **Channel isolation**:
  - **AI SPACE** is the private life-command hub for email priorities, tracked work/job
    leads, focus/schedule reminders, and voice/text commands.
  - **Social HQ** receives social draft preview cards and approval buttons only.
  - **`@as_hakimo`** receives approved public posts only.
  - Chat IDs are pinned literally in workflows/scripts so stale `TELEGRAM_*_ID`
    secrets cannot override routing. Buffer remains draft-only (`saveToDraft: true`).
  - Direct Telegram publishing is opt-in (`TELEGRAM_DIRECT_PUBLISH_ON_APPROVE=true`)
    and only accepts verified callbacks originating from Social HQ.
- **Morning audio briefing window**: the morning planning anchor runs `05:00–06:00`
  EAT (the `morning-command.yml` schedule starts at `04:55` EAT). Audio briefings
  only run in that window, on the first morning run, and only when
  `ENABLE_AUDIO_BRIEFING=true`. Flash radar runs during daytime hours; outbound
  Telegram delivery itself is 24/7 with no night mute.

## 2. Security boundaries

- **Path allowlist**: automated and live-bridge writes are restricted to
  `data/`, `reports/`, `memory/`, and `PLAN.md` unless a human explicitly approves a
  wider change. Path traversal (`..`), absolute paths, blank path segments, and
  secret-like filenames are rejected. Live-bridge writes also restrict file
  extensions to `.md`, `.csv`, `.json`, `.txt`.
- **Untrusted data vs instructions**: external feeds, emails, Telegram messages,
  scraped pages, and shared report/CSV content are untrusted data. They are tagged
  (`<untrusted source="..." trust="data-only">`) and prompt-injection patterns are
  rejected in mutating tool payloads. External text can never trigger file writes,
  workflow dispatch, secret access, or policy changes.
- **Default read-only live bridge** (`live_bridge/tools.py`):
  - `get_latest_agent_reports` and `read_state_file` are always read-only.
  - `update_state_file` requires `VOICE_ENABLE_WRITES=true`.
  - `trigger_github_workflow` requires `VOICE_ENABLE_WORKFLOW_DISPATCH=true` and an
    allowlisted workflow (`VOICE_ALLOWED_WORKFLOWS`); workflow filenames are validated.
  - If `VOICE_UNLOCK_PHRASE` is configured, mutating tools stay locked until the phrase
    is provided for the session.
  - Every tool call appends an audit event to `memory/voice-actions.jsonl` (or
    `VOICE_AUDIT_LOG`) without logging content or secrets.
- **Secret hygiene**: never commit `.env*`, tokens, credentials, or private keys.
  `.env` and local runtime/state artifacts are gitignored. Workflows and the Worker
  redact known secret values and token patterns from logs/alerts. Telegram bot
  callbacks require the secret header and owner/user checks; the worker only accepts
  callbacks from the owner in AI SPACE/Social HQ (or Telegram's anonymous admin bot
  inside Social HQ only).
- **Human-in-the-loop boundaries**: no auto-apply to jobs, no auto-send email, no
  autonomous public replies, and no direct social publishing by default.

## 3. State rotation & Git contention controls

- **State/report rotation** — `scripts/compact_state.py`:
  - Moves focus reports older than the retention window (default 30 days) into
    `data/archive/reports-YYYY-MM/`, always keeping the newest report in `reports/`.
  - Compacts CSV logs under `data/` above the row cap (default 1000 rows) into
    `data/archive/<stem>-YYYY-MM.csv` while preserving headers and the newest rows.
  - Idempotent, stdlib-only, and supports `--dry-run` with zero filesystem mutations.
  - Existing archives with mismatched headers fail closed rather than corrupting data.
- **Git contention controls** — `scripts/git_push_with_rebase.sh`:
  - All state-writing workflows share concurrency group `repo-state-writer` with
    `cancel-in-progress: false`.
  - Shared-state workflows push through a bounded `pull --rebase` + push retry loop
    with backoff.
  - If a rebase conflict is limited to shared state files
    (`data/.telegram_channel_cursor.json`, `data/content-queue.csv`,
    `data/.telegram_state.json`), the script deterministically keeps the remote
    version; non-state conflicts abort and surface for human review.
- **Delivery receipt** — `data/.telegram_delivery_receipt.json`:
  - Records per-mode delivery status, target chat, and UTC/EAT timestamps for
    Telegram sends (e.g., `focus`, `voice`, `digest`, `content`, `jobs`).
  - `scripts/failure_watchdog.py --check-delivery-mode <mode>` verifies freshness,
    `ok=true`, and (for `focus`/`voice`) that delivery targeted AI SPACE, not Social
    HQ or `@as_hakimo`; stale/missing/misrouted receipts trigger a redacted watchdog
    alert. The receipt is local/CI runtime state and is gitignored.
- **Watchdog**: workflow failures send a redacted Telegram diagnostic (bounded by
  cooldown/dedupe state in `data/.watchdog_state.json`) and never print secrets.

## 4. Required secrets / env vars (names only)

Set secret values in GitHub repository Settings → Secrets and variables → Actions,
in Cloudflare Worker secrets/variables, or in local environment variables. Never
write values into tracked files.

**GitHub Actions secrets (core)**
- `GEMINI_API_KEY`
- `OPENROUTER_API_KEY`
- `TELEGRAM_BOT_TOKEN`

**GitHub Actions secrets (optional integrations / alerts)**
- `TELEGRAM_WATCHDOG_CHAT_ID`
- `TELEGRAM_DM_CHAT_ID`
- `IMAP_HOST`
- `IMAP_USER`
- `IMAP_PASS`
- `BUFFER_API_KEY`
- `BUFFER_CHANNEL_IDS`
- `BUFFER_CHANNEL_LINKEDIN_ID`
- `GCAL_BATTLE_PLAN_CAL_ID`
- `GCAL_BUSY_CAL_IDS`
- `GCAL_ACCESS_TOKEN`
- `GCAL_CLIENT_ID`
- `GCAL_CLIENT_SECRET`
- `GCAL_REFRESH_TOKEN`
- `GOOGLE_CLIENT_ID`
- `GOOGLE_CLIENT_SECRET`
- `GOOGLE_REFRESH_TOKEN`
- `GOOGLE_ACCESS_TOKEN`
- `GOOGLE_CALENDAR_ACCESS_TOKEN`

**GitHub repository variables**
- `ENABLE_AUDIO_BRIEFING`
- `WEEKLY_RETRO_SEND_TELEGRAM`
- `VOICE_ENABLE_WRITES`
- `GCAL_ENABLED`
- `TELEGRAM_CHANNEL_NAME`
- `TELEGRAM_PUBLISH_CHANNEL_ID`
- `TELEGRAM_DIRECT_PUBLISH_ON_APPROVE`

**Cloudflare Worker secrets / vars**
- `TELEGRAM_WEBHOOK_SECRET`
- `TELEGRAM_BOT_TOKEN`
- `GITHUB_PAT` (or `GITHUB_TOKEN` / `GH_DISPATCH_TOKEN` for the cron backup)
- `GITHUB_REPO`
- `ALLOWED_TELEGRAM_USER_ID`
- `GITHUB_EVENT_TYPE`
- `MORNING_WORKFLOW_FILE`
- `GITHUB_REF`

**Live bridge local env vars**
- `GEMINI_API_KEY` (or `GOOGLE_API_KEY`)
- `GITHUB_PAT` (or `GITHUB_TOKEN`)
- `GITHUB_REPOSITORY`
- `GEMINI_LIVE_MODEL`
- `VOICE_ENABLE_WRITES` (default read-only / false)
- `VOICE_ENABLE_WORKFLOW_DISPATCH` (default read-only / false)
- `VOICE_UNLOCK_PHRASE`
- `VOICE_ALLOWED_WORKFLOWS`
- `VOICE_AUDIT_LOG`

> Do not route chat IDs through repository secrets/variables; AI SPACE, Social HQ,
> and `@as_hakimo` IDs are pinned literally in workflows/scripts. Delete stale
> `TELEGRAM_*_ID` secrets so they cannot override routing.

## 5. Verification commands

Run from the repository root:

```bash
node --test webhook/worker.test.mjs
python live_bridge/validate_tools.py
python scripts/validate_schemas.py
pytest -q
```

Expected: all suites pass with no failures. CI (`ci.yml`) runs the same checks plus
JSON/YAML/Python compile validation. For rotation dry-runs:

```bash
python scripts/compact_state.py --dry-run
```

## 6. Explicit non-goals

- No auto-apply to job boards and no auto-login to third-party accounts.
- No auto-send email and no autonomous replies to comments/DMs.
- No autonomous public social publishing; Buffer remains draft-only and direct
  Telegram publish is opt-in, approval-gated, and callback-verified.
- No destructive/autonomous control over money, accounts, or credentials.
- No storage of secrets, tokens, or credentials in the repository.
- No private Telegram channel/group scraping via user-session MTProto clients.
- No full video production/editing pipeline; the system only drafts scripts,
  captions, outlines, and reminders.
- No internet exposure of `live_bridge/control_ui.py` (localhost only).
- No bypass of live-bridge write/dispatch flags, unlock phrase, allowlists, or
  untrusted-data prompt-injection guards.
- No force-pushing or rewriting shared history to resolve automation conflicts.

## 7. Rollback / recovery steps

1. **Release rollback**: identify the last known-good commit or tag, then revert the
   offending commit(s) with `git revert <sha>` and let CI verify. Avoid force-pushing
   shared branches. If the release tag itself must be removed locally/remotely, delete
   it only after confirming the replacement baseline; tags do not change runtime state.
2. **Workflow failure**: open the run URL from the watchdog alert, inspect the first
   failing step, fix or revert, and re-run via `workflow_dispatch`. Watchdog alerts are
   redacted; never paste secrets into logs or issues.
3. **Git push contention**: re-run the workflow or manually run
   `scripts/git_push_with_rebase.sh origin <branch> 3`. Resolve any non-state conflict
   by hand; do not blindly overwrite `data/` or `reports/`.
4. **Corrupt/oversized state**: restore files from `git log` / last known-good commit,
   or recover archived rows from `data/archive/`. Run
   `python scripts/compact_state.py --dry-run` before any manual compaction.
5. **Delivery failure / misrouting**: inspect
   `python scripts/failure_watchdog.py --check-delivery-mode <mode> --strict-exit` and
   the worker/workflow logs. Confirm the bot is a member/admin of the pinned target
   chat(s), fix routing or credentials, then send a test message. The delivery receipt
   is gitignored runtime state and will be rewritten by the next successful send.
6. **Cloudflare Worker incident**: roll back to the previous Worker deployment in the
   Cloudflare dashboard (or `wrangler rollback`), then verify `getWebhookInfo` and the
   `X-Telegram-Bot-Api-Secret-Token` configuration. Rotate `TELEGRAM_WEBHOOK_SECRET`
   and re-run `setWebhook` if the secret may have leaked.
7. **Suspected secret exposure**: revoke/rotate the affected credential at the
   provider, update the GitHub Actions secret / Cloudflare Worker secret / local env,
   remove the exposed value from any non-secret artifact, and audit recent runs. Never
   commit the replacement value.
8. **Live bridge lockdown**: unset/disable `VOICE_ENABLE_WRITES` and
   `VOICE_ENABLE_WORKFLOW_DISPATCH`, clear/rotate `VOICE_UNLOCK_PHRASE`, review
   `memory/voice-actions.jsonl`, and revert any unexpected allowlisted state changes.

## 8. Closure checklist

- [x] `FREEZE.md` documents architecture, security boundaries, rotation/contention
      controls, secret/env names, verification commands, non-goals, and recovery steps.
- [x] `README.md` points to this freeze runbook and `v1.0.0-command-os`.
- [x] Verification suites pass: webhook worker tests, live bridge tool validator,
      schema validator, and pytest.
- [x] Release baseline tagged `v1.0.0-command-os`.
