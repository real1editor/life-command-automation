import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import handle_telegram_callback as cb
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
            st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = fake_send, queue, root / "data/.telegram_state.json"
            os.environ["TELEGRAM_HQ_CHAT_ID"] = "hq-chat"
            os.environ["SOCIAL_CHANNELS_FILE"] = str(cfg)
            os.environ.pop("TELEGRAM_CHANNEL_NAME", None)
            try:
                st.send_content()
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_q, old_s
                for k, v in (("TELEGRAM_HQ_CHAT_ID", old_hq), ("SOCIAL_CHANNELS_FILE", old_cfg), ("TELEGRAM_CHANNEL_NAME", old_name)):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            text = captured.get("text", "")
            self.assertEqual(captured.get("chat_id"), "hq-chat")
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

    def test_activity_signals_prefer_most_recent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "data/activity-log.csv").write_text(
                "Date,Area_or_Track,Planned_Task,Actual_Outcome,Status (Done/Partial/Dropped/Missed),Energy_or_Focus_Note,Next_Step\n"
                "2026-01-01,python-automation,Old Python task,old,Done,,Done\n"
                "2026-12-20,python-automation,Newest Python task,new,Done,,Done\n",
                encoding="utf-8",
            )
            old_root = sds.ROOT
            sds.ROOT = root
            try:
                signals = sds.read_activity_signals("data/activity-log.csv", limit=1)
            finally:
                sds.ROOT = old_root
            self.assertEqual(len(signals), 1)
            self.assertIn("Newest Python task", signals[0]["text"])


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


if __name__ == "__main__":
    unittest.main()
