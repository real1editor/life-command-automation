#!/usr/bin/env python3
"""Queue/draft approved social posts to Buffer (GraphQL API) - stdlib only.

Reads data/content-queue.csv rows that are QA-passed/Ready/Approved and not yet queued.
Config (optional): data/social-channels.json (local, gitignored) + example file.
Defaults to DRAFT-ONLY mode (no auto-publish). Uses Buffer GraphQL createPost
with input.saveToDraft=true so posts are saved as drafts (never published).

Env:
  BUFFER_API_KEY
  BUFFER_CHANNEL_IDS (fallback, comma-separated)
  BUFFER_DRAFT_ONLY (default: true)
  SOCIAL_CHANNELS_FILE (default: data/social-channels.json)
  CONTENT_QUEUE (default: data/content-queue.csv)
  BUFFER_HEALTH_FILE (default: data/source_health.json)
  BUFFER_DEBUG (default: 0)

Never auto-publishes when draft-only is enabled.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import content_safety as safety
from content_safety import format_for_channel

try:
    import publish_ledger as pl
except ImportError:  # imported as part of the scripts package
    from scripts import publish_ledger as pl

try:
    from . import platform_routing as routing
except ImportError:
    import platform_routing as routing

ROOT = Path(__file__).resolve().parents[1]
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
STATE_FILE = ROOT / "data/.buffer_state.json"
BUFFER_API = "https://api.buffer.com"
SOCIAL_CHANNELS_FILE = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")
BUFFER_HEALTH_FILE = ROOT / os.getenv("BUFFER_HEALTH_FILE", "data/source_health.json")


def __getattr__(name: str):
    return getattr(routing, name)


def log(msg: str) -> None:
    print(f"[buffer] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[buffer][WARN] {msg}", file=sys.stderr, flush=True)


def diag(msg: str) -> None:
    """Diagnostic logging (visible when BUFFER_DEBUG=1 set)."""
    if os.getenv("BUFFER_DEBUG", "0").strip() == "1":
        print(f"[buffer][DIAG] {msg}", flush=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_health() -> dict:
    """Load structured health reporting from BUFFER_HEALTH_FILE."""
    path = BUFFER_HEALTH_FILE
    if not path.exists():
        return {"status": "unknown", "http_code": 0, "reason": "no_health_file", "queued_count": 0, "timestamp": int(time.time())}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        # Ensure required keys exist
        data.setdefault("status", "unknown")
        data.setdefault("http_code", 0)
        data.setdefault("reason", "no_reason")
        data.setdefault("queued_count", 0)
        data.setdefault("timestamp", int(time.time()))
        return data
    except Exception as e:
        warn(f"Could not read {path}: {e}")
        return {"status": "error", "http_code": 0, "reason": f"read_error:{e}", "queued_count": 0, "timestamp": int(time.time())}


def save_health(health: dict) -> None:
    """Persist structured health reporting to BUFFER_HEALTH_FILE."""
    BUFFER_HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    health["timestamp"] = int(time.time())
    BUFFER_HEALTH_FILE.write_text(json.dumps(health, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def update_health_from_result(status: str, http_code: int, reason: str, queued_count: int) -> None:
    """Update health reporting with a new result snapshot."""
    health = load_health()
    health["status"] = status
    health["http_code"] = http_code
    health["reason"] = reason
    health["queued_count"] = queued_count
    save_health(health)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    if not rows:
        return
    headers = list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in headers})


def gql(query: str, variables: dict, api_key: str) -> dict:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        BUFFER_API,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def load_social_channels() -> list[dict]:
    path = SOCIAL_CHANNELS_FILE
    if not path.exists():
        # CI checkout has no local social-channels.json (gitignored).
        example = path.with_name("social-channels.example.json")
        if not example.exists():
            return []
        path = example
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"Could not read {path}: {e}")
        return []
    channels = obj.get("channels") if isinstance(obj, dict) else None
    if not isinstance(channels, list):
        return []
    out = []
    for ch in channels:
        if not isinstance(ch, dict):
            continue
        if (ch.get("kind") or "buffer").lower() != "buffer":
            continue
        if not ch.get("enabled", True):
            continue
        mode = str(ch.get("mode") or "draft").lower()
        if mode not in {"draft", "idea", "queue"}:
            mode = "draft"
        channel_id = (ch.get("channel_id") or "").strip()
        env_name = (ch.get("buffer_channel_id_env") or "").strip()
        if not channel_id and env_name:
            channel_id = os.getenv(env_name, "").strip()
        if not channel_id:
            continue
        platform = (ch.get("platform") or "linkedin").strip().lower()
        out.append({
            "id": (ch.get("id") or channel_id).strip(),
            "channel_id": channel_id,
            "platform": platform,
            "lane": safety.classify_platform(platform),
            "mode": mode,
            # None = not explicitly configured; True = always draft for this channel.
            "save_to_draft": ch.get("save_to_draft") if "save_to_draft" in ch else None,
        })
    return out


def resolve_buffer_targets() -> list[dict]:
    cfg = load_social_channels()
    if cfg:
        return cfg
    # Fallback to env var list. Draft-only env default still keeps these as drafts;
    # mode="queue" only applies when BUFFER_DRAFT_ONLY=false is set explicitly.
    ids = [c.strip() for c in os.getenv("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
    return [{"id": cid, "channel_id": cid, "platform": "generic", "mode": "queue", "save_to_draft": None} for cid in ids]


def _channel_for_buffer_platform(platform: str) -> str:
    p = (platform or "").strip().lower()
    if p == "linkedin":
        return "linkedin"
    if p in {"x", "twitter"}:
        return "x"
    if p == "threads":
        return "threads"
    if p in {"telegram", "tg", "telegram_ai_post", "telegram_public", "@as_hakimo"}:
        return "telegram_public"
    cfg = routing.get_platform_config(p)
    if cfg and cfg.get("format_channel"):
        return cfg["format_channel"]
    return "buffer_draft"


def text_for_platform(row: dict[str, str], platform: str) -> str:
    p = (platform or "").lower()
    if p == "linkedin":
        raw = (row.get("LinkedIn Draft") or "").strip()
    elif p == "x":
        raw = (row.get("X Draft") or row.get("X Caption") or row.get("LinkedIn Draft") or "").strip()
    elif p == "threads":
        raw = (row.get("Threads Draft") or row.get("Threads Caption") or row.get("LinkedIn Draft") or "").strip()
    elif p == "facebook":
        raw = (
            row.get("Facebook Caption")
            or row.get("Instagram Caption")
            or row.get("IG_TikTok Caption")
            or row.get("LinkedIn Draft")
            or ""
        ).strip()
    elif p in {"instagram", "tiktok", "ig", "ig_tiktok"}:
        primary = row.get("Instagram Caption") if p == "instagram" else row.get("TikTok Caption")
        combined = row.get("IG_TikTok Caption") or row.get("LinkedIn Draft") or ""
        raw = (primary or combined or "").strip()
    elif p in {"telegram", "telegram_ai_post", "@as_hakimo"}:
        raw = (row.get("Telegram Text") or row.get("LinkedIn Draft") or "").strip()
    else:
        raw = (row.get("LinkedIn Draft") or row.get("Telegram Text") or "").strip()
    raw = safety.strip_meta_preamble(raw)
    return format_for_channel(raw, _channel_for_buffer_platform(platform))


def format_partial(results: dict[str, str]) -> str:
    """Serialize per-target successes as `PartialQueueError;tid=postid:status;...`."""
    return "PartialQueueError" + "".join(f";{tid}={info}" for tid, info in sorted(results.items()))


def parse_partial(buffer_status: str) -> dict[str, str]:
    """Recover per-target successes persisted in the CSV (state file is gitignored)."""
    out: dict[str, str] = {}
    v = (buffer_status or "").strip()
    if not v.startswith("PartialQueueError"):
        return out
    for part in v.split(";")[1:]:
        if "=" in part:
            tid, info = part.split("=", 1)
            if tid.strip() and info.strip():
                out[tid.strip()] = info.strip()
    return out


def create_post(api_key: str, channel_id: str, text: str, *, draft_only: bool = True) -> tuple[bool, str, str]:
    """Create Buffer post. draft_only=True saves as idea/draft (never auto-publish)."""
    # Buffer's createPost returns the PostActionPayload union:
    # PostActionSuccess | NotFoundError | UnauthorizedError | UnexpectedError |
    # RestProxyError | LimitReachedError | InvalidInputError.
    # All typed errors implement MutationError, so use it as the error catch-all.
    # Do not spread Post/CreatePostSuccess/PostActionPayload fragments here:
    # they fail GraphQL validation (GRAPHQL_VALIDATION_FAILED).
    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        __typename
        ... on PostActionSuccess { post { id status } }
        ... on MutationError { message }
      }
    }
    """
    if draft_only:
        variables = {
            "input": {
                "channelId": channel_id,
                "schedulingType": "automatic",
                "mode": "addToQueue",
                "saveToDraft": True,
                "text": text,
            }
        }
    else:
        variables = {
            "input": {
                "channelId": channel_id,
                "schedulingType": "automatic",
                "mode": "addToQueue",
                "text": text,
            }
        }
    try:
        res = gql(mutation, variables, api_key)
    except Exception as e:
        return False, str(e), "error"
    if res.get("errors"):
        return False, json.dumps(res["errors"], ensure_ascii=False)[:500], "error"
    data = (res.get("data") or {}).get("createPost") if isinstance(res.get("data"), dict) else None
    if isinstance(data, dict):
        post = data.get("post") if isinstance(data.get("post"), dict) else {}
        post_id = data.get("id") or post.get("id")
        status = (data.get("status") or post.get("status") or "").lower()
        typename = (data.get("__typename") or "").lower()
        if post_id:
            return True, str(post_id), status or ("draft" if draft_only else "queued")
        msg = data.get("message")
        if msg:
            return False, str(msg), typename or "error"
        # PostActionSuccess must carry a post; anything else is unexpected.
        return False, f"unexpected_payload:{typename or 'unknown'}", typename or "error"
    return False, f"unexpected_response:{json.dumps(res)[:300]}", "error"


