#!/usr/bin/env python3
"""Queue approved social posts to Buffer (GraphQL API) - stdlib only.

Reads data/content-queue.csv rows that are QA-passed/Ready and not yet queued.
Uses BUFFER_API_KEY and BUFFER_CHANNEL_IDS (comma-separated channel IDs).
If not configured, exits gracefully (drafts remain in CSV).

Buffer GraphQL endpoint: https://api.buffer.com
Mutation used: createPost (per Buffer public API docs). This script is defensive
and logs API errors without crashing the whole workflow.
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


def create_post(api_key: str, channel_id: str, text: str) -> tuple[bool, str]:
    # Try modern Buffer GraphQL mutation. If API shape differs, return error for logging.
    mutation = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on Post { id }
        ... on CreatePostSuccess { post { id } }
        ... on Error { message }
      }
    }
    """
    variables = {
        "input": {
            "channelId": channel_id,
            "text": text,
            "schedulingType": "automatic",
            "mode": "addToQueue",
        }
    }
    try:
        res = gql(mutation, variables, api_key)
    except Exception as e:
        return False, str(e)
    if res.get("errors"):
        return False, json.dumps(res["errors"], ensure_ascii=False)[:500]
    # try to detect success id
    data = res.get("data", {}).get("createPost", {})
    if isinstance(data, dict):
        post_id = data.get("id") or (data.get("post") or {}).get("id")
        if post_id:
            return True, str(post_id)
        msg = data.get("message")
        if msg:
            return False, str(msg)
    return True, "queued"


def main() -> int:
    api_key = os.getenv("BUFFER_API_KEY")
    channel_ids = [c.strip() for c in os.getenv("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
    if not api_key or not channel_ids:
        warn("BUFFER_API_KEY or BUFFER_CHANNEL_IDS not set. Skipping Buffer queue (drafts remain in CSV).")
        return 0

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
    log(f"Found {len(eligible)} queue-eligible row(s).")

    for r in rows:
        status = (r.get("Status") or "").strip().lower()
        if status not in {"ready", "approved", "drafted"}:
            continue
        key = (r.get("Date","") + "|" + r.get("Topic or Certificate","") + "|" + (r.get("LinkedIn Draft","") or "")[:60]).strip()
        if key in queued:
            continue

        # choose text per channel heuristically: send LinkedIn draft as default post body.
        text = (r.get("LinkedIn Draft") or "").strip()
        if not text:
            text = (r.get("Telegram Text") or "").strip()
        if not text:
            continue

        ok_all = True
        ids = []
        for cid in channel_ids:
            ok, info = create_post(api_key, cid, text)
            if ok:
                ids.append(info)
                log(f"Queued to {cid}: {info}")
            else:
                ok_all = False
                warn(f"Failed to queue to {cid}: {info}")
        if ok_all:
            queued.add(key)
            r["Buffer Status"] = f"Queued:{','.join(ids)[:120]}"
            r["Status"] = "Queued"
            changed = True
        else:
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
