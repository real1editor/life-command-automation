#!/usr/bin/env python3
"""Deterministic/LLM-assisted job scoring fallback (Layer B).

Used when OpenCode agent run is unavailable. It scores rows with Status=New
using scripts.llm_cascade. On cascade exhaustion, leaves remaining rows unscored
and exits 2 so the workflow can notify.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path

from llm_cascade import generate_text, CascadeExhausted
import fetch_inputs as fi

# Shared helpers so Telegram t.me/s/<channel> rows parsed by fetch_inputs keep
# identical canonical keys, noise filtering, and dedupe behavior here.
parse_telegram_preview = fi.parse_telegram_preview
normalize_url = fi.normalize_url
dedupe_key = fi.dedupe_key

ROOT = Path(__file__).resolve().parents[1]
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
PROFILES_DIR = ROOT / "profiles"
LESSONS_FILE = ROOT / "memory/lessons-learned.md"
HEADERS = ["Date","Skill Track","Platform","Job Title","Job URL","Description","Match Score","Missing Requirements","Tailored Cover Letter","Status"]
TRACKS = ["fullstack-web","ai-ml-data","qa-testing","python-automation","video-editing"]
TRACK_ALIASES = {"general-gigs":"python-automation","ai-ml":"ai-ml-data","qa":"qa-testing","fullstack":"fullstack-web","video":"video-editing"}


def log(msg: str) -> None:
    print(f"[score_jobs] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[score_jobs][WARN] {msg}", file=sys.stderr, flush=True)


def read_rows() -> list[dict[str, str]]:
    if not JOB_TRACKER.exists():
        return []
    with JOB_TRACKER.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_rows(rows: list[dict[str, str]]) -> None:
    with JOB_TRACKER.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADERS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in HEADERS})


def dedupe_rows(rows: list[dict[str, str]]) -> tuple[list[dict[str, str]], int]:
    """Drop duplicate rows across runs using canonical URL/title+source keys."""
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    removed = 0
    for r in rows:
        url = r.get("Job URL") or ""
        title = r.get("Job Title") or ""
        source = r.get("Platform") or ""
        key = dedupe_key(url, title, source)
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        out.append(r)
    return out, removed


def profile_text(track: str) -> str:
    p = PROFILES_DIR / f"{track}.md"
    return p.read_text(encoding="utf-8", errors="replace")[:4000] if p.exists() else "(profile missing)"


def lessons_hint(track: str) -> str:
    """Optional cross-agent memory hint for scoring prompt (safe if missing)."""
    if not LESSONS_FILE.exists():
        return ""
    try:
        text = LESSONS_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    prioritize: list[str] = []
    deprioritize: list[str] = []
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith('#### prioritize'):
            section = 'p'; continue
        if low.startswith('#### deprioritize'):
            section = 'd'; continue
        if line.startswith('### ') and section in {'p','d'}:
            section = None
        if section == 'p' and line.startswith('- `'):
            m = re.match(r"- `([^`]+)`", line)
            if m: prioritize.append(m.group(1))
        if section == 'd' and line.startswith('- `'):
            m = re.match(r"- `([^`]+)`", line)
            if m: deprioritize.append(m.group(1))
    notes = []
    if track in prioritize:
        notes.append(f"Weekly retro signal: prioritize '{track}' (positive apply/score signal).")
    if track in deprioritize:
        notes.append(f"Weekly retro signal: deprioritize/refine '{track}' (weak/ignored signal). Be stricter on fit.")
    if not notes:
        return ""
    return "WEEKLY MEMORY HINTS:\n- " + "\n- ".join(notes) + "\n"


def classify_track(text: str) -> str:
    t = (text or "").lower()
    scores = {
        "fullstack-web": ["next.js","nextjs","react","typescript","frontend","full stack","fastapi","supabase","postgres","api","dashboard","web app"],
        "ai-ml-data": ["machine learning","ml","deep learning","data analysis","pandas","llm","rag","ai agent","prompt","nlp","computer vision","pytorch","tensorflow","annotation","data labeling"],
        "python-automation": ["python","automation","script","scraper","selenium","playwright","bot","etl","workflow","api integration","csv","cron"],
        "video-editing": ["video editor","video editing","shorts","reels","tiktok","youtube","capcut","premiere","motion graphics","faceless"],
        "qa-testing": ["qa","tester","test cases","manual testing","mobile testing","bug report","regression","usability","quality assurance"],
    }
    best, best_n = "python-automation", -1
    for k, kws in scores.items():
        n = sum(1 for kw in kws if kw in t)
        if n > best_n:
            best, best_n = k, n
    return best


def parse_json_obj(text: str) -> dict:
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("no json object")
    return json.loads(m.group(0))


def score_row(row: dict[str, str], unavailable: set[tuple[str, str]]) -> None:
    title = (row.get("Job Title") or "").strip()
    desc = (row.get("Description") or "").strip()
    url = (row.get("Job URL") or "").strip()
    platform = (row.get("Platform") or "").strip()
    track = (row.get("Skill Track") or "").strip() or classify_track(f"{title}\n{desc}")
    track = TRACK_ALIASES.get(track, track)
    if track not in TRACKS:
        track = classify_track(f"{title}\n{desc}")
    profile = profile_text(track)
    memory = lessons_hint(track)
    prompt = f"""Score this job against ONE profile. Return ONLY JSON: {{"match_score":1-10,"missing_requirements":"short list or None","suggested_track":"{track}"}}
