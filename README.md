# Zero-Cost Life Command + Multi-Agent Automation (OpenCode + GitHub Actions)

A **$0/month, cloud-native, headless** automation system that runs on **GitHub Actions** (public repo) using **OpenCode CLI (`opencode run`) + Gemini API (free tier)**. It keeps working when your PC is off.

It combines:
- **Life Commander (ADHD focus coach / planner / mentor)** - audits goals vs reality, finds strengths/weaknesses, sends a small checklist to Telegram.
- **Multi-track job scouting** (5 independent skill tracks) - collects job posts, scores fit, drafts cover letters for high matches, alerts you on Telegram for manual submission.
- **Email/task digest** - pulls priority emails (IMAP labels) into an ADHD-friendly action digest.
- **Social content pipeline** - turns queue items into platform-native drafts, QA-checked, posts to Telegram and queues LinkedIn/IG/etc via Buffer (free tier).

> Safety: **No auto-apply / no auto-login to job boards.** The system stops at draft + alert + tracker update. You review and submit manually.

## Release baseline

This repository is frozen at `v1.0.0-command-os`. See [FREEZE.md](FREEZE.md) for the baseline runbook: architecture, security boundaries, state rotation and Git contention controls, required secret/env var names, verification commands, explicit non-goals, and rollback/recovery steps.

## Architecture

```text
                 (GitHub Actions cron / workflow_dispatch)
                                  |
                      +-----------+-----------+
                      |                       |
             life-focus-coach.yml     job-scout.yml / daily-digest-social.yml
                      |                       |
                      +-----------+-----------+
                                  |
                         OpenCode CLI (`opencode run`)
                                  |
                        @life-commander (primary)
                                  |
                     delegates when needed to @orchestrator
                                  |
          +-----------+-----------+-----------+-----------+
          |           |           |           |           |
   @scorer-worker @proposal   @content    @qa-reviewer  scripts/*
                   -worker     -worker     (read-only)   (Telegram/Buffer/IMAP)
          \___________|___________|___________|___________/
                                  |
                        State (Git-tracked, auditable)
                 data/*.csv  data/daily_emails.json  reports/*.md
                                  |
                 Telegram alerts/digests + Buffer queue (optional)
```

## 5 Skill Tracks (independent)
Each track has its own profile and is handled separately (no cross-track claim leakage):
- `profiles/fullstack-web.md`
- `profiles/ai-ml-data.md`
- `profiles/video-editing.md`
- `profiles/qa-testing.md`
- `profiles/general-gigs.md`

`BRAND_VOICE.md` defines the common tone and content rules.

## Agents (OpenCode)
- `.opencode/agents/life-commander.md` (**primary**) - mentor/planner/focus coach; audits life/work; ADHD checklist; can delegate.
- `.opencode/agents/orchestrator.md` (subagent) - runs job/content/email pipelines, delegates to workers.
- `.opencode/agents/scorer-worker.md` (subagent) - scores jobs 1-10 vs track profile.
- `.opencode/agents/proposal-worker.md` (subagent) - drafts 150-200 word cover letter for score >= 7.
- `.opencode/agents/content-worker.md` (subagent) - creates LinkedIn/IG-TikTok/Telegram drafts.
- `.opencode/agents/qa-reviewer.md` (subagent, read-only) - blocks hallucinations, checks word limits.

## What runs automatically (when configured)
| Workflow | Schedule (UTC) | EAT local | What it does |
|---|---|---|---|
| `morning-command.yml` | `55 1 * * *` | 04:55 -> 05:00-06:00 | Morning Command Package: battle plan, carryover, overnight job/Gmail triage, approval cards, platform radar, idempotent per EAT date |
| `daytime-flash.yml` | `30 4,6,8,10,12,14,16 * * *` | 07:30-19:30 | Silent Flash Radar: only score>=8 job or urgent Gmail, `disable_notification: true` |
| `life-focus-coach.yml` | `7 5,11,16 * * *` | 08:07-19:07 | Fetch inputs, build focus report, LLM check-in, Telegram checklist, commit `data/` + `reports/` |
| `job-scout.yml` | `17 4,7,10,13,16 * * *` | 07:17-19:17 | Fetch feeds/emails, score New jobs, draft >=7, silent flash alerts, commit |
| `daily-digest-social.yml` | `23 6,15 * * *` | 09:23, 18:23 | Email digest + process Pending content, QA, HQ preview, Buffer draft-only, commit |

