## Milestone 2 of 4: Buffer Auto-Lane Generators + Monetization Angles

### Changed Files

#### 1. `scripts/platform_routing.py`
- Added signal kind constants: `SIGNAL_KIND_ENGINEERING`, `SIGNAL_KIND_INCOME_GIGS`, `SIGNAL_KIND_MONETIZATION`
- Added `SIGNAL_KIND_DEFAULT_PLATFORMS` mapping:
  - `engineering` → (`linkedin`, `threads`, `x`) — core engineering feed
  - `income_gigs` → (`threads`, `x`, `telegram_ai_post`, `facebook`)
  - `monetization` → (`threads`, `x`, `telegram_ai_post`, `facebook`)
- Added `route_signal_by_kind()`, `is_income_gigs_signal()`, `is_engineering_signal()` functions
- Updated `linkedin` notes: "When a signal is about monetization/gigs/business, frame it strictly around technical consulting, system productization, or engineering economics—never hype."
- Added `topic_emphasis` enhancement for `facebook`: "visual carousels/snapshots and accessible community tech breakdowns; grounded physical business/operator ideas"

#### 2. `scripts/social_draft_studio.py`
- Added platform-native monetization copy profiles (`_monetization_copy()`):
  - **threads**: Conversational multi-line with crisp hooks + `#freelance #remote #buildinpublic`
  - **x**: Punchy single-idea hook + `#gig #freelance #earn`, zero raw markdown
  - **telegram_ai_post**: Concise builder-first takeaway with proof/source
  - **facebook**: Grounded physical business/operator ideas + `#smallbusiness #entrepreneur #buildinpublic`
- Added `_classify_signal_kind()` to detect `income_gigs`/`monetization` signal kinds
- Modified `draft_from_signal()` to route `income_gigs`/`monetization` signals with platform-specific copy
- LinkedIn frames monetization as technical consulting/system productization (never hype)
- All 190 existing tests pass plus new signal kind routing validated

#### 3. Supporting functions added to `social_draft_studio.py`
- `clean()`, `domain_angle()`, `pick_topic()`, `load_config()`, `read_feed_signals()`, `is_external_http_url()`, `now_date()`, `log()`

### Test Results
- `python -m pytest tests/ -q` → 190 passed, 116 subtests passed
- `python live_bridge/validate_tools.py` → TOOL SCHEMA OK
- `python scripts/validate_schemas.py` → SCHEMA OK
- `node --test webhook/worker.test.mjs` → WORKER MOCK TEST OK

### Monetization Signal Routing
- `income_gigs`/`monetization` signals route primarily to `threads`, `x`, `telegram_ai_post`, `facebook`
- `linkedin` maintains its core engineering feed and frames any gig/business signals as technical consulting/productization
- No dilution of linkedin's engineering-focused feed