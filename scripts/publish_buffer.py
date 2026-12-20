#!/usr/bin/env python3
"""Queue/draft approved social posts to Buffer (GraphQL API) - stdlib only.

Reads data/content-queue.csv rows that are QA-passed/Ready/Approved and not yet queued.
Config (optional): data/social-channels.json (local, gitignored) + example file.
Defaults to DRAFT-ONLY mode (no auto-publish). Uses Buffer GraphQL createPost with
input.mode="customized" and idea content to save as draft/idea when supported.

Env:
  BUFFER_API_KEY
  BUFFER_CHANNEL_IDS (fallback, comma-separated)
  BUFFER_DRAFT_ONLY (default: true)
  SOCIAL_CHANNELS_FILE (default: data/social-channels.json)
  CONTENT_QUEUE (default: data/content-queue.csv)

Never auto-publishes when draft-only is enabled.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT_QUEUE = ROOT / os.getenv("CONTENT_QUEUE", "data/content-queue.csv")
STATE_FILE = ROOT / "data/.buffer_state.json"
BUFFER_API = "https://api.buffer.com"
SOCIAL_CHANNELS_FILE = ROOT / os.getenv("SOCIAL_CHANNELS_FILE", "data/social-channels.json")


def log(msg: str) -> None:
    print(f"[buffer] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[buffer][WARN] {msg}", file=sys.stderr, flush=True)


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
    if not SOCIAL_CHANNELS_FILE.exists():
        return []
    try:
        obj = json.loads(SOCIAL_CHANNELS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        warn(f"Could not read {SOCIAL_CHANNELS_FILE}: {e}")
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
        out.append({
            "id": (ch.get("id") or channel_id).strip(),
            "channel_id": channel_id,
            "platform": (ch.get("platform") or "linkedin").strip().lower(),
            "mode": mode,
            "save_to_draft": bool(ch.get("save_to_draft", mode != "queue")),
        })
    return out


def resolve_buffer_targets() -> list[dict]:
    cfg = load_social_channels()
    if cfg:
        return cfg
    # Fallback to env var list (all treated as draft by default).
    ids = [c.strip() for c in os.getenv("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
    return [{"id": cid, "channel_id": cid, "platform": "generic", "mode": "draft", "save_to_draft": True} for cid in ids]


def text_for_platform(row: dict[str, str], platform: str) -> str:
    p = (platform or "").lower()
    if p in {"linkedin"}:
        return (row.get("LinkedIn Draft") or "").strip()
    if p in {"instagram", "tiktok", "ig", "ig_tiktok"}:
        return (row.get("IG_TikTok Caption") or row.get("LinkedIn Draft") or "").strip()
    if p in {"telegram"}:
        return (row.get("Telegram Text") or row.get("LinkedIn Draft") or "").strip()
    return (row.get("LinkedIn Draft") or row.get("Telegram Text") or "").strip()


def create_post(api_key: str, channel_id: str, text: str, *, draft_only: bool = True) -> tuple[bool, str, str]:
    """Create Buffer post. draft_only=True saves as idea/draft (never auto-publish)."""
    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on Post { id status }
        ... on PostActionSuccess { post { id status } }
        ... on CreatePostSuccess { post { id status } }
        ... on InvalidChannelError { message }
        ... on InvalidInputError { message }
        ... on UnexpectedError { message }
        ... on NotFoundError { message }
        ... on LimitReachedError { message }
        ... on PaymentRequiredError { message }
        ... on UnauthorizedError { message }
        ... on RestProxyError { message }
        __typename
      }
    }
    """
    if draft_only:
        variables = {
            "input": {
                "channelId": channel_id,
                "schedulingType": "automatic",
                "mode": "customized",
                "saveToDraft": True,  # requested; supported on some Buffer API versions
                "idea": {"text": text, "sources": []},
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
    data = res.get("data", {}).get("createPost", {})
    if isinstance(data, dict):
        post = data.get("post") if isinstance(data.get("post"), dict) else {}
        post_id = data.get("id") or post.get("id")
        status = (data.get("status") or post.get("status") or "").lower()
        typename = (data.get("__typename") or "").lower()
        if post_id:
            return True, str(post_id), status or ("draft" if draft_only else "queued")
        msg = data.get("message")
        if msg:
            # If draft fields are not supported by API plan/schema, report clearly.
            return False, str(msg), typename or "error"
    return False, f"unexpected_response:{json.dumps(res)[:300]}", "error"


def main() -> int:
    api_key = os.getenv("BUFFER_API_KEY")
    targets = resolve_buffer_targets()
    draft_only = os.getenv("BUFFER_DRAFT_ONLY", "true").strip().lower() != "false"
    if not api_key or not targets:
        warn("BUFFER_API_KEY or Buffer channel IDs not set. Skipping Buffer draft queue (drafts remain in CSV).")
        return 0
    if not draft_only:
        warn("BUFFER_DRAFT_ONLY=false set; this may publish/queue. Batch 2 default is draft-only.")

    rows = read_csv(CONTENT_QUEUE)
    if not rows:
        warn("No content queue found.")
        return 0

    state = load_state()
    queued = set(state.get("queued_keys", []))
    changed = False
    eligible = [r for r in rows if (r.get("Status") or "").strip().lower() in {"ready", "approved", "drafted"}]
    if not eligible:
        log(f"No queue-eligible rows (need Status Ready/Approved/Drafted with draft text). Total rows: {len(rows)}. Leaving queue untouched.")
        return 0
    log(f"Found {len(eligible)} queue-eligible row(s). Targets={len(targets)} draft_only={draft_only}")

    for r in rows:
        status = (r.get("Status") or "").strip().lower()
        if status not in {"ready", "approved", "drafted"}:
            continue
        key = (r.get("Date","") + "|" + r.get("Topic or Certificate","") + "|" + (r.get("LinkedIn Draft","") or "")[:60]).strip()
        if key in queued:
            continue

        ok_all = True
        ids = []
        for t in targets:
            cid = t["channel_id"]
            text = text_for_platform(r, t.get("platform", ""))
            if not text:
                continue
            ok, info, remote_status = create_post(api_key, cid, text, draft_only=draft_only and t.get("mode") != "queue")
            if ok:
                ids.append(f"{t.get('id')}:{info}:{remote_status}")
                log(f"{'Drafted' if draft_only else 'Queued'} to {t.get('id')} ({cid}): {info} status={remote_status}")
            else:
                ok_all = False
                warn(f"Failed Buffer createPost for {t.get('id')} ({cid}): {info}")
        if ok_all and ids:
            queued.add(key)
            r["Buffer Status"] = f"Drafted:{','.join(ids)[:160]}" if draft_only else f"Queued:{','.join(ids)[:160]}"
            r["Status"] = "DraftedInBuffer" if draft_only else "Queued"
            changed = True
        elif not ok_all:
            r["Buffer Status"] = "QueueError (see logs)"
            # leave status as-is for retry/manual

    if changed:
        write_csv(CONTENT_QUEUE, rows)
        state["queued_keys"] = sorted(queued)[-500:]
        save_state(state)
        log("Content queue updated.")
    else:
        log("No content queued.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
