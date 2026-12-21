# Telegram Webhook (Cloudflare Worker, $0/month)

This worker receives Telegram `callback_query` updates (inline button presses), verifies the request, acknowledges the tap immediately, and dispatches a GitHub `repository_dispatch` event to run the state-update workflow.

## What it does

1. Verifies `X-Telegram-Bot-Api-Secret-Token` matches `TELEGRAM_WEBHOOK_SECRET` (returns `401` on mismatch).
2. Accepts only updates from `ALLOWED_TELEGRAM_USER_ID`.
3. For `callback_query` updates: calls `answerCallbackQuery` immediately (fast UX / avoids Telegram retries), best-effort removes inline buttons / marks the message as acted on, then sends `repository_dispatch` (`event_type: telegram_callback`).
4. For voice/audio messages with a `file_id`: acknowledges and dispatches `telegram-voice-handler.yml` with the `file_id`, duration and optional caption. Messages without a `file_id` are rejected locally (never sent to `workflow_dispatch`, avoiding GitHub 422 responses).
5. For plain text messages: greetings/`/start`/`/help` are answered directly in the Worker with no GitHub call; other text commands are routed to `telegram-text-handler.yml` (which has no `file_id` input).

## Cloudflare Worker env vars

Set these as Worker **Secrets/Variables** (never commit them):

- `TELEGRAM_WEBHOOK_SECRET` — random secret string; must match the `secret_token` passed to `setWebhook`.
- `TELEGRAM_BOT_TOKEN` — Telegram bot token (same bot used by `scripts/send_telegram.py`).
- `GITHUB_PAT` — fine-grained GitHub PAT with **Actions: Read and write** (or permission to create repository dispatches) for `real1editor/life-command-automation`.
- `ALLOWED_TELEGRAM_USER_ID` — your numeric Telegram user id (defaults to owner `6103310477`; only this user can trigger actions).
- `GITHUB_REPO` — optional, default `real1editor/life-command-automation`.
- `GITHUB_EVENT_TYPE` — optional, default `telegram_callback`.
- `GITHUB_TOKEN` (or `GH_DISPATCH_TOKEN` / existing `GITHUB_PAT`) — optional for the **exact-05:00-EAT cron backup** (`0 2 * * *` UTC in `wrangler.toml`). The scheduled handler checks whether `morning-command.yml` already ran today (EAT) and dispatches it only if missing. It never sends Telegram messages. Leave unset to disable the backup.
- `MORNING_WORKFLOW_FILE` — optional, default `morning-command.yml`.
- `GITHUB_REF` — optional branch for dispatch, default `master`.

## Deploy (Cloudflare Dashboard, no local secrets)

1. Cloudflare Dashboard -> Workers & Pages -> Create Worker.
2. Paste `webhook/cloudflare-worker.js` as the worker script.
3. Add the env vars/secrets above.
4. Deploy and copy the worker URL (example: `https://life-agent-telegram.<subdomain>.workers.dev`).

## Deploy with Wrangler (includes 05:00 EAT cron backup)

```bash
cd webhook
npx wrangler deploy                 # uses wrangler.toml (triggers.crons = ["0 2 * * *"])
npx wrangler secret put GITHUB_TOKEN   # or GH_DISPATCH_TOKEN; Actions:write on the repo
```

## Set Telegram webhook (one-line curl)

Replace placeholders locally (do **not** commit real values). Run from a shell where the secrets are set as env vars:

```bash
curl -sS -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook" \
  -d "url=${WORKER_URL}" \
  -d "secret_token=${TELEGRAM_WEBHOOK_SECRET}" \
  -d 'allowed_updates=["callback_query","message"]' \
  -d "drop_pending_updates=true"
```

PowerShell equivalent (one line):

```powershell
curl.exe -sS -X POST "https://api.telegram.org/bot$env:TELEGRAM_BOT_TOKEN/setWebhook" -d "url=$env:WORKER_URL" -d "secret_token=$env:TELEGRAM_WEBHOOK_SECRET" -d "allowed_updates=[\"callback_query\",\"message\"]" -d "drop_pending_updates=true"
```

## Verify webhook

```bash
curl -sS "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getWebhookInfo"
```

Expected: `url` points to your Worker and `allowed_updates` includes `callback_query` and `message`.

## Notes / safety

- The worker only dispatches for the allowed Telegram user id.
- Callback data format is `<domain>:<action>:<short_id>` and is validated before dispatch.
- GitHub handler workflow is idempotent and should treat unknown/duplicate IDs safely (no crash).
- Keep PAT scope minimal (single repo, Actions/repository_dispatch only).
