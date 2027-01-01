import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_inputs as fi
import handle_telegram_callback as cb
import publish_buffer as pb
import social_draft_studio as sds
import send_telegram as st


class Batch2Tests(unittest.TestCase):
    def test_non_job_prefilter_drops_security_newsletter_promo(self):
        self.assertEqual(fi.non_job_reason({"Job Title": "Please verify your new device", "Description": "security alert", "Job URL": "https://linkedin.com"}), "non-job-keyword")
        self.assertEqual(fi.non_job_reason({"Job Title": "Weekly newsletter: top deals", "Description": "Unsubscribe here", "Job URL": "https://example.com"}), "non-job-keyword")
        self.assertIsNone(fi.non_job_reason({"Job Title": "Python automation freelancer", "Description": "Need script to automate CSV and API", "Job URL": "https://example.com/job/1"}))

    def test_dedupe_key_and_merge(self):
        a = {"Job URL": "https://Example.com/jobs/123/?utm_source=x", "Job Title": "Python Automation", "Platform": "X"}
        b = {"Job URL": "https://example.com/jobs/123", "Job Title": "Python Automation ", "Platform": "X"}
        self.assertEqual(fi.dedupe_key(a["Job URL"], a["Job Title"], a["Platform"]), fi.dedupe_key(b["Job URL"], b["Job Title"], b["Platform"]))
        existing = [{"Job URL": "https://example.com/jobs/123", "Job Title": "Old", "Platform": "X"}]
        merged, added = fi.merge_new_jobs(existing, [b])
        self.assertEqual(added, 0)
        self.assertEqual(len(merged), 1)

    def test_score_job_tracks_and_proposal_gating(self):
        row = {
            "Job Title": "Need Next.js + TypeScript + Supabase dashboard",
            "Description": "Build a React dashboard with Supabase auth and Postgres. Clear scope and milestones.",
            "Job URL": "https://example.com/job/2",
            "Platform": "Upwork",
            "Skill Track": "",
        }
        score, missing, suggested = fi.score_job(row)
        self.assertGreaterEqual(score, 7)
        self.assertEqual(suggested, "fullstack-web")
        self.assertEqual(missing, "None")
        facts = {"fullstack-web": ["Built Next.js dashboard with Supabase auth in this repo."]}
        proposal = fi.build_grounded_proposal({**row, "Skill Track": "fullstack-web", "Match Score": str(score)}, facts)
        self.assertIn("Supabase", proposal)
        self.assertNotIn("10 years", proposal.lower())

    def test_callback_approve_skip_wiring(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            state = {
                "job_action_map": {
                    "abc123def4567890": {"key": "url:https://example.com/job/2", "legacy_key": "https://example.com/job/2"}
                }
            }
            (root / "data/.telegram_state.json").write_text(json.dumps(state), encoding="utf-8")
            tracker = root / "data/job-tracker.csv"
            tracker.write_text(
                "Date,Skill Track,Platform,Job Title,Job URL,Description,Match Score,Missing Requirements,Tailored Cover Letter,Status\n"
                "2026-01-01,fullstack-web,Upwork,Next.js dev,https://example.com/job/2,desc,8,None,Real proposal,Drafted\n",
                encoding="utf-8",
            )
            old_root = cb.ROOT
            old_state = cb.STATE_FILE
            old_tracker = cb.JOB_TRACKER
            cb.ROOT = root
            cb.STATE_FILE = root / "data/.telegram_state.json"
            cb.JOB_TRACKER = tracker
            try:
                self.assertTrue(cb.handle_job("approve", "abc123def4567890"))
                rows = cb.read_csv(tracker)
                self.assertEqual(rows[0]["Status"], "Approved")
                self.assertTrue(cb.handle_job("skip", "abc123def4567890"))
                rows = cb.read_csv(tracker)
                self.assertEqual(rows[0]["Status"], "Skipped")
            finally:
                cb.ROOT = old_root
                cb.STATE_FILE = old_state
                cb.JOB_TRACKER = old_tracker

    def test_buffer_draft_payload_mode(self):
        captured = {}
        def fake_gql(query, variables, api_key):
            captured["query"] = query
            captured["variables"] = variables
            return {"data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "post1", "status": "draft"}}}}
        old = pb.gql
        pb.gql = fake_gql
        try:
            ok, post_id, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertTrue(ok)
            self.assertEqual(post_id, "post1")
            self.assertEqual(status, "draft")
            inp = captured["variables"]["input"]
            self.assertEqual(inp["channelId"], "chan1")
            self.assertEqual(inp["schedulingType"], "automatic")
            self.assertEqual(inp["mode"], "addToQueue")
            self.assertTrue(inp.get("saveToDraft"))
            self.assertEqual(inp["text"], "hello")
            self.assertNotIn("idea", inp)
            query = captured["query"]
            self.assertIn("... on PostActionSuccess", query)
            self.assertIn("MutationError", query)
            self.assertNotIn("CreatePostSuccess", query)
            self.assertNotIn("... on Post {", query)
            self.assertNotIn("InvalidChannelError", query)
            self.assertNotIn("PaymentRequiredError", query)
        finally:
            pb.gql = old

    def test_buffer_create_post_typed_error_and_payload_validation(self):
        responses = [
            {"data": {"createPost": {"__typename": "InvalidInputError", "message": "Text is required"}}},
            {"data": None, "errors": [{"message": "GRAPHQL_VALIDATION_FAILED"}]},
        ]
        old = pb.gql
        try:
            pb.gql = lambda query, variables, api_key: responses[0]
            ok, info, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertFalse(ok)
            self.assertIn("Text is required", info)
            self.assertEqual(status, "invalidinputerror")

            pb.gql = lambda query, variables, api_key: responses[1]
            ok, info, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertFalse(ok)
            self.assertIn("GRAPHQL_VALIDATION_FAILED", info)
            self.assertEqual(status, "error")
        finally:
            pb.gql = old

    def test_buffer_create_post_success(self):
        """Test Buffer createPost success response."""
        old = pb.gql
        try:
            pb.gql = lambda query, variables, api_key: {
                "data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "post123", "status": "draft"}}}
            }
            ok, post_id, status = pb.create_post("key", "chan1", "hello world", draft_only=True)
            self.assertTrue(ok)
            self.assertEqual(post_id, "post123")
            self.assertEqual(status, "draft")
        finally:
            pb.gql = old

    def test_buffer_create_post_unauthorized(self):
        """Test Buffer createPost 401 Unauthorized error."""
        old = pb.gql
        try:
            pb.gql = lambda query, variables, api_key: {
                "data": {"createPost": {"__typename": "UnauthorizedError", "message": "Invalid API key"}}
            }
            ok, info, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertFalse(ok)
            self.assertIn("Invalid API key", info)
            self.assertEqual(status, "unauthorizederror")
        finally:
            pb.gql = old

    def test_buffer_create_post_generic_error(self):
        """Test Buffer createPost generic unexpected error."""
        old = pb.gql
        try:
            pb.gql = lambda query, variables, api_key: {
                "data": {"createPost": {"__typename": "UnexpectedError", "message": "Something went wrong"}}
            }
            ok, info, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertFalse(ok)
            self.assertIn("Something went wrong", info)
            self.assertEqual(status, "unexpectederror")
        finally:
            pb.gql = old

    def test_social_draft_studio_grounding_and_draft_only(self):
        """Drafts are grounded strictly in external tech feeds and never published."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "reports").mkdir()
            (root / "data/social-channels.json").write_text(json.dumps({
                "defaults": {"draft_only": True, "never_auto_publish": True, "max_posts_per_run": 1},
                "niche": {"keywords": ["Python", "automation"]},
                "sources": {
                    "niche_feeds": ["https://example.com/tech-feed.xml"],
                    "release_feeds": ["https://example.com/releases.atom"],
                },
            }), encoding="utf-8")
            # Personal/private files must never be read or leak into public drafts.
            (root / "data/daily_emails.json").write_text(json.dumps([
                {"subject": "PRIVATE_EMAIL_SENTINEL"}
            ]), encoding="utf-8")
            (root / "data/job-tracker.csv").write_text(
                "Date,Skill Track,Platform,Job Title\n2026-12-20,ai-ml-data,Upwork,PRIVATE_JOB_SENTINEL\n",
                encoding="utf-8",
            )
            (root / "data/activity-log.csv").write_text(
                "Date,Area_or_Track,Planned_Task,Actual_Outcome,Status (Done/Partial/Dropped/Missed),Energy_or_Focus_Note,Next_Step\n"
                "2026-12-20,python-automation,PRIVATE_ACTIVITY_SENTINEL,Done,Done,,Done\n",
                encoding="utf-8",
            )
            (root / "reports/focus-2026-12-20.md").write_text(
                "# Focus Check-in\n- PRIVATE_REPORT_SENTINEL\n", encoding="utf-8"
            )
            queue = root / "data/content-queue.csv"
            old_cfg, old_queue, old_root = sds.SOCIAL_CHANNELS_FILE, sds.CONTENT_QUEUE, sds.ROOT
            old_reader = sds.read_feed_signals
            feeds_seen = []
            def fake_feed(feeds):
                feeds_seen.extend(feeds)
                return [{
                    "kind": "feed",
                    "text": "Python automation release improves build pipelines",
                    "url": "https://example.com/release",
                }]
            sds.SOCIAL_CHANNELS_FILE = root / "data/social-channels.json"
            sds.CONTENT_QUEUE = queue
            sds.ROOT = root
            sds.read_feed_signals = fake_feed
            try:
                sds.main()
                with queue.open("r", encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["Status"], "Drafted")
                self.assertIn("Python", rows[0]["LinkedIn Draft"])
                self.assertIn("#AIEngineering", rows[0]["LinkedIn Draft"])
                self.assertNotIn("not a recycled trend", rows[0]["LinkedIn Draft"])
                self.assertNotIn("Grounded in public tech feed", rows[0]["Telegram Text"])
                self.assertNotIn("Published", rows[0]["Buffer Status"])
                joined = json.dumps(rows[0])
                self.assertNotIn("PRIVATE_", joined)
                self.assertEqual(feeds_seen, [
                    "https://example.com/tech-feed.xml",
                    "https://example.com/releases.atom",
                ])
                for field in (
                    "TikTok Caption", "Instagram Caption",
                    "YouTube Shorts Hook", "YouTube Shorts Outline",
                    "YouTube Long-Form Hook", "YouTube Long-Form Outline",
                ):
                    self.assertTrue(rows[0][field].strip(), field)
            finally:
                sds.SOCIAL_CHANNELS_FILE = old_cfg
                sds.CONTENT_QUEUE = old_queue
                sds.ROOT = old_root
                sds.read_feed_signals = old_reader

    def test_canonical_job_key_matches_between_senders(self):
        """Sender's canonical/legacy keys resolve in the callback handler."""
        url = "https://Example.com/jobs/42/?utm_source=x"
        title = " Next.js Engineer "
        platform = "Upwork"
        canonical = fi.dedupe_key(url, title, platform)
        self.assertTrue(canonical.startswith("url:"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            tracker = root / "data/job-tracker.csv"
            tracker.write_text(
                "Date,Skill Track,Platform,Job Title,Job URL,Description,Match Score,"
                "Missing Requirements,Tailored Cover Letter,Status\n"
                f"2026-12-20,fullstack-web,Upwork,Next.js Engineer,{url},desc,8,,,Scored\n",
                encoding="utf-8",
            )
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"job_action_map": {
                "sid1234567890abcd": {"key": canonical, "legacy_key": url},
            }}), encoding="utf-8")
            old_root, old_state, old_tracker = cb.ROOT, cb.STATE_FILE, cb.JOB_TRACKER
            cb.ROOT, cb.STATE_FILE, cb.JOB_TRACKER = root, state, tracker
            try:
                self.assertTrue(cb.handle_job("skip", "sid1234567890abcd"))
                rows = cb.read_csv(tracker)
                self.assertEqual(rows[0]["Status"], "Skipped")
            finally:
                cb.ROOT, cb.STATE_FILE, cb.JOB_TRACKER = old_root, old_state, old_tracker

    def test_social_studio_preserves_extra_columns(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "reports").mkdir()
            (root / "data/social-channels.json").write_text(json.dumps({
                "defaults": {"draft_only": True, "never_auto_publish": True, "max_posts_per_run": 1},
                "niche": {"keywords": ["Python"]},
                "sources": {"niche_feeds": ["https://example.com/feed.xml"]},
            }), encoding="utf-8")
            queue = root / "data/content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Telegram Text,CustomColumn,Status\n"
                "2026-01-01,general,Old topic,old text,keep-me,Ready\n",
                encoding="utf-8",
            )
            old_cfg, old_queue, old_root = sds.SOCIAL_CHANNELS_FILE, sds.CONTENT_QUEUE, sds.ROOT
            old_reader = sds.read_feed_signals
            sds.SOCIAL_CHANNELS_FILE = root / "data/social-channels.json"
            sds.CONTENT_QUEUE = queue
            sds.ROOT = root
            sds.read_feed_signals = lambda feeds: [{
                "kind": "feed",
                "text": "Python cleanup shipped in public release",
                "url": "https://example.com/release",
            }]
            try:
                sds.main()
                with queue.open("r", encoding="utf-8", newline="") as f:
                    reader = csv.DictReader(f)
                    rows = list(reader)
                    self.assertIn("CustomColumn", reader.fieldnames)
                self.assertEqual(rows[0]["CustomColumn"], "keep-me")
            finally:
                sds.SOCIAL_CHANNELS_FILE = old_cfg
                sds.CONTENT_QUEUE = old_queue
                sds.ROOT = old_root
                sds.read_feed_signals = old_reader

    def test_content_hq_preview_never_posts_to_channel(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,LinkedIn Draft,IG_TikTok Caption,Telegram Text,Buffer Status,Status\n"
                "2026-12-20,ai-ml-data,Python release topic,,li,ig,Preview text here,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            captured = {}
            def fake_send(text, chat_id=None, reply_markup=None):
                captured["text"] = text
                captured["chat_id"] = chat_id
                captured["reply_markup"] = reply_markup
                return True
            old_send, old_queue, old_state = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            old_hq = os.environ.get("TELEGRAM_HQ_CHAT_ID")
            old_chan = os.environ.get("TELEGRAM_CHANNEL_ID")
            old_direct = os.environ.get("TELEGRAM_AI_POST_DIRECT")
            st.send_message = fake_send
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / "data/.telegram_state.json"
            os.environ["TELEGRAM_HQ_CHAT_ID"] = "-1005664780089"
            os.environ["TELEGRAM_CHANNEL_ID"] = "public-channel"
            # Direct auto-publish mode is disabled; HQ preview uses draft mode.
            os.environ["TELEGRAM_AI_POST_DIRECT"] = "false"
            try:
                st.send_content()
                self.assertEqual(captured.get("chat_id"), "-1005664780089")
                self.assertIn("HQ SOCIAL PREVIEW", captured.get("text", ""))
                self.assertIn("inline_keyboard", json.dumps(captured.get("reply_markup")))
            finally:
                st.send_message = old_send
                st.CONTENT_QUEUE = old_queue
                st.STATE_FILE = old_state
                env_restores = (
                    ("TELEGRAM_HQ_CHAT_ID", old_hq),
                    ("TELEGRAM_CHANNEL_ID", old_chan),
                    ("TELEGRAM_AI_POST_DIRECT", old_direct),
                )
                for k, v in env_restores:
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_content_preview_requires_hq_chat_and_never_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            queue = root / "data/content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,LinkedIn Draft,IG_TikTok Caption,Telegram Text,Buffer Status,Status\n"
                "2026-12-20,ai-ml-data,HQ only topic,,li,ig,HQ preview text,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            sent = []
            def fake_send(text, **kwargs):
                sent.append((text, kwargs))
                return True
            keys = ("TELEGRAM_HQ_CHAT_ID", "TELEGRAM_CHAT_ID", "TELEGRAM_CHANNEL_ID", "TELEGRAM_DM_CHAT_ID", "TELEGRAM_WATCHDOG_CHAT_ID")
            old_env = {k: os.environ.get(k) for k in keys}
            old_send, old_queue, old_state = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            st.send_message = fake_send
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / "data/.telegram_state.json"
            try:
                for k in keys:
                    os.environ.pop(k, None)
                os.environ["TELEGRAM_CHAT_ID"] = "ai-space-chat"
                os.environ["TELEGRAM_DM_CHAT_ID"] = "my-life-agent-hq"
                os.environ["TELEGRAM_CHANNEL_ID"] = "as_hakimo-channel"
                # Missing HQ target: no fallback to AI SPACE or My Life & Agent HQ.
                st.send_content()
                self.assertEqual(sent, [])
                # Misconfigured HQ pointing at another chat: still refuse.
                os.environ["TELEGRAM_HQ_CHAT_ID"] = "ai-space-chat"
                st.send_content()
                self.assertEqual(sent, [])
                os.environ["TELEGRAM_HQ_CHAT_ID"] = "-1005664780089"
                st.send_content()
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0][1].get("chat_id"), "-1005664780089")
            finally:
                st.send_message = old_send
                st.CONTENT_QUEUE = old_queue
                st.STATE_FILE = old_state
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


    def test_direct_as_hakimo_pacing_guard(self):
        """Verify pacing guard blocks within 120 min and allows after via state file."""
        from datetime import datetime, timedelta, timezone

        # Within 120 min: pacing guard should block
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            old_chan = os.environ.get("TELEGRAM_CHANNEL_ID")
            state = root / "data/.telegram_state.json"
            # Simulate a post 40 min ago in the state
            recent_ts = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat()
            state.write_text(json.dumps({
                "last_public_post_at": recent_ts,
                "posted_content": [],
                "social_action_map": {}
            }, ensure_ascii=False), encoding="utf-8")
            queue = root / "data/content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,"
                "Telegram Text,Buffer Status,Status\n"
                "2026-12-20,ai-ml-data,Test topic,https://example.com/post,Body,NotQueued,Ready\n",
                encoding="utf-8",
            )
            sent = []
            os.environ["TELEGRAM_CHANNEL_ID"] = "@as_hakimo"
            try:
                def fake_send(text, **kwargs):
                    sent.append((text, kwargs))
                    return True

                old = (st.send_message, st.CONTENT_QUEUE, st.STATE_FILE)
                st.send_message = fake_send
                st.CONTENT_QUEUE = queue
                st.STATE_FILE = state
                try:
                    st._direct_ai_post_to_channel(set(), datetime.now(timezone.utc), False)
                    self.assertEqual(len(sent), 0,
                                     "Expected 0 sends within 120-min pacing window")
                    rows = st.read_csv(queue)
                    self.assertEqual(rows[0]["Status"], "Ready")
                finally:
                    st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old
                if old_chan is None:
                    os.environ.pop("TELEGRAM_CHANNEL_ID", None)
                else:
                    os.environ["TELEGRAM_CHANNEL_ID"] = old_chan
            finally:
                # Clean up state file
                if state.exists():
                    state.unlink()

        # After 120 min: pacing guard should allow
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            old_chan = os.environ.get("TELEGRAM_CHANNEL_ID")
            state = root / "data/.telegram_state.json"
            # Simulate a post 130 min ago (past 120-min window)
            old_ts = (datetime.now(timezone.utc) - timedelta(minutes=130)).isoformat()
            state.write_text(json.dumps({
                "last_public_post_at": old_ts,
                "posted_content": [],
                "social_action_map": {}
            }, ensure_ascii=False), encoding="utf-8")
            queue = root / "data/content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,"
                "Telegram Text,Buffer Status,Status\n"
                "2026-12-20,ai-ml-data,Test topic,https://example.com/post,Fresh body,NotQueued,Ready\n",
                encoding="utf-8",
            )
            sent = []
            os.environ["TELEGRAM_CHANNEL_ID"] = "@as_hakimo"
            try:
                def fake_send(text, **kwargs):
                    sent.append((text, kwargs))
                    return True

                old = (st.send_message, st.CONTENT_QUEUE, st.STATE_FILE)
                st.send_message = fake_send
                st.CONTENT_QUEUE = queue
                st.STATE_FILE = state
                try:
                    st._direct_ai_post_to_channel(set(), datetime.now(timezone.utc), False)
                    self.assertEqual(len(sent), 1,
                                     "Expected 1 send after 120-min pacing window elapsed")
                    self.assertEqual(sent[0][1].get("chat_id"), "@as_hakimo")
                    rows = st.read_csv(queue)
                    self.assertEqual(rows[0]["Status"], "Published")
                finally:
                    st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old
                if old_chan is None:
                    os.environ.pop("TELEGRAM_CHANNEL_ID", None)
                else:
                    os.environ["TELEGRAM_CHANNEL_ID"] = old_chan
            finally:
                # Clean up state file
                if state.exists():
                    state.unlink()


if __name__ == "__main__":
    unittest.main()