Rules: honest score; 7+ means strong fit. Never invent candidate skills. Max 20 words for missing_requirements.
{memory}PROFILE ({track}):
{profile}
JOB: Platform={platform} Title={title} URL={url}
Description={desc[:1200]}"""
    res = generate_text(prompt, timeout=20, unavailable=unavailable)
    obj = parse_json_obj(res.text)
    score = max(1, min(10, int(obj.get("match_score", 0))))
    missing = str(obj.get("missing_requirements") or "None").strip()[:200]
    suggested = str(obj.get("suggested_track") or track).strip()
    if suggested != track and suggested in TRACKS:
        missing = (missing + f"; Suggested track: {suggested}").strip("; ")
    row["Skill Track"] = track
    row["Match Score"] = str(score)
    row["Missing Requirements"] = missing or "None"
    row["Status"] = "Scored"
    log(f"scored {score}/10 [{track}] {title[:70]} (via {res.provider}/{res.model})")


def heuristic_score_row(row):
    title=(row.get("Job Title") or "").strip()
    desc=(row.get("Description") or "").strip()
    track=(row.get("Skill Track") or "").strip() or classify_track(f"{title}\n{desc}")
    track = TRACK_ALIASES.get(track, track)
    if track not in TRACKS: track=classify_track(f"{title}\n{desc}")
    text=f"{title} {desc}".lower()
    kws={"fullstack-web":["next","react","typescript","supabase","api","frontend"],"ai-ml-data":["llm","rag","annotation","prompt","nlp","data"],"python-automation":["python","automation","script","scrape","api","bot"],"video-editing":["video","editing","reels","shorts","caption","premiere"],"qa-testing":["qa","test","bug","regression","manual","mobile"]}
    hits=sum(1 for k in kws.get(track,[]) if k in text)
    score=5+min(4,hits) if hits else 3
    missing="None" if hits>=2 else "Needs manual review for exact stack/scope fit"
    row.update({"Skill Track":track,"Match Score":str(score),"Missing Requirements":missing,"Status":"Scored"})

def main() -> int:
    import argparse
    ap=argparse.ArgumentParser(); ap.add_argument('--heuristic', action='store_true'); args=ap.parse_args()
    rows = read_rows()
    if not rows:
        log("No job tracker found.")
        return 0
    rows, deduped = dedupe_rows(rows)
    if deduped:
        log(f"Removed {deduped} duplicate row(s) before scoring.")
    pending = [r for r in rows if (r.get("Status") or "").strip() == "New"]
    if not pending:
        if deduped:
            write_rows(rows)
        log("No New rows to score.")
        return 0

    unavailable: set[tuple[str, str]] = set()
    scored = 0
    for row in rows:
        if (row.get("Status") or "").strip() != "New":
            continue
        reason = fi.non_job_reason(row)
        if reason:
            row["Match Score"] = "1"
            row["Missing Requirements"] = f"Non-job/low-signal ({reason})"
            row["Status"] = "IgnoredNonJob"
            log(f"prefilter ignored non-job ({reason}): {(row.get('Job Title') or '')[:70]}")
            continue
        try:
            if args.heuristic:
                heuristic_score_row(row); log(f"heuristic scored {row.get('Match Score')}/10 [{row.get('Skill Track')}] {(row.get('Job Title') or '')[:70]}")
            else:
                score_row(row, unavailable)
            scored += 1
        except CascadeExhausted as e:
            warn(str(e))
            # Keep non-job/prefilter updates and dedupe result even on exhaustion.
            write_rows(rows)
            warn(f"Scored {scored} row(s) before exhaustion; remaining New rows left for next run.")
            return 2
        except Exception as e:
            warn(f"Failed to score row '{(row.get('Job Title') or '')[:60]}': {e}")
            continue
    write_rows(rows)
    log(f"Done. Scored {scored} row(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
