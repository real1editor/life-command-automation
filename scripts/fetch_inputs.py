#!/usr/bin/env python3
"""Fetch job alerts + priority emails into local state files.

Stdlib-only. Designed for GitHub Actions (headless) and local runs.
- Reads IMAP inbox (optional) for unread messages in Job-Alerts / Priority-Tasks labels.
- Reads public RSS/Atom/Telegram public web preview URLs from feeds.txt (optional).
- Dedupes jobs by Job URL against data/job-tracker.csv.
- Appends new jobs with Status=New.
- Writes priority task summaries to data/daily_emails.json.

Env (all optional; missing values cause a graceful warning + skip):
  IMAP_HOST, IMAP_USER, IMAP_PASS, IMAP_MAILBOX (default: INBOX)
  JOB_LABELS (comma list, default: "Job-Alerts")
  PRIORITY_LABELS (comma list, default: "Priority-Tasks")
  FEEDS_FILE (default: feeds.txt)
  JOB_TRACKER (default: data/job-tracker.csv)
  DAILY_EMAILS_JSON (default: data/daily_emails.json)
  MAX_ITEMS (default: 40)
"""
from __future__ import annotations

import csv
import email
import imaplib
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.header import decode_header, make_header
from html import unescape
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
JOB_TRACKER = ROOT / os.getenv("JOB_TRACKER", "data/job-tracker.csv")
DAILY_EMAILS_JSON = ROOT / os.getenv("DAILY_EMAILS_JSON", "data/daily_emails.json")
FEEDS_FILE = ROOT / os.getenv("FEEDS_FILE", "feeds.txt")
MAX_ITEMS = int(os.getenv("MAX_ITEMS", "40"))

JOB_LABELS = [s.strip() for s in os.getenv("JOB_LABELS", "Job-Alerts").split(",") if s.strip()]
PRIORITY_LABELS = [s.strip() for s in os.getenv("PRIORITY_LABELS", "Priority-Tasks").split(",") if s.strip()]

JOB_HEADERS = [
    "Date","Skill Track","Platform","Job Title","Job URL","Description",
    "Match Score","Missing Requirements","Tailored Cover Letter","Status"
]


def log(msg: str) -> None:
    print(f"[fetch_inputs] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[fetch_inputs][WARN] {msg}", file=sys.stderr, flush=True)


