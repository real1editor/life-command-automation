import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eat_schedule as eat
import fetch_inputs as fi
import handle_telegram_callback as cb
import morning_command as mc
import publish_buffer as pb
import send_telegram as st
import social_draft_studio as sds


class FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


ATOM_FEED = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Python 3.14 release</title>
    <link rel="alternate" href="https://example.com/python-314"/>
  </entry>
</feed>
"""

CONTENT_HEADER = (
    "Date,Skill Track,Topic or Certificate,Reference URL,LinkedIn Draft,"
    "IG_TikTok Caption,Telegram Text,Buffer Status,Status\n"
)


class Batch3Tests(unittest.TestCase):
    def test_atom_release_feed_is_parsed(self):
        old = sds.urllib.request.urlopen
        sds.urllib.request.urlopen = lambda req, timeout=12: FakeResp(ATOM_FEED)
        try:
            signals = sds.read_feed_signals(["https://example.com/releases.atom"])
        finally:
            sds.urllib.request.urlopen = old
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["text"], "Python 3.14 release")
        self.assertEqual(signals[0]["url"], "https://example.com/python-314")

    def test_social_skip_callback_marks_skipped_not_published(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-20,ai-ml-data,Skip me topic,,li,ig,Telegram skip text,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            row = {
                "Date": "2026-12-20",
                "Topic or Certificate": "Skip me topic",
                "Telegram Text": "Telegram skip text",
            }
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": key}}}), encoding="utf-8")
            old_q, old_s, old_r = cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT
            cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT = queue, state, root
            try:
                self.assertTrue(cb.handle_social("skip", sid))
                rows = cb.read_csv(queue)
                self.assertEqual(rows[0]["Status"], "Skipped")
                self.assertEqual(rows[0]["Buffer Status"], "Skipped")
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT = old_q, old_s, old_r

    def test_social_buttons_include_approve_and_skip(self):
        kb = json.dumps(st.social_keyboard("abc123"))
        self.assertIn("social:approve:abc123", kb)
        self.assertIn("social:skip:abc123", kb)
        self.assertIn("social:rewrite:abc123", kb)

    def test_telegram_draft_text_is_stripped_of_markdown(self):
        raw = "## Heading\n\n**Bold** claim with __underline__ markers"
        cleaned = st.sanitize_telegram_text(raw)
        self.assertNotIn("##", cleaned)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("__", cleaned)
        self.assertIn("Heading", cleaned)

    def test_hq_preview_has_hook_visual_notes_and_approve_skip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            cfg = root / "data/social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "tg", "kind": "telegram_channel", "handle": "@testhandle"}
            ]}), encoding="utf-8")
            queue = root / "data/content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-20,python-automation,HQ preview topic,,li,ig,## raw heading **bold**,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            captured = {}

            def fake_send(text, chat_id=None, reply_markup=None):
                captured["text"] = text
                captured["chat_id"] = chat_id
                captured["reply_markup"] = reply_markup
                return True

            old_send, old_q, old_s = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            old_hq = os.environ.get("TELEGRAM_HQ_CHAT_ID")
            old_cfg = os.environ.get("SOCIAL_CHANNELS_FILE")
            old_name = os.environ.get("TELEGRAM_CHANNEL_NAME")
            old_direct = os.environ.get("TELEGRAM_AI_POST_DIRECT")
            st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = fake_send, queue, root / "data/.telegram_state.json"
            os.environ["TELEGRAM_HQ_CHAT_ID"] = "-1005664780089"
            os.environ["SOCIAL_CHANNELS_FILE"] = str(cfg)
            os.environ.pop("TELEGRAM_CHANNEL_NAME", None)
            os.environ["TELEGRAM_AI_POST_DIRECT"] = "false"
            try:
                st.send_content()
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_q, old_s
                for k, v in (("TELEGRAM_HQ_CHAT_ID", old_hq), ("SOCIAL_CHANNELS_FILE", old_cfg), ("TELEGRAM_CHANNEL_NAME", old_name), ("TELEGRAM_AI_POST_DIRECT", old_direct)):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            text = captured.get("text", "")
            self.assertEqual(captured.get("chat_id"), "-1005664780089")
            self.assertIn("Target: @testhandle", text)
            self.assertIn("Hook:", text)
            self.assertIn("Visual:", text)
            kb = json.dumps(captured.get("reply_markup"))
            self.assertIn("social:approve", kb)
            self.assertIn("social:skip", kb)

    def _write_queue(self, root: Path) -> Path:
        queue = root / "data/content-queue.csv"
        queue.write_text(
            CONTENT_HEADER
            + "2026-12-20,ai-ml-data,Buffer topic,,LinkedIn body,ig,TG body,NotQueued,Drafted\n",
            encoding="utf-8",
        )
        return queue

    def test_config_loaded_with_example_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "social-channels.example.json").write_text(json.dumps({"channels": [
                {"id": "b1", "kind": "buffer", "channel_id": "chan1", "platform": "linkedin"}
            ]}), encoding="utf-8")
            old = pb.SOCIAL_CHANNELS_FILE
            pb.SOCIAL_CHANNELS_FILE = root / "social-channels.json"
            try:
                targets = pb.load_social_channels()
            finally:
                pb.SOCIAL_CHANNELS_FILE = old
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]["channel_id"], "chan1")

    def test_draft_only_env_beats_queue_mode(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            cfg = root / "data/social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "b1", "kind": "buffer", "channel_id": "chan1", "platform": "linkedin", "mode": "queue"}
            ]}), encoding="utf-8")
            queue = self._write_queue(root)
            calls = []

            def fake_create(api_key, channel_id, text, *, draft_only=True):
                calls.append((channel_id, draft_only))
                return True, "post1", "draft"

            old_c = pb.create_post
            old_q, old_s, old_cfg = pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE
            old_key = os.environ.get("BUFFER_API_KEY")
            old_flag = os.environ.get("BUFFER_DRAFT_ONLY")
            pb.create_post = fake_create
            pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = queue, root / "data/.buffer_state.json", cfg
            os.environ["BUFFER_API_KEY"] = "test-key"
            os.environ.pop("BUFFER_DRAFT_ONLY", None)
            try:
                pb.main()
                rows = pb.read_csv(queue)
            finally:
                pb.create_post = old_c
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_q, old_s, old_cfg
                if old_key is None:
                    os.environ.pop("BUFFER_API_KEY", None)
                else:
                    os.environ["BUFFER_API_KEY"] = old_key
                if old_flag is not None:
                    os.environ["BUFFER_DRAFT_ONLY"] = old_flag
            self.assertEqual(calls, [("chan1", True)])
            self.assertEqual(rows[0]["Status"], "DraftedInBuffer")
            self.assertTrue(rows[0]["Buffer Status"].startswith("Drafted:"))

    def test_partial_failure_does_not_duplicate_succeeded_target(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            cfg = root / "data/social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "b1", "kind": "buffer", "channel_id": "chan1", "platform": "linkedin"},
                {"id": "b2", "kind": "buffer", "channel_id": "chan2", "platform": "linkedin"},
            ]}), encoding="utf-8")
            queue = self._write_queue(root)
            calls = []
            fail = {"on": True}

            def fake_create(api_key, channel_id, text, *, draft_only=True):
                calls.append(channel_id)
                if channel_id == "chan2" and fail["on"]:
                    return False, "boom", "error"
                return True, f"post-{channel_id}", "draft"

            old_c = pb.create_post
            old_q, old_s, old_cfg = pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE
            old_key = os.environ.get("BUFFER_API_KEY")
            pb.create_post = fake_create
            pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = queue, root / "data/.buffer_state.json", cfg
            os.environ["BUFFER_API_KEY"] = "test-key"
            try:
                pb.main()
                state_path = root / "data/.buffer_state.json"
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(len(state.get("row_targets") or {}), 1)
                # Simulate a fresh CI runner: local state file is gitignored/lost.
                state_path.unlink()
                fail["on"] = False
                pb.main()
                rows = pb.read_csv(queue)
            finally:
                pb.create_post = old_c
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_q, old_s, old_cfg
                if old_key is None:
                    os.environ.pop("BUFFER_API_KEY", None)
                else:
                    os.environ["BUFFER_API_KEY"] = old_key
            self.assertEqual(calls.count("chan1"), 1)
            self.assertEqual(calls.count("chan2"), 2)
            self.assertEqual(rows[0]["Status"], "DraftedInBuffer")
            self.assertIn("post-chan1", rows[0]["Buffer Status"])
            self.assertIn("post-chan2", rows[0]["Buffer Status"])

    def test_skipped_rows_are_not_buffer_eligible(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-20,ai-ml-data,Skipped topic,,li,ig,tg,NotQueued,Skipped\n",
                encoding="utf-8",
            )
            calls = []

            def fake_create(*a, **kw):
                calls.append(a)
                return True, "p", "draft"

            old_c = pb.create_post
            old_q, old_s, old_cfg = pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE
            old_key = os.environ.get("BUFFER_API_KEY")
            pb.create_post = fake_create
            pb.CONTENT_QUEUE, pb.STATE_FILE = queue, root / "data/.buffer_state.json"
            pb.SOCIAL_CHANNELS_FILE = root / "nonexistent.json"
            os.environ["BUFFER_API_KEY"] = "test-key"
            try:
                os.environ["BUFFER_CHANNEL_IDS"] = "chanX"
                pb.main()
            finally:
                pb.create_post = old_c
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_q, old_s, old_cfg
                os.environ.pop("BUFFER_CHANNEL_IDS", None)
                if old_key is None:
                    os.environ.pop("BUFFER_API_KEY", None)
                else:
                    os.environ["BUFFER_API_KEY"] = old_key
            self.assertEqual(calls, [])


    def test_skip_refuses_row_already_drafted_in_buffer(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(
                CONTENT_HEADER
                + "2026-12-20,ai-ml-data,Buffer topic,,li,ig,tg,Drafted:b1=post1:draft,DraftedInBuffer\n",
                encoding="utf-8",
            )
            row = {"Date": "2026-12-20", "Topic or Certificate": "Buffer topic", "Telegram Text": "tg"}
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": key}}}), encoding="utf-8")
            old_q, old_s, old_r = cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT
            cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT = queue, state, root
            try:
                self.assertFalse(cb.handle_social("skip", sid))
                rows = cb.read_csv(queue)
                self.assertEqual(rows[0]["Status"], "DraftedInBuffer")
                self.assertIn("post1", rows[0]["Buffer Status"])
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.ROOT = old_q, old_s, old_r

    def test_public_sourcing_is_external_only_and_no_personal_readers(self):
        self.assertTrue(sds.is_external_http_url("https://github.blog/feed/"))
        self.assertFalse(sds.is_external_http_url("data/activity-log.csv"))
        self.assertFalse(sds.is_external_http_url("data/daily_emails.json"))
        self.assertFalse(sds.is_external_http_url("C:/private/calendar.ics"))
        self.assertFalse(hasattr(sds, "read_activity_signals"))
        self.assertFalse(hasattr(sds, "read_report_signals"))


    def test_target_handle_defaults_to_as_hakimo_and_env_wins(self):
        with tempfile.TemporaryDirectory() as td:
            old_name = os.environ.get("TELEGRAM_CHANNEL_NAME")
            old_cfg = os.environ.get("SOCIAL_CHANNELS_FILE")
            os.environ.pop("TELEGRAM_CHANNEL_NAME", None)
            os.environ["SOCIAL_CHANNELS_FILE"] = str(Path(td) / "social-channels.json")
            try:
                self.assertEqual(st._social_target_name(), "@as_hakimo")
                os.environ["TELEGRAM_CHANNEL_NAME"] = "@custom_channel"
                self.assertEqual(st._social_target_name(), "@custom_channel")
            finally:
                for k, v in (("TELEGRAM_CHANNEL_NAME", old_name), ("SOCIAL_CHANNELS_FILE", old_cfg)):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Batch3MorningFlashTests(unittest.TestCase):
    def test_eat_window_routing_morning_flash_night_mute(self):
        # 05:30 EAT = 02:30 UTC -> morning
        self.assertEqual(eat.eat_window(datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)), "morning")
        # 13:30 EAT = 10:30 UTC -> flash
        self.assertEqual(eat.eat_window(datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc)), "flash")
        # 21:30 EAT = 18:30 UTC -> night_mute
        self.assertEqual(eat.eat_window(datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)), "night_mute")
        # 04:55 EAT (01:55 UTC cron) is still night mute, with a 300s pre-window wait.
        early = datetime(2026, 12, 20, 1, 55, tzinfo=timezone.utc)
        self.assertEqual(eat.eat_window(early), "night_mute")
        self.assertEqual(eat.morning_pre_window_wait(early), 300)
        self.assertTrue(eat.quiet_hours_blocked(early))
        self.assertFalse(eat.quiet_hours_blocked(datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)))

    def test_audio_allowed_only_in_morning_window_first_run(self):
        morning = datetime(2026, 12, 20, 2, 15, tzinfo=timezone.utc)
        flash = datetime(2026, 12, 20, 10, 15, tzinfo=timezone.utc)
        self.assertTrue(eat.should_send_audio("morning", morning, enabled=True))
        self.assertFalse(eat.should_send_audio("morning", morning, enabled=False))
        self.assertFalse(eat.should_send_audio("morning", morning, enabled=True, is_retry=True))
        self.assertFalse(eat.should_send_audio("flash", flash, enabled=True))
        self.assertFalse(eat.should_send_audio("morning", flash, enabled=True))

    def test_idempotent_same_day_morning_guard(self):
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / ".last-morning-run"
            state = {}
            self.assertFalse(mc.morning_already_sent("2026-12-20", marker, state))
            mc.mark_morning_sent("2026-12-20", marker, state)
            self.assertTrue(mc.morning_already_sent("2026-12-20", marker, state))
            self.assertFalse(mc.morning_already_sent("2026-12-21", marker, {}))


    def test_telegram_preview_parser_uses_data_post_and_links(self):
        html = (
            '<div class="tgme_widget_message" data-post="one_jobs/101">'
            '<div class="tgme_widget_message_text js-message_text">Hiring: Python developer<br/>Apply: '
            '<a href="https://example.com/apply/101">link</a></div></div>'
            '<div class="tgme_widget_message" data-post="one_jobs/102">'
            '<div class="tgme_widget_message_text">Need Next.js dev <a href="https://example.com/j/102">apply</a></div></div>'
        )
        items = fi.parse_telegram_preview("https://t.me/s/one_jobs", html)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["url"], "https://t.me/one_jobs/101")
        self.assertEqual(items[1]["url"], "https://t.me/one_jobs/102")
        self.assertIn("Python developer", items[0]["desc"])
        self.assertIn("https://example.com/apply/101", items[0]["desc"])

    def test_telegram_channels_deduped_and_rotating_cursor_cap(self):
        cfg = json.loads((ROOT / "data/job-sources.example.json").read_text(encoding="utf-8"))
        raw = cfg["telegram_channels"]["channels"]
        with_dupes = list(raw) + [raw[0], {"handle": "@" + raw[1]["handle"]}]
        unique = fi.dedupe_telegram_channels(with_dupes)
        self.assertEqual(len(unique), 42)
        self.assertGreaterEqual(len(unique), 41)
        handles = [c["handle"].lower() for c in unique]
        self.assertEqual(len(handles), len(set(handles)))
        cap = int(cfg["telegram_channels"]["max_channels_per_run"])
        self.assertEqual(cap, 12)
        cursor = 0
        seen = set()
        for _ in range(4):
            batch, cursor = fi.select_rotating_telegram_channels(unique, cursor, cap)
            self.assertLessEqual(len(batch), cap)
            for ch in batch:
                seen.add(ch["handle"].lower())
        self.assertEqual(len(seen), len(unique))

    def test_low_roi_optional_separation_in_platform_radar(self):
        cfg = json.loads((ROOT / "data/job-sources.example.json").read_text(encoding="utf-8"))
        split = mc.split_platform_radar(cfg)
        low_ids = {str(p.get("id")) for p in split["low_roi_optional"]}
        self.assertEqual(low_ids, {"paidwork", "cpx-research", "surveoo"})
        high_ids = {str(p.get("id")) for g in split["groups"] for p in g["platforms"]}
        self.assertTrue(high_ids.isdisjoint(low_ids))
        self.assertIn("telega-io", high_ids)
        self.assertIn("utest", high_ids)
        for g in split["groups"]:
            for p in g["platforms"]:
                self.assertNotIn("low_roi_optional", p.get("tags") or [])


    def test_gmail_four_bucket_classifier_strict(self):
        cases = [
            ({"from": "Telega.io", "subject": "New order for @sarfzmp", "snippet": "Channel order"}, "MONEY_CLIENT"),
            ({"from": "EDGE Program", "subject": "New task assigned", "snippet": "R&D Group task"}, "MONEY_CLIENT"),
            ({"from": "Upwork", "subject": "Interview invitation: Next.js", "snippet": "Assessment due tomorrow"}, "INTERVIEW_INVITE"),
            ({"from": "Coursera", "subject": "Your certification scholarship", "snippet": "Fellowship"}, "LEARNING_GRANT"),
            ({"from": "Bank", "subject": "Payment receipt", "snippet": "Receipt for payment"}, "NOISE_DROP"),
            ({"from": "LinkedIn", "subject": "Verify your new device", "snippet": "security alert 2FA"}, "NOISE_DROP"),
            ({"from": "News", "subject": "Weekly newsletter sale", "snippet": "unsubscribe"}, "NOISE_DROP"),
            ({"from": "X", "subject": "Random note", "snippet": "nothing relevant"}, "NOISE_DROP"),
        ]
        for item, expected in cases:
            self.assertEqual(fi.classify_gmail_item(item), expected, item["subject"])


    def test_flash_trigger_threshold_score8_or_urgent_gmail_only(self):
        now_flash = datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc)
        now_night = datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)
        rows = [
            {"Job Title": "Score 8 role", "Job URL": "https://example.com/j/8", "Platform": "Upwork", "Match Score": "8", "Status": "Drafted", "Skill Track": "fullstack-web"},
            {"Job Title": "Score 7 role", "Job URL": "https://example.com/j/7", "Platform": "Upwork", "Match Score": "7", "Status": "Drafted", "Skill Track": "fullstack-web"},
        ]
        noise = [{"from": "Bank", "subject": "Payment receipt", "snippet": "receipt"}]
        trig = mc.evaluate_flash_triggers(rows, noise, {}, now=now_flash)
        self.assertTrue(trig["alert"])
        self.assertEqual([j["title"] for j in trig["jobs"]], ["Score 8 role"])
        self.assertEqual(trig["gmails"], [])
        # Night mute: no alert even with score 8.
        self.assertFalse(mc.evaluate_flash_triggers(rows, noise, {}, now=now_night)["alert"])
        # Only score 7 + noise => silent.
        self.assertFalse(mc.evaluate_flash_triggers(rows[1:], noise, {}, now=now_flash)["alert"])
        # Urgent Gmail alone triggers.
        urgent = [{"from": "Telega.io", "subject": "New order for @sarfzmp", "snippet": "order"}]
        self.assertTrue(mc.evaluate_flash_triggers([], urgent, {}, now=now_flash)["alert"])


    def test_flash_run_sends_silent_cards_and_dedupes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            tracker = root / "data/job-tracker.csv"
            tracker.write_text(
                "Date,Skill Track,Platform,Job Title,Job URL,Description,Match Score,Missing Requirements,Tailored Cover Letter,Status\n"
                "2026-12-20,fullstack-web,Upwork,High score role,https://example.com/j/8,desc,8,None,Draft, Drafted\n",
                encoding="utf-8",
            )
            emails = root / "data/daily_emails.json"
            emails.write_text(json.dumps([
                {"from": "Telega.io", "subject": "New order for @sarfzmp", "snippet": "order"},
                {"from": "Bank", "subject": "Payment receipt", "snippet": "receipt"},
            ]), encoding="utf-8")
            old = (mc.JOB_TRACKER, mc.DAILY_EMAILS, st.STATE_FILE)
            mc.JOB_TRACKER, mc.DAILY_EMAILS = tracker, emails
            st.STATE_FILE = root / "data/.telegram_state.json"
            calls = []
            def fake_send(text, **kw):
                calls.append((text, kw))
                return True
            try:
                mc.run_flash(now=datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc), send_fn=fake_send)
                self.assertTrue(calls)
                self.assertTrue(all(kw.get("disable_notification") is True for _, kw in calls))
                joined = "\n".join(t for t, _ in calls)
                self.assertIn("High score role", joined)
                self.assertIn("New order for @sarfzmp", joined)
                self.assertNotIn("Payment receipt", joined)
                calls.clear()
                mc.run_flash(now=datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc), send_fn=fake_send)
                self.assertEqual(calls, [])
            finally:
                mc.JOB_TRACKER, mc.DAILY_EMAILS, st.STATE_FILE = old


    def test_run_morning_duplicate_same_eat_date_never_double_sends(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            marker = root / "data/.last-morning-run"
            empty_jobs, empty_emails, empty_content = root / "data/jobs.csv", root / "data/emails.json", root / "data/content.csv"
            empty_jobs.write_text("Job Title,Status,Match Score\n", encoding="utf-8")
            empty_emails.write_text("[]", encoding="utf-8")
            empty_content.write_text("Topic or Certificate,Status\n", encoding="utf-8")
            old = (mc.MORNING_MARKER, st.STATE_FILE, mc.JOB_TRACKER, mc.DAILY_EMAILS, mc.CONTENT_QUEUE)
            mc.MORNING_MARKER, st.STATE_FILE = marker, root / "data/.telegram_state.json"
            mc.JOB_TRACKER, mc.DAILY_EMAILS, mc.CONTENT_QUEUE = empty_jobs, empty_emails, empty_content
            calls = []
            def fake_send(text, **kw):
                calls.append(text)
                return True
            try:
                now = datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)  # 05:30 EAT
                mc.run_morning(now=now, wait=False, send_fn=fake_send, send_content_fn=lambda **kw: 0)
                self.assertEqual(len(calls), 1)
                self.assertTrue(marker.exists())
                mc.run_morning(now=now, wait=False, send_fn=fake_send, send_content_fn=lambda **kw: 0)
                self.assertEqual(len(calls), 1)  # duplicate suppressed
            finally:
                mc.MORNING_MARKER, st.STATE_FILE, mc.JOB_TRACKER, mc.DAILY_EMAILS, mc.CONTENT_QUEUE = old


    def test_run_morning_refuses_flash_and_night_windows(self):
        calls = []
        def fake_send(text, **kw):
            calls.append(text)
            return True
        mc.run_morning(now=datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc), wait=False, send_fn=fake_send, send_content_fn=lambda **kw: 0)
        mc.run_morning(now=datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc), wait=False, send_fn=fake_send, send_content_fn=lambda **kw: 0)
        self.assertEqual(calls, [])


    def test_direct_telegram_publish_default_off_keeps_draft_approved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + "2026-12-20,ai-ml-data,Direct publish topic,,li,ig,TG direct text,NotQueued,Drafted\n", encoding="utf-8")
            row = {"Date": "2026-12-20", "Topic or Certificate": "Direct publish topic", "Telegram Text": "TG direct text"}
            sid = cb.short_id(cb._content_key(row))
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": cb._content_key(row)}}}), encoding="utf-8")
            calls = []
            old_q, old_s, old_open = cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            cb.urllib.request.urlopen = lambda *a, **k: calls.append(a)
            keys = ("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            os.environ.pop("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", None)
            os.environ.update({"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "@as_hakimo", "TELEGRAM_HQ_CHAT_ID": "-1005664780089"})
            try:
                self.assertTrue(cb.handle_social("approve", sid, "-1005664780089"))
                rows = cb.read_csv(queue)
                self.assertEqual(rows[0]["Status"], "Approved")
                self.assertEqual(rows[0]["Buffer Status"], "ApprovedByTelegram")
                self.assertEqual(calls, [])
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old_q, old_s, old_open
                for k, v in old_env.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


    def test_direct_telegram_publish_only_from_hq_when_opt_in(self):
        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok":true}'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + "2026-12-20,ai-ml-data,HQ publish topic,,li,ig,HQ direct text,NotQueued,Drafted\n", encoding="utf-8")
            row = {"Date": "2026-12-20", "Topic or Certificate": "HQ publish topic", "Telegram Text": "HQ direct text"}
            sid = cb.short_id(cb._content_key(row))
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": cb._content_key(row)}}}), encoding="utf-8")
            calls = []
            old_q, old_s, old_open = cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            cb.urllib.request.urlopen = lambda req, timeout=20: (calls.append(req), Resp())[1]
            keys = ("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            os.environ.update({"TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true", "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "@as_hakimo", "TELEGRAM_HQ_CHAT_ID": "-1005664780089"})
            try:
                self.assertTrue(cb.handle_social("approve", sid, "-1005664780089"))
                rows = cb.read_csv(queue)
                self.assertEqual(rows[0]["Status"], "Posted")
                self.assertEqual(rows[0]["Buffer Status"], "TelegramDirectPublished")
                self.assertEqual(len(calls), 1)
                body = calls[0].data.decode()
                self.assertIn("sendMessage", calls[0].full_url)
                self.assertIn("as_hakimo", body)
                self.assertIn("HQ+direct+text", body)
                self.assertNotIn("LinkedIn", body)
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old_q, old_s, old_open
                for k, v in old_env.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


    def test_direct_telegram_publish_ignores_non_hq_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + "2026-12-20,ai-ml-data,Non HQ topic,,li,ig,Non HQ text,NotQueued,Drafted\n", encoding="utf-8")
            row = {"Date": "2026-12-20", "Topic or Certificate": "Non HQ topic", "Telegram Text": "Non HQ text"}
            sid = cb.short_id(cb._content_key(row))
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": cb._content_key(row)}}}), encoding="utf-8")
            calls = []
            old_q, old_s, old_open = cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            cb.urllib.request.urlopen = lambda *a, **k: calls.append(a)
            keys = ("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            os.environ.update({"TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true", "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "@as_hakimo", "TELEGRAM_HQ_CHAT_ID": "-1005664780089"})
            try:
                self.assertTrue(cb.handle_social("approve", sid, "other-chat"))
                self.assertEqual(cb.read_csv(queue)[0]["Status"], "Approved")
                self.assertEqual(calls, [])
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old_q, old_s, old_open
                for k, v in old_env.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


    def test_callback_main_wires_hq_chat_for_repository_dispatch(self):
        class Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"ok":true}'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + "2026-12-20,ai-ml-data,Main topic,,li,ig,Main TG text,NotQueued,Drafted\n", encoding="utf-8")
            row = {"Date": "2026-12-20", "Topic or Certificate": "Main topic", "Telegram Text": "Main TG text"}
            sid = cb.short_id(cb._content_key(row))
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": cb._content_key(row)}}}), encoding="utf-8")
            old = (cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen)
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            cb.urllib.request.urlopen = lambda req, timeout=20: Resp()
            keys = ("CALLBACK_PAYLOAD_JSON", "CALLBACK_EVENT_NAME", "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            os.environ.update({"CALLBACK_PAYLOAD_JSON": json.dumps({"domain": "social", "action": "approve", "id": sid, "telegram": {"chat_id": "-1005664780089"}}), "CALLBACK_EVENT_NAME": "repository_dispatch", "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true", "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "@as_hakimo", "TELEGRAM_HQ_CHAT_ID": "-1005664780089"})
            try:
                self.assertEqual(cb.main(), 0)
                self.assertEqual(cb.read_csv(queue)[0]["Status"], "Posted")
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old
                for k, v in old_env.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


    def test_callback_main_blocks_direct_publish_on_workflow_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + "2026-12-20,ai-ml-data,Forge topic,,li,ig,Forge TG text,NotQueued,Drafted\n", encoding="utf-8")
            row = {"Date": "2026-12-20", "Topic or Certificate": "Forge topic", "Telegram Text": "Forge TG text"}
            sid = cb.short_id(cb._content_key(row))
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": cb._content_key(row)}}}), encoding="utf-8")
            calls = []
            old = (cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen)
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            cb.urllib.request.urlopen = lambda *a, **k: calls.append(a)
            keys = ("CALLBACK_PAYLOAD_JSON", "CALLBACK_EVENT_NAME", "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "TELEGRAM_HQ_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            os.environ.update({"CALLBACK_PAYLOAD_JSON": json.dumps({"domain": "social", "action": "approve", "id": sid, "telegram": {"chat_id": "-1005664780089"}}), "CALLBACK_EVENT_NAME": "workflow_dispatch", "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true", "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHANNEL_ID": "@as_hakimo", "TELEGRAM_HQ_CHAT_ID": "-1005664780089"})
            try:
                self.assertEqual(cb.main(), 0)
                self.assertEqual(cb.read_csv(queue)[0]["Status"], "Approved")
                self.assertEqual(calls, [])
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old
                for k, v in old_env.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


    def _run_send_content_case(self, queue_text, *, posted=None, env=None, **kwargs):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(CONTENT_HEADER + queue_text, encoding="utf-8")
            state = root / "data/.telegram_state.json"
            if posted:
                state.write_text(json.dumps({"posted_content": list(posted)}), encoding="utf-8")
            sent = []

            def fake_send(text, **send_kwargs):
                sent.append((text, send_kwargs))
                return True

            keys = (
                "TELEGRAM_HQ_CHAT_ID",
                "TELEGRAM_CHAT_ID",
                "TELEGRAM_DM_CHAT_ID",
                "TELEGRAM_WATCHDOG_CHAT_ID",
                "TELEGRAM_CHANNEL_ID",
            )
            old_env = {k: os.environ.get(k) for k in keys}
            old_send, old_queue, old_state = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            st.send_message = fake_send
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = state
            try:
                for k in keys:
                    os.environ.pop(k, None)
                os.environ.update(env or {})
                st.send_content(**kwargs)
                saved = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_queue, old_state
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            return sent, saved

    def test_content_include_drafted_previews_unposted_drafted_inbuffer_rows(self):
        posted_key = st._content_preview_key({
            "Date": "2026-12-19",
            "Topic or Certificate": "Posted drafted",
            "Telegram Text": "Posted drafted text",
        })
        sent, saved = self._run_send_content_case(
            "2026-12-18,ai-ml-data,Old drafted,,li,ig,Old drafted text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-19,ai-ml-data,Posted drafted,,li,ig,Posted drafted text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-20,ai-ml-data,Ready normal,,li,ig,Ready normal text,NotQueued,Ready\n"
            "2026-12-21,ai-ml-data,New drafted,,li,ig,New drafted text,Drafted:x=y:draft,DraftedInBuffer\n",
            posted=[posted_key],
            env={
                "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
                "TELEGRAM_CHAT_ID": "ai-space-chat",
                "TELEGRAM_DM_CHAT_ID": "my-life-agent-hq",
                "TELEGRAM_CHANNEL_ID": "as_hakimo-channel",
                "TELEGRAM_AI_POST_DIRECT": "false",
            },
            include_drafted=True,
        )
        texts = [t for t, _ in sent]
        self.assertEqual(len(texts), 3)
        self.assertTrue(any("Old drafted text" in t for t in texts))
        self.assertTrue(any("New drafted text" in t for t in texts))
        self.assertTrue(any("Ready normal text" in t for t in texts))
        self.assertFalse(any("Posted drafted text" in t for t in texts))
        self.assertTrue(all(kw.get("chat_id") == "-1005664780089" for _, kw in sent))
        self.assertEqual(len(saved.get("posted_content", [])), 4)

    def test_content_force_latest_selects_newest_drafted_rows_only(self):
        env = {
            "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
            "TELEGRAM_CHAT_ID": "ai-space-chat",
            "TELEGRAM_DM_CHAT_ID": "my-life-agent-hq",
            "TELEGRAM_CHANNEL_ID": "as_hakimo-channel",
            "TELEGRAM_AI_POST_DIRECT": "false",
        }
        queue_text = (
            "2026-12-18,ai-ml-data,Older one,,li,ig,Older one text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-19,ai-ml-data,Older two,,li,ig,Older two text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-21,ai-ml-data,Newest one,,li,ig,Newest one text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-20,ai-ml-data,Middle,,li,ig,Middle text,Drafted:x=y:draft,DraftedInBuffer\n"
            "2026-12-22,ai-ml-data,Ready row,,li,ig,Ready row text,NotQueued,Ready\n"
        )
        sent, saved = self._run_send_content_case(queue_text, env=env, force_latest=2)
        texts = [t for t, _ in sent]
        self.assertEqual(len(texts), 2)
        self.assertTrue(any("Newest one text" in t for t in texts))
        self.assertTrue(any("Middle text" in t for t in texts))
        self.assertFalse(any("Older one text" in t for t in texts))
        self.assertFalse(any("Older two text" in t for t in texts))
        self.assertFalse(any("Ready row text" in t for t in texts))
        self.assertTrue(all(kw.get("chat_id") == "-1005664780089" for _, kw in sent))
        self.assertEqual(len(saved.get("posted_content", [])), 2)

    def test_content_drafted_flags_still_refuse_non_hq_targets(self):
        queue_text = "2026-12-21,ai-ml-data,New drafted,,li,ig,New drafted text,Drafted:x=y:draft,DraftedInBuffer\n"
        for env in (
            {},
            {"TELEGRAM_HQ_CHAT_ID": "ai-space-chat", "TELEGRAM_CHAT_ID": "ai-space-chat"},
            {"TELEGRAM_HQ_CHAT_ID": "-1009999991908", "TELEGRAM_CHAT_ID": "ai-space-chat"},
            {"TELEGRAM_HQ_CHAT_ID": "my-life-agent-hq", "TELEGRAM_DM_CHAT_ID": "my-life-agent-hq"},
            {"TELEGRAM_HQ_CHAT_ID": "as_hakimo-channel", "TELEGRAM_CHANNEL_ID": "as_hakimo-channel"},
        ):
            with self.subTest(env=env):
                sent, _ = self._run_send_content_case(
                    queue_text, env=env, include_drafted=True, force_latest=1
                )
                self.assertEqual(sent, [])

    def test_content_cli_accepts_include_drafted_and_force_latest(self):
        import sys
        old_argv = sys.argv
        old_send_content = st.send_content
        calls = []
        st.send_content = lambda **kwargs: calls.append(kwargs) or 0
        try:
            sys.argv = ["send_telegram.py", "--mode", "content", "--include-drafted"]
            self.assertEqual(st.main(), 0)
            sys.argv = ["send_telegram.py", "--mode", "content", "--force-latest", "3"]
            self.assertEqual(st.main(), 0)
        finally:
            sys.argv = old_argv
            st.send_content = old_send_content
        self.assertEqual(calls[0], {"include_drafted": True, "force_latest": None})
        self.assertEqual(calls[1], {"include_drafted": False, "force_latest": 3})


if __name__ == "__main__":
    unittest.main()