**Delivery windows (EAT):** Morning command briefing window `05:00-06:00` remains the daily planning anchor (audio briefings only run then, on the first morning run, `ENABLE_AUDIO_BRIEFING=true`). Flash radar runs `06:00-20:00`. Outbound Telegram sends (`send_telegram.py` and `handle_telegram_callback.py`) deliver 24/7 — there is no `20:00-05:00` night mute — so AI SPACE digests/job leads/check-ins, Social HQ preview cards, Buffer draft queueing, and approved `@as_hakimo` publishes go out immediately at any hour.
**Configs:** `data/job-sources.example.json` & `data/social-channels.example.json` are public schemas; local `data/job-sources.json` / `data/social-channels.json` stay gitignored with example fallback in CI. `data/horizons.json` is the public-safe life-goal brain.
**Track 3 (optional Google Calendar time-blocks):** set repo variable `GCAL_ENABLED=true` plus secrets `GCAL_BATTLE_PLAN_CAL_ID` and `GCAL_ACCESS_TOKEN` (or `GCAL_CLIENT_ID`/`GCAL_CLIENT_SECRET`/`GCAL_REFRESH_TOKEN`; generic `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`/`GOOGLE_REFRESH_TOKEN` are also accepted), optionally `GCAL_BUSY_CAL_IDS` (comma-separated calendar ids for free/busy; default `primary`). Locally, `scripts/sync_calendar_blocks.py` loads unset values from repo-root `.env`. The `morning-command` workflow runs `scripts/sync_calendar_blocks.py` after the morning build, and `/calendar` in Telegram (voice/text handler) queries live events from the dedicated `Life Command — Battle Plan` calendar when `GCAL_ENABLED=true`. It only writes to the dedicated calendar, is idempotent per EAT date (keyed by `privateExtendedProperty`: `source=life-command-automation`, `plan_date`, `slot_key`), avoids busy intervals with a 15-minute collision shift, and skips slots marked snoozed/skipped in focus state.
**Batch 3 safety:** Tier-1 public Telegram channels fetch in bounded rotating batches (12/run). Tier-2 platforms (logins/anti-bot) are manual-check links only. Gmail triage buckets `MONEY_CLIENT`, `INTERVIEW_INVITE`, `LEARNING_GRANT`, `NOISE_DROP` (noise dropped before alerting). `low_roi_optional` sites never crowd out high-skill leads. Never auto-apply, never auto-send email, never auto-publish social.
**Public content privacy wall + full formats:** `social_draft_studio.py` and `prepare_content_fallback.py` never read `data/daily_emails.json`, `data/job-tracker.csv`, activity logs, reports, calendars, or other personal state. Public social ideas are grounded strictly in external public tech feeds/docs (`sources.niche_feeds`, `sources.release_feeds`, `sources.doc_feeds`). HQ preview cards cover Telegram (for `@as_hakimo` approval publishing), TikTok, Instagram, YouTube Shorts (hook + outline), and YouTube Long-Form (hook + outline), with approval buttons. `LinkedIn Draft` is still generated in `data/content-queue.csv` for Buffer (LinkedIn/X/Threads, draft-only `saveToDraft: true`) but is omitted from HQ preview cards.
**Routing:** AI SPACE (`-1005632504727` / `TELEGRAM_CHAT_ID`) is the private life-command hub for email priorities, tracked work/job leads, and schedule/focus reminders. Social HQ (`-1005664780089` / `TELEGRAM_HQ_CHAT_ID`) receives draft preview cards only. `@as_hakimo` (`-1006031780707` / `TELEGRAM_CHANNEL_ID`) receives approved public posts only. These IDs are pinned literally in workflows and scripts; do not route them through repository secrets/variables (delete stale `TELEGRAM_*_ID` secrets so they cannot override routing). Buffer is strictly draft-only (`saveToDraft: true`).
**Optional direct Telegram social publish:** default off. Set repo variable `TELEGRAM_DIRECT_PUBLISH_ON_APPROVE=true` to allow an explicit Approve tap originating in `TELEGRAM_HQ_CHAT_ID` to publish that social draft's `Telegram Text` to `TELEGRAM_CHANNEL_ID` (`@as_hakimo`). HQ social previews go only to `TELEGRAM_HQ_CHAT_ID` (deterministic workflow step, no fallback to AI SPACE or My Life & Agent HQ; never `TELEGRAM_CHANNEL_ID`). Only verified `repository_dispatch` callbacks can trigger it; manual `workflow_dispatch` debug payloads never auto-publish. Approvals from any other chat are ignored for publishing. Buffer remains strictly draft-only.

You can also run any workflow manually via **Actions -> workflow -> Run workflow** (`workflow_dispatch`).