def now_date() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv_rows(path: Path, rows: list[dict[str, str]], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({h: (r.get(h) or "") for h in headers})


def existing_job_urls(rows: Iterable[dict[str, str]]) -> set[str]:
    urls = set()
    for r in rows:
        u = (r.get("Job URL") or "").strip()
        if u:
            urls.add(normalize_url(u))
    return urls


def normalize_url(url: str) -> str:
    url = url.strip()
    url = re.sub(r"[?#](utm_[^=]+=[^&]+&?)+", "", url)
    return url.rstrip("/")


def clean_text(s: str, limit: int = 500) -> str:
    s = unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def extract_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        parts = []
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            if ctype == "text/plain":
                try:
                    parts.append(part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace"))
                except Exception:
                    pass
        if parts:
            return "\n".join(parts)
        # fallback to html
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                try:
                    return clean_text(part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", errors="replace"), 2000)
                except Exception:
                    pass
        return ""
    try:
        payload = msg.get_payload(decode=True)
        if payload is None:
            raw = msg.get_payload()
            return raw if isinstance(raw, str) else ""
        return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
    except Exception:
        return ""


def extract_urls(text: str) -> list[str]:
    urls = re.findall(r"https?://[^\s\"'<>]+", text or "")
    # de-dupe preserve order
    seen, out = set(), []
    for u in urls:
        u = u.rstrip(").,;]")
        nu = normalize_url(u)
        if nu not in seen:
            seen.add(nu)
            out.append(u)
    return out


def guess_platform(text: str, url: str) -> str:
    hay = f"{text} {url}".lower()
    for name in ["upwork", "freelancer", "fiverr", "linkedin", "indeed", "remoteok", "weworkremotely", "wellfound", "telegram"]:
        if name in hay:
            return name.capitalize() if name != "linkedin" else "LinkedIn"
    return "Other"


def classify_track(text: str) -> str:
    t = (text or "").lower()
    scores = {
        "fullstack-web": ["next.js", "nextjs", "react", "typescript", "frontend", "full stack", "fastapi", "supabase", "postgres", "api", "dashboard", "web app"],
        "ai-ml-data": ["machine learning", "ml", "deep learning", "data analysis", "pandas", "llm", "rag", "ai agent", "prompt", "nlp", "computer vision"],
        "video-editing": ["video editor", "video editing", "shorts", "reels", "tiktok", "youtube", "capcut", "premiere", "motion graphics", "faceless"],
        "qa-testing": ["qa", "tester", "test cases", "manual testing", "bug report", "regression", "usability", "quality assurance"],
        "general-gigs": ["data entry", "virtual assistant", "annotation", "research assistant", "admin support", "lead generation"],
    }
    best_track, best_score = "general-gigs", 0
    for track, kws in scores.items():
        score = sum(1 for kw in kws if kw in t)
        if score > best_score:
            best_track, best_score = track, score
    return best_track


def fetch_imap_jobs_and_priority() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    host = os.getenv("IMAP_HOST")
    user = os.getenv("IMAP_USER")
    password = os.getenv("IMAP_PASS")
    mailbox = os.getenv("IMAP_MAILBOX", "INBOX")
    if not (host and user and password):
        warn("IMAP env vars not fully set (IMAP_HOST/IMAP_USER/IMAP_PASS). Skipping email fetch.")
        return [], []

    jobs: list[dict[str, str]] = []
    priority: list[dict[str, str]] = []
    try:
        M = imaplib.IMAP4_SSL(host)
        M.login(user, password)
    except Exception as e:
        warn(f"IMAP login failed: {e}")
        return [], []

    def scan_labels(labels: list[str], kind: str):
        for label in labels:
            # try label as mailbox/label; fallback to INBOX search by header/subject
            selected = False
            for mbox in [label, mailbox]:
                try:
                    typ, _ = M.select(f'"{mbox}"' if " " in mbox else mbox, readonly=True)
                    if typ == "OK":
                        selected = True
                        break
                except Exception:
                    continue
            if not selected:
                warn(f"Could not select mailbox/label '{label}'.")
                continue
            try:
                typ, data = M.search(None, "UNSEEN")
                if typ != "OK":
                    continue
                ids = (data[0] or b"").split()[-MAX_ITEMS:]
                for msg_id in ids:
                    typ, msg_data = M.fetch(msg_id, "(RFC822)")
                    if typ != "OK" or not msg_data or not msg_data[0]:
                        continue
                    raw = msg_data[0][1]
                    msg = email.message_from_bytes(raw)
                    subject = decode_mime(msg.get("Subject"))
                    sender = decode_mime(msg.get("From"))
                    body = extract_body(msg)
                    text = f"{subject}\n{body}"
                    urls = extract_urls(text)
                    if kind == "job":
                        url = urls[0] if urls else ""
                        jobs.append({
                            "Date": now_date(),
                            "Skill Track": classify_track(text),
                            "Platform": guess_platform(f"{sender} {subject}", url),
                            "Job Title": clean_text(subject, 140) or "(no subject)",
                            "Job URL": url,
                            "Description": clean_text(body or subject, 500),
                            "Match Score": "",
                            "Missing Requirements": "",
                            "Tailored Cover Letter": "",
                            "Status": "New",
                        })
                    else:
                        priority.append({
                            "id": msg_id.decode(errors="ignore"),
                            "from": clean_text(sender, 120),
                            "subject": clean_text(subject, 180),
                            "snippet": clean_text(body or subject, 300),
                            "suggested_action": "",
                            "received_at": decode_mime(msg.get("Date")),
                        })
            except Exception as e:
                warn(f"Error scanning '{label}': {e}")

    try:
        scan_labels(JOB_LABELS, "job")
        scan_labels(PRIORITY_LABELS, "priority")
        M.logout()
    except Exception as e:
        warn(f"IMAP session error: {e}")
    return jobs, priority


def parse_feed(url: str) -> list[dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (life-agent)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    # Telegram public preview is HTML; RSS/Atom is XML
    ctype = (resp.headers.get("content-type") or "").lower()
    text = data.decode("utf-8", errors="replace")
    if "xml" not in ctype and not text.lstrip().startswith("<?xml") and "<rss" not in text[:500].lower() and "<feed" not in text[:500].lower():
        return parse_telegram_preview(url, text)
    root = ET.fromstring(data)
    items: list[dict[str, str]] = []
    # RSS
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        items.append({"title": title, "url": link, "desc": desc})
    # Atom
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for entry in root.findall(".//a:entry", ns):
        title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        link_el = entry.find("a:link[@rel='alternate']", ns) or entry.find("a:link", ns)
        link = (link_el.get("href") if link_el is not None else "").strip()
        desc = (entry.findtext("a:summary", default="", namespaces=ns) or entry.findtext("a:content", default="", namespaces=ns) or "").strip()
        items.append({"title": title, "url": link, "desc": desc})
    return items


def parse_telegram_preview(channel_url: str, html: str) -> list[dict[str, str]]:
    # lightweight extraction of message text + links from t.me/s/<channel>
    items = []
    # messages appear as <div class="tgme_widget_message_text ..."> ... </div>
    blocks = re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', html, flags=re.S|re.I)
    # also capture message links
    msg_links = re.findall(r'data-post="[^"]+"|href="(https://t\.me/[^"/]+/\d+)"', html)
    # Build rough items from blocks
    link_iter = iter([m for m in re.findall(r'href="(https://t\.me/[^"/]+/\d+)"', html)])
    for block in blocks[:MAX_ITEMS]:
        text = clean_text(block, 400)
        if not text:
            continue
        url = next(link_iter, channel_url)
        title = text[:100]
        items.append({"title": title, "url": url, "desc": text})
    return items


def fetch_feed_jobs() -> list[dict[str, str]]:
    if not FEEDS_FILE.exists():
        warn(f"Feeds file not found: {FEEDS_FILE}. Skipping feeds.")
        return []
    jobs = []
    for raw in FEEDS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            items = parse_feed(line)
            count = 0
            for it in items[:MAX_ITEMS]:
                url = (it.get("url") or "").strip()
                title = clean_text(it.get("title") or "Feed item", 140)
                desc = clean_text(it.get("desc") or title, 500)
                text = f"{title} {desc}"
                if not url:
                    continue
                jobs.append({
                    "Date": now_date(),
                    "Skill Track": classify_track(text),
                    "Platform": guess_platform(text, url),
                    "Job Title": title,
                    "Job URL": url,
                    "Description": desc,
                    "Match Score": "",
                    "Missing Requirements": "",
                    "Tailored Cover Letter": "",
                    "Status": "New",
                })
                count += 1
            log(f"Feed ok: {line} ({count} items)")
        except Exception as e:
            warn(f"Feed failed {line}: {e}")
    return jobs


def merge_new_jobs(existing: list[dict[str, str]], incoming: list[dict[str, str]]) -> tuple[list[dict[str, str]], int]:
    seen = existing_job_urls(existing)
    added = 0
    for row in incoming:
        url = normalize_url(row.get("Job URL") or "")
        if not url:
            # no URL: keep only if not obvious duplicate by title+platform
            key = normalize_url((row.get("Platform","") + "|" + row.get("Job Title","" )).lower())
            if key in seen:
                continue
            seen.add(key)
            existing.append(row)
            added += 1
            continue
        if url in seen:
            continue
        seen.add(url)
        row["Job URL"] = url
        existing.append(row)
        added += 1
    return existing, added


def load_daily_emails() -> list[dict[str, str]]:
    if not DAILY_EMAILS_JSON.exists():
        return []
    try:
        data = json.loads(DAILY_EMAILS_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as e:
        warn(f"Could not read {DAILY_EMAILS_JSON}: {e}. Starting fresh.")
        return []


def save_daily_emails(items: list[dict[str, str]]) -> None:
    DAILY_EMAILS_JSON.parent.mkdir(parents=True, exist_ok=True)
    DAILY_EMAILS_JSON.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    log("Starting fetch")
    existing = read_csv_rows(JOB_TRACKER)
    # ensure headers exist
    if not existing and not JOB_TRACKER.exists():
        write_csv_rows(JOB_TRACKER, [], JOB_HEADERS)
        existing = []

    imap_jobs, priority = fetch_imap_jobs_and_priority()
    feed_jobs = fetch_feed_jobs()
    all_new = (imap_jobs + feed_jobs)[:MAX_ITEMS * 2]

    merged, added = merge_new_jobs(existing, all_new)
    # normalize rows to headers
    for r in merged:
        for h in JOB_HEADERS:
            r.setdefault(h, "")
    write_csv_rows(JOB_TRACKER, merged, JOB_HEADERS)
    log(f"Job tracker updated: +{added} new rows (total {len(merged)})")

    existing_emails = load_daily_emails()
    # dedupe by subject+from+snippet
    seen = {((e.get('from',''), e.get('subject',''), e.get('snippet',''))) for e in existing_emails}
    new_priority = []
    for p in priority:
        key = (p.get('from',''), p.get('subject',''), p.get('snippet',''))
        if key in seen:
            continue
        seen.add(key)
        new_priority.append(p)
    combined = (existing_emails + new_priority)[-MAX_ITEMS:]
    save_daily_emails(combined)
    log(f"Daily emails updated: +{len(new_priority)} (total {len(combined)})")

    log("Done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
