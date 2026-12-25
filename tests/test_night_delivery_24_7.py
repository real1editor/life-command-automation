import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eat_schedule as eat
import handle_telegram_callback as cb
import morning_command as mc
import send_telegram as st

# 20:00-05:00 EAT = 17:00-02:00 UTC
NIGHT = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)      # 21:30 EAT
PRE_DAWN = datetime(2026, 12, 21, 1, 55, tzinfo=timezone.utc)    # 04:55 EAT
MORNING = datetime(2026, 12, 21, 2, 30, tzinfo=timezone.utc)     # 05:30 EAT

AI_SPACE = "-1005632504727"
SOCIAL_HQ = "-1005664780089"
AI_POST = "-1006031780707"

CONTENT_HEADER = (
    "Date,Skill Track,Topic or Certificate,Reference URL,"
    "LinkedIn Draft,IG_TikTok Caption,Telegram Text,"
    "Buffer Status,Status\n"
)
JOB_HEADER = (
    "Date,Skill Track,Platform,Job Title,Job URL,Description,"
    "Match Score,Missing Requirements,Tailored Cover Letter,Status\n"
)

ENV_KEYS = (
    "TELEGRAM_HQ_CHAT_ID",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_DM_CHAT_ID",
    "TELEGRAM_WATCHDOG_CHAT_ID",
    "TELEGRAM_CHANNEL_ID",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE",
    "CALLBACK_PAYLOAD_JSON",
    "CALLBACK_EVENT_NAME",
    "RUN_MODE",
)


class _Resp:
    status = 200

    def __init__(self, body=b'{"ok":true,"result":{"message_id":1}}'):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