## Free-tier limits / reality (important)
- **GitHub Actions**: free for public repos; scheduled jobs may be delayed a few minutes during high load. Keep workflows lightweight.
- **LLM reliability**: OpenCode is best-effort with a hard 90-second cap. If Gemini is slow/rate-limited, the workflow automatically uses deterministic fallbacks and still sends Telegram + commits state.
- **State safety**: all state-writing workflows share one concurrency group and use `git pull --rebase` before push, so concurrent runs cannot cause `fetch first` push rejections.
- **Gemini API**: free tier has rate/quotas and model availability can change. If a model name changes, update `opencode.json`.
- **Telegram Bot**: free.
- **Buffer free**: limited channels/queue (plan accordingly). Script fails gracefully if not configured.
- **IMAP/Gmail**: use an app password; labels must exist. Missing secrets = scripts skip with warnings.
- **Public Telegram channels**: readable via `https://t.me/s/<channel>` RSS-like preview. **Private channels/groups require a user-session MTProto client (not included)** and are risky for ToS/credentials; handle manually or add a separate local tool.
- **LinkedIn/Upwork/Freelancer/Fiverr**: scraping/auto-apply is unreliable and can get accounts restricted. This system uses alerts/RSS/email feeds + manual submission.
- **Social auto-posting**: Telegram can be auto-posted by bot. Other networks are safest via Buffer queue or drafts (API limits/app approvals vary).
- **Auto-reply to comments/DMs**: NOT enabled by default (risk/spam/ToS). Keep human-in-the-loop.
- **Full video production/editing**: not fully autonomous here. System can generate scripts/captions/checklists and remind you; you drop finished media into `assets/video-out/` or a Drive/Buffer workflow.

## Multi-model free-tier cascade (reliability)
To avoid 429/rate-limit stalls (and the 20 RPD cap on some Gemini aliases), every LLM workflow now uses a **fail-fast cascade**:
- **Layer A (OpenCode workflows):** tries models in order (direct Google first, then OpenRouter). Each attempt is capped at **45s** (`timeout -k 10 45s`). On 429/503/timeout it immediately tries the next model; it never burns the full job in one backoff loop.
  - Order: `google/gemma-4-31b-it` -> `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free` -> `openrouter/google/gemma-4-31b-it:free` -> `openrouter/nvidia/nemotron-3-super-49b-v1:free` -> `openrouter/meta-llama/llama-3.3-70b-instruct:free`
- **Layer B (Python fallback):** `scripts/llm_cascade.py` provides the same fail-fast rotation for direct API calls. `scripts/score_jobs.py` uses it as a Job Scout fallback when OpenCode is unavailable (scores `New` rows only; no auto-apply). Dead/retired slugs are removed.
- Only when **all** cascade models are exhausted does the workflow send the LLM unavailable Telegram notice.

## Repo layout
```text
.
â”œâ”€â”€ .github/workflows/
â”‚   â”œâ”€â”€ life-focus-coach.yml
â”‚   â”œâ”€â”€ job-scout.yml
â”‚   â””â”€â”€ daily-digest-social.yml
â”œâ”€â”€ .opencode/agents/
â”‚   â”œâ”€â”€ life-commander.md
â”‚   â”œâ”€â”€ orchestrator.md
â”‚   â”œâ”€â”€ scorer-worker.md
â”‚   â”œâ”€â”€ proposal-worker.md
â”‚   â”œâ”€â”€ content-worker.md
â”‚   â””â”€â”€ qa-reviewer.md
â”œâ”€â”€ data/
â”‚   â”œâ”€â”€ activity-log.csv
â”‚   â”œâ”€â”€ job-tracker.csv
â”‚   â”œâ”€â”€ content-queue.csv
â”‚   â””â”€â”€ daily_emails.json
â”œâ”€â”€ profiles/
â”‚   â”œâ”€â”€ fullstack-web.md
â”‚   â”œâ”€â”€ ai-ml-data.md
â”‚   â”œâ”€â”€ video-editing.md
â”‚   â”œâ”€â”€ qa-testing.md
â”‚   â””â”€â”€ general-gigs.md
â”œâ”€â”€ scripts/
â”‚   â”œâ”€â”€ fetch_inputs.py
â”‚   â”œâ”€â”€ send_telegram.py
â”‚   â”œâ”€â”€ publish_buffer.py
â”‚   â””â”€â”€ build_focus_report.py
â”œâ”€â”€ reports/
â”œâ”€â”€ assets/video-inbox/
â”œâ”€â”€ assets/video-out/
â”œâ”€â”€ BRAND_VOICE.md
â”œâ”€â”€ LIFE_GOALS.md
â”œâ”€â”€ feeds.txt
â”œâ”€â”€ opencode.json
â”œâ”€â”€ requirements.txt
â””â”€â”€ .gitignore
```

## Setup (step by step)

### 1) Put it on GitHub (public for free Actions)
```bash
git init
git add .
git commit -m "feat: life command + multi-agent automation"
git branch -M main
git remote add origin <your-public-repo-url>
git push -u origin main
```