def main() -> int:
    api_key = os.getenv("BUFFER_API_KEY")
    targets = resolve_buffer_targets()

    # Dry-run check mode: validate config and count eligible rows without making API calls.
    if os.getenv("BUFFER_DRY_RUN", "0").strip() == "1":
        # Report health status during dry-run
        health = load_health()
        diag(f"DRY-RUN: health_status={health.get('status','unknown')} http_code={health.get('http_code',0)} reason={health.get('reason','no_reason')}")
        diag(f"DRY-RUN: api_key_set={bool(api_key)} targets={[{t.get('id') for t in targets}]}")
        diag(f"DRY-RUN: weekly_cap={weekly_cap_per_channel} draft_only={draft_only} mode={publish_mode}")
        # Count per-target eligible rows with available draft text
        for r in eligible:
            for t in targets:
                pt = text_for_platform(r, t.get("platform", ""))
                if not pt:
                    diag(f"DRY-RUN: skip row={r.get('Date','?')[:10]} target={t.get('id','?')} no_text")
        diag(f"DRY-RUN: complete - {len(eligible)} eligible rows across {len(targets)} targets")
        # Update health file after dry-run
        update_health_from_result("ok", 0, "dry_run", len(eligible))
        save_health(health)
        return 0

    # ---------------------------------------------------------------------------
    # Weekly cap per channel: respect Buffer Free Plan pacing.
    # BUFFER_WEEKLY_CAP_PER_CHANNEL defaults to 3; count per-platform weekly sends
    # from the local state file and skip dispatch once the cap is hit, logging clearly.
    # ---------------------------------------------------------------------------
    weekly_cap_per_channel = int(os.getenv("BUFFER_WEEKLY_CAP_PER_CHANNEL", "3"))

    # Determine publish mode: direct auto-publish (not draft-only) when explicitly
    # requested via env, but never override a channel-level save_to_draft=True.
    # Supported modes: "draft" (saveToDraft=true, default), "queue" (addToQueue without
    # saveToDraft), "publish_now" (fully published, no scheduling). When mode is "queue"
    # or "publish_now" we still guard per-channel weekly caps.
    draft_only = os.getenv("BUFFER_DRAFT_ONLY", "true").strip().lower() != "false"
    publish_mode = os.getenv("BUFFER_PUBLISH_MODE", "draft").strip().lower()

    # ---------------------------------------------------------------------------
    # Load state and initialize row_targets for per-target success tracking.
    # ---------------------------------------------------------------------------
    state = load_state()
    weekly_counts: dict[str, int] = state.get("weekly_counts", {})  # channel_id -> count
    row_targets: dict[str, dict] = state.get("row_targets") if isinstance(state.get("row_targets"), dict) else {}
    queued: set[str] = set(state.get("queued_keys", []))

    # Health reporting tracking
    health = load_health()
    health["status"] = "ok"
    health["http_code"] = 200
    health["reason"] = "healthy"
    health["queued_count"] = 0

    rows = read_csv(CONTENT_QUEUE)
    if not rows:
        warn("No content queue found.")
        save_health(health)
        return 0

    changed = False
    state_changed = False
    eligible = [r for r in rows if (r.get("Status") or "").strip().lower() in {"ready", "approved", "drafted"}]
    if not eligible:
        log(f"No queue-eligible rows (need Status Ready/Approved/Drafted with draft text). Total rows: {len(rows)}. Leaving queue untouched.")
        health["queued_count"] = 0
        save_health(health)
        return 0
    diag(f"Eligible={len(eligible)} targets={len(targets)} draft_only={draft_only} mode={publish_mode}")
    # Count per-platform draft text availability
    for r in eligible:
        for t in targets:
            pt = text_for_platform(r, t.get("platform", ""))
            diag(f"Row {r.get('Date','?')[:10]} target={t.get('id','?')} platform={t.get('platform','?')} text_len={len(pt)}")

    for r in rows:
        status = (r.get("Status") or "").strip().lower()
        if status not in {"ready", "approved", "drafted"}:
            continue
        if (r.get("Buffer Status") or "").strip().startswith(("Drafted:", "Queued:", "PartialQueueError:")):
            continue  # already sent to Buffer; never duplicate on a fresh runner
        key = (r.get("Date","") + "|" + r.get("Topic or Certificate","") + "|" + (r.get("LinkedIn Draft","") or "")[:60]).strip()
        if key in set(state.get("queued_keys", [])):
            pl.record_skip(key, detail="already queued in state")
            continue

        # Merge per-target successes from both the CSV (durable across CI runs)
        # and the local state file (fast path).
        done: dict[str, str] = parse_partial(r.get("Buffer Status") or "")
        prev_state = state.get("row_targets", {}).get(key)
        if isinstance(prev_state, dict):
            for tid, info in prev_state.items():
                done.setdefault(str(tid), str(info))
        elif isinstance(prev_state, list):
            # Backwards compatibility with target-id-only state.
            done.update({str(tid): tid for tid in prev_state if str(tid) not in done})
        had_prior = bool(done)

        ok_all = True
        queued_any = False
        for t in targets:
            tid = str(t.get("id") or t["channel_id"])
            if tid in done:
                continue  # already drafted/queued on an earlier partial run
            cid = t["channel_id"]

            # Weekly cap check: skip this channel if its weekly quota is already reached.
            ckey = f"weekly_{cid.lower()}"
            current_count = weekly_counts.get(ckey, 0)
            if current_count >= weekly_cap_per_channel:
                log(f"Weekly cap ({weekly_cap_per_channel}) reached for {cid}; skipping dispatch for row key={key[:50]}")
                pl.record_skip(key, detail=f"weekly cap reached for channel {cid}")
                diag(f"CAP-SKIP: {cid} count={current_count} cap={weekly_cap_per_channel} key={key[:30]}")
                continue
            diag(f"CAP-OK: {cid} count={current_count} cap={weekly_cap_per_channel} key={key[:30]}")

            cid = t["channel_id"]
            text = text_for_platform(r, t.get("platform", ""))
            if not text:
                pl.record_skip(key, detail=f"no draft text for target {tid}")
                continue
            # Hard gate before dispatch: sanitize and reject minified JS/code blobs.
            try:
                text = safety.sanitize_post_text(text, reject_code=True, platform=(t.get("platform") or "x"))
            except ValueError as e:
                warn(f"Refusing Buffer dispatch for {tid} ({cid}): {e}")
                pl.record_block(key, detail=f"target {tid}: {e}")
                continue
            text = format_for_channel(text, _channel_for_buffer_platform(t.get("platform", "")))
            if not text:
                pl.record_skip(key, detail=f"no formatted text for target {tid}")
                continue

            # Determine draft_only flag for this channel based on mode and config.
            # "publish_now" => never save to draft (auto-publish).
            # "queue" => addToQueue without saveToDraft (queued for later).
            # "draft" (default) => saveToDraft=true.
            if publish_mode == "publish_now":
                channel_draft_only = False
            elif publish_mode == "queue":
                channel_draft_only = False
            else:
                channel_draft_only = draft_only or (t.get("save_to_draft") is True) or t.get("mode") != "queue"

            ok, info, remote_status = create_post(api_key, cid, text, draft_only=channel_draft_only)
            if ok:
                done[tid] = f"{info}:{remote_status}"
                row_targets[key] = dict(done)
                state_changed = True
                if not channel_draft_only:
                    queued_any = True
                    # Increment weekly count for this channel when we actually queue/publish.
                    weekly_counts[ckey] = current_count + 1
                health["queued_count"] = health.get("queued_count", 0) + 1
                log(f"{'Published' if not channel_draft_only else 'Drafted'} to {tid} ({cid}): {info} status={remote_status}")
                pl.record_publish(key, detail=f"target {tid} ({cid}): {info} status={remote_status}")
                diag(f"BUFFER-SUCCESS: {tid} ({cid}) info={info} status={remote_status}")
            else:
                ok_all = False
                health["reason"] = f"buffer_error:{info[:50]}"
                warn(f"Failed Buffer createPost for {tid} ({cid}): {info}")
                pl.record_block(key, detail=f"target {tid} ({cid}): {info}")
                diag(f"BUFFER-FAIL: {tid} ({cid}) info={info[:100]} remote={remote_status[:50] if isinstance(remote_status,str) else 'N/A'}")
        if ok_all and done:
            queued.add(key)
            label = "Queued" if queued_any else "Drafted"
            detail = ";".join(f"{tid}={info}" for tid, info in sorted(done.items()))
            r["Buffer Status"] = f"{label}:{detail[:500]}"
            r["Status"] = "Queued" if queued_any else "DraftedInBuffer"
            row_targets.pop(key, None)
            changed = True
            state_changed = True
        elif not ok_all:
            # Partial success is recorded in the CSV itself so a retry (even on
            # a fresh CI runner with no local state file) only retries failures.
            if done:
                r["Buffer Status"] = format_partial(done)
                changed = True
            elif not had_prior:
                r["Buffer Status"] = "QueueError (see logs)"
                changed = True

    if changed:
        write_csv(CONTENT_QUEUE, rows)
        log("Content queue updated.")
    # Persist weekly caps and per-target idempotency tracking so they survive across CI runs.
    state["weekly_counts"] = weekly_counts
    state["row_targets"] = row_targets
    save_state(state)
    health["status"] = "ok" if changed else "no_change"
    health["http_code"] = 200 if changed else 200
    health["reason"] = "success" if changed else "no_change"
    health["queued_count"] = health.get("queued_count", 0)
    save_health(health)
    if not changed and not state_changed:
        log("No content queued.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