class NightDelivery24x7Tests(unittest.TestCase):
    def _env(self, updates=None):
        old = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        os.environ.update(updates or {})
        return old

    def _restore(self, old):
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # --- AI SPACE (-1005632504727): digests, job leads, check-ins 24/7 ---

    def test_ai_space_digest_delivers_immediately_during_night_mute(self):
        self.assertTrue(eat.quiet_hours_blocked(NIGHT))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            emails = root / "daily_emails.json"
            emails.write_text(
                json.dumps([
                    {"from": "Telega.io", "subject": "New order for @sarfzmp", "snippet": "Channel order"},
                ]),
                encoding="utf-8",
            )
            old_env = self._env({
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_CHAT_ID": AI_SPACE,
            })
            old_daily, old_state, old_open = (
                st.DAILY_EMAILS_JSON,
                st.STATE_FILE,
                st.urllib.request.urlopen,
            )
            st.DAILY_EMAILS_JSON = emails
            st.STATE_FILE = root / ".telegram_state.json"
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            try:
                st.send_digest(force=True, now=NIGHT)
            finally:
                st.DAILY_EMAILS_JSON, st.STATE_FILE, st.urllib.request.urlopen = (
                    old_daily,
                    old_state,
                    old_open,
                )
                self._restore(old_env)
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [AI_SPACE])

    def test_ai_space_job_lead_delivers_immediately_during_night_mute(self):
        self.assertTrue(eat.quiet_hours_blocked(PRE_DAWN))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracker = root / "job-tracker.csv"
            tracker.write_text(
                JOB_HEADER
                + "2026-12-20,ai-ml-data,Upwork,Night role,https://example.com/j/1,desc,"
                "8,None,Draft,Drafted\n",
                encoding="utf-8",
            )
            old_env = self._env({
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_CHAT_ID": AI_SPACE,
            })
            old_tracker, old_state, old_open = (
                st.JOB_TRACKER,
                st.STATE_FILE,
                st.urllib.request.urlopen,
            )
            st.JOB_TRACKER = tracker
            st.STATE_FILE = root / ".telegram_state.json"
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            try:
                st.send_jobs(now=PRE_DAWN)
            finally:
                st.JOB_TRACKER, st.STATE_FILE, st.urllib.request.urlopen = (
                    old_tracker,
                    old_state,
                    old_open,
                )
                self._restore(old_env)
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [AI_SPACE])
            self.assertIn("Night role", body["text"][0])

    def test_ai_space_focus_checkin_delivers_immediately_during_night_mute(self):
        self.assertTrue(eat.quiet_hours_blocked(NIGHT))
        with tempfile.TemporaryDirectory() as td:
            old_env = self._env({
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_CHAT_ID": AI_SPACE,
            })
            old_open, old_state = st.urllib.request.urlopen, st.STATE_FILE
            st.STATE_FILE = Path(td) / ".telegram_state.json"
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            try:
                st.send_focus("Focus Check-in (2026-12-20)\n#1: tiny step", now=NIGHT)
            finally:
                st.urllib.request.urlopen, st.STATE_FILE = old_open, old_state
                self._restore(old_env)
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [AI_SPACE])
            self.assertIn("Focus Check-in", body["text"][0])

    # --- Social HQ (-1005664780089): preview cards 24/7 ---

    def test_social_hq_preview_delivers_immediately_during_night_mute(self):
        self.assertTrue(eat.quiet_hours_blocked(NIGHT))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-21,ai-ml-data,Night preview topic,,li,ig,"
                "Night preview text,NotQueued,Ready\n",
                encoding="utf-8",
            )
            old_env = self._env({
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_HQ_CHAT_ID": SOCIAL_HQ,
                "TELEGRAM_CHAT_ID": AI_SPACE,
                "TELEGRAM_CHANNEL_ID": AI_POST,
            })
            old_q, old_state, old_open = (
                st.CONTENT_QUEUE,
                st.STATE_FILE,
                st.urllib.request.urlopen,
            )
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / ".telegram_state.json"
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            try:
                st.send_content(now=NIGHT)
            finally:
                st.CONTENT_QUEUE, st.STATE_FILE, st.urllib.request.urlopen = (
                    old_q,
                    old_state,
                    old_open,
                )
                self._restore(old_env)
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [SOCIAL_HQ])
            self.assertIn("social:approve", body["reply_markup"][0])
            self.assertIn("social:skip", body["reply_markup"][0])
            self.assertIn("social:rewrite", body["reply_markup"][0])
            # Privacy invariant: AI SPACE never receives social previews.
            self.assertNotIn(AI_SPACE, requests[0].data.decode("utf-8"))

    # --- AI post (@as_hakimo, -1006031780707): approved posts 24/7 ---

    def test_ai_post_approval_publishes_immediately_during_night_mute(self):
        self.assertTrue(eat.quiet_hours_blocked(NIGHT))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-20,ai-ml-data,Night publish topic,,li,ig,"
                "Approved night post,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            row = {
                "Date": "2026-12-20",
                "Topic or Certificate": "Night publish topic",
                "Telegram Text": "Approved night post",
            }
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / ".telegram_state.json"
            state.write_text(
                json.dumps({"social_action_map": {sid: {"key": key}}}),
                encoding="utf-8",
            )
            old_env = self._env({
                "CALLBACK_PAYLOAD_JSON": json.dumps({
                    "domain": "social",
                    "action": "approve",
                    "id": sid,
                    "telegram": {"chat_id": int(SOCIAL_HQ)},
                }),
                "CALLBACK_EVENT_NAME": "repository_dispatch",
                "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true",
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_HQ_CHAT_ID": SOCIAL_HQ,
                "TELEGRAM_CHANNEL_ID": AI_POST,
                "TELEGRAM_CHAT_ID": AI_SPACE,
            })
            old = (cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen)
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            requests = []
            cb.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            try:
                self.assertEqual(cb.main(), 0)
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old
                self._restore(old_env)
            rows = cb.read_csv(queue)
            self.assertEqual(rows[0]["Status"], "Posted")
            self.assertEqual(rows[0]["Buffer Status"], "TelegramDirectPublished")
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [AI_POST])
            self.assertEqual(body["text"], ["Approved night post"])
            self.assertNotIn(AI_SPACE, requests[0].data.decode("utf-8"))

    # --- Morning command briefing anchor remains intact ---

    def test_morning_command_briefing_still_runs_in_morning_window(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            marker = root / "data/.last-morning-run"
            empty_jobs = root / "data/jobs.csv"
            empty_emails = root / "data/emails.json"
            empty_content = root / "data/content.csv"
            empty_jobs.write_text("Job Title,Status,Match Score\n", encoding="utf-8")
            empty_emails.write_text("[]", encoding="utf-8")
            empty_content.write_text("Topic or Certificate,Status\n", encoding="utf-8")
            old = (
                mc.MORNING_MARKER,
                st.STATE_FILE,
                mc.JOB_TRACKER,
                mc.DAILY_EMAILS,
                mc.CONTENT_QUEUE,
            )
            mc.MORNING_MARKER = marker
            st.STATE_FILE = root / "data/.telegram_state.json"
            mc.JOB_TRACKER = empty_jobs
            mc.DAILY_EMAILS = empty_emails
            mc.CONTENT_QUEUE = empty_content
            calls = []

            def fake_send(text, **kw):
                calls.append(text)
                return True

            try:
                self.assertEqual(eat.eat_window(MORNING), "morning")
                mc.run_morning(now=MORNING, wait=False, send_fn=fake_send, send_content_fn=lambda **kw: 0)
                self.assertEqual(len(calls), 1)
                self.assertIn("MORNING COMMAND PACKAGE", calls[0])
            finally:
                (
                    mc.MORNING_MARKER,
                    st.STATE_FILE,
                    mc.JOB_TRACKER,
                    mc.DAILY_EMAILS,
                    mc.CONTENT_QUEUE,
                ) = old


if __name__ == "__main__":
    unittest.main()