### 2) Add GitHub Repository Secrets
Repo -> **Settings -> Secrets and variables -> Actions -> New repository secret**

Required for LLM runs:
- `GEMINI_API_KEY` - Google AI Studio / Gemini API key (free tier)
- `OPENROUTER_API_KEY` - OpenRouter key for free-model fallback (recommended)

Telegram (recommended):
- `TELEGRAM_BOT_TOKEN` - from @BotFather
- `TELEGRAM_CHAT_ID` - your personal chat id (or group id)
- `TELEGRAM_CHANNEL_ID` - optional channel id for auto-posting

Email (optional but needed for email digest/job-alert emails):
- `IMAP_HOST` (e.g. `imap.gmail.com`)
- `IMAP_USER` (your email)
- `IMAP_PASS` (app password, NOT your normal password)

Buffer (optional):
- `BUFFER_API_KEY`
- `BUFFER_CHANNEL_IDS` (comma-separated channel IDs)

> Never commit secrets. This repo ignores `.env`.

### 3) Create Telegram bot
1. Open Telegram, message **@BotFather** -> `/newbot`.
2. Copy token -> save as `TELEGRAM_BOT_TOKEN` secret.
3. Message your bot once, then get chat id (via `getUpdates` or a bot like @userinfobot) -> `TELEGRAM_CHAT_ID`.
4. (Optional) add bot to channel as admin -> set `TELEGRAM_CHANNEL_ID`.

### 4) Gmail labels / filters (for IMAP mode)
Create labels:
- `Job-Alerts` (job emails from LinkedIn/Indeed/Upwork/Freelancer/etc.)
- `Priority-Tasks` (forward/label important emails from your 7-8 accounts)

Tip: auto-forward important emails into one Gmail inbox, then label. This is the most reliable $0 setup.

### 5) Fill your real profile data
Edit:
- `LIFE_GOALS.md` (priorities, routine, ADHD triggers)
- `BRAND_VOICE.md`
- `profiles/*.md` (real projects/certs/links only)
- `feeds.txt` (add public RSS/job feeds and public Telegram channel previews)
- `data/content-queue.csv` (add rows with `Status=Pending`)

### 6) Test locally (optional)
```bash
python scripts/build_focus_report.py
python scripts/fetch_inputs.py
python scripts/send_telegram.py --mode test --message "test"
```

### 7) Run first cloud test
GitHub -> **Actions** -> pick `Life Focus Coach` -> **Run workflow**.
Check logs, then confirm `reports/` and Telegram message.

## How to use day-to-day (ADHD-friendly)
- Keep `LIFE_GOALS.md` current (top 1-3 priorities only).
- Log reality in `data/activity-log.csv` (Done/Partial/Dropped/Missed). Even 1 line is enough.
- Add job leads to feeds/labels; let the system score/draft; you only review high matches.
- Add content ideas to `data/content-queue.csv` with `Status=Pending`.
- When overwhelmed: follow only the Telegram **#1 Priority + next 5-minute step**.

## Command rules (tell Life Commander)
In an OpenCode prompt / issue / manual run, you can say:
- "scan jobs now" - run job pipeline
- "make content now" - run content pipeline
- "daily check-in" - focus checklist
- "weekly review" - strengths/weaknesses report
- "focus on <track>" / "pause <track>" - prioritize or pause a track

## Notes on "control my whole life" safely
This system can **observe, summarize, remind, and draft** across your configured inputs. It should not have destructive/autonomous power over money, applications, or public replies without approval. That's the safest "pro" design for ADHD + automation.

## Troubleshooting
- **No Telegram messages / HTTP 401 Unauthorized**: your `TELEGRAM_BOT_TOKEN` is wrong or expired. Re-create the bot with @BotFather (`/newbot` or `/revoke`) and save the new token as the secret.
- **Telegram HTTP 400: chat not found**: the bot cannot access `TELEGRAM_CHAT_ID` / `TELEGRAM_HQ_CHAT_ID`. Add the bot to that group/channel (for channels, make it admin with post rights), or set `TELEGRAM_CHAT_ID` to the personal chat id that appears after you message the bot first. For Social HQ previews, also confirm the bot is a member/admin of `-1005664780089`; removing stale repo `TELEGRAM_HQ_CHAT_ID` secrets/variables does not grant chat membership.
- **No jobs found**: add working RSS URLs to `feeds.txt` and/or configure IMAP labels.
- **OpenCode model/auth error**: confirm `GEMINI_API_KEY` secret is set and model in `opencode.json` is available.
- **Buffer not posting**: verify channel IDs and permissions; keep drafts in CSV as fallback.
- **Workflow didn't run on schedule**: GitHub cron can be delayed; use `workflow_dispatch` for manual test.

