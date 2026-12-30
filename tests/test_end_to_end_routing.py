import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import handle_telegram_callback as cb
import prepare_content_fallback as pcf
import publish_buffer as pb
import send_telegram as st
import sync_calendar_blocks as scb

CONTENT_HEADER = (
    "Date,Skill Track,Topic or Certificate,Reference URL,"
    "LinkedIn Draft,IG_TikTok Caption,Telegram Text,"
    "Buffer Status,Status\n"
)

ENV_KEYS = (
    "TELEGRAM_HQ_CHAT_ID",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_DM_CHAT_ID",
    "TELEGRAM_WATCHDOG_CHAT_ID",
    "TELEGRAM_CHANNEL_ID",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE",
    "TELEGRAM_AI_POST_DIRECT",
    "BUFFER_API_KEY",
    "CALLBACK_PAYLOAD_JSON",
    "CALLBACK_EVENT_NAME",
    "SOCIAL_CHANNELS_FILE",
)


class _Resp:
    def __init__(self, status=200, body=b'{"ok":true,"result":{"message_id":1}}'):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


class RoutingEndToEndTests(unittest.TestCase):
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

    def _read_rows(self, path):
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def _queue(self, root, rows_text):
        q = root / "data/content-queue.csv"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text(CONTENT_HEADER + rows_text, encoding="utf-8")
        return q

    def test_content_reads_quoted_hq_chat_logs_masked_target_and_response(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Quoted HQ,,LinkedIn draft text,"
                "TikTok caption text,Telegram draft text,NotQueued,Drafted\n",
            )
            state = root / "data/.telegram_state.json"
            old_env = self._env({
                "TELEGRAM_HQ_CHAT_ID": '  "-1005664780089"  ',
                "TELEGRAM_CHAT_ID": "ai-space-chat",
                "TELEGRAM_CHANNEL_ID": "@as_hakimo",
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_AI_POST_DIRECT": "false",
            })
            old_q, old_s, old_open = st.CONTENT_QUEUE, st.STATE_FILE, st.urllib.request.urlopen
            st.CONTENT_QUEUE, st.STATE_FILE = queue, state
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    st.send_content(now=datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc))
            finally:
                st.CONTENT_QUEUE, st.STATE_FILE, st.urllib.request.urlopen = old_q, old_s, old_open
                self._restore(old_env)
            logs = out.getvalue() + err.getvalue()
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], ["-1005664780089"])
            text = body["text"][0]
            self.assertIn("Telegram draft text", text)
            self.assertIn("TikTok caption text", text)
            self.assertIn("social:approve", body["reply_markup"][0])
            self.assertIn("-100...0089", logs)
            self.assertIn('{"ok":true', logs)
            self.assertNotIn("-1005664780089", logs)
            self.assertNotIn("ai-space-chat", logs)

    def test_content_logs_failure_response_and_never_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Failure topic,,li,ig,Telegram failure text,NotQueued,Drafted\n",
            )
            state = root / "data/.telegram_state.json"
            old_env = self._env({
                "TELEGRAM_HQ_CHAT_ID": '"-1005664780089"',
                "TELEGRAM_CHAT_ID": "ai-space-chat",
                "TELEGRAM_BOT_TOKEN": "tok",
            })
            old_q, old_s, old_open = st.CONTENT_QUEUE, st.STATE_FILE, st.urllib.request.urlopen
            st.CONTENT_QUEUE, st.STATE_FILE = queue, state
            requests = []

            def fail(req, timeout=20):
                requests.append(req)
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    {},
                    io.BytesIO(b'{"ok":false,"description":"Bad Request: chat not found"}'),
                )

            st.urllib.request.urlopen = fail
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    st.send_content(now=datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc))
            finally:
                st.CONTENT_QUEUE, st.STATE_FILE, st.urllib.request.urlopen = old_q, old_s, old_open
                self._restore(old_env)
            logs = out.getvalue() + err.getvalue()
            self.assertEqual(len(requests), 1)
            self.assertNotIn("ai-space-chat", requests[0].data.decode("utf-8"))
            self.assertIn("-100...0089", logs)
            self.assertIn("chat not found", logs)
            saved = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
            self.assertEqual(saved.get("posted_content", []), [])

    def test_fallback_ready_row_previews_after_buffer_draft_only_and_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Grounded pending topic,,,,,NotQueued,Pending\n",
            )
            old_q = pcf.QUEUE
            pcf.QUEUE = queue
            try:
                pcf.main()
            finally:
                pcf.QUEUE = old_q
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "Ready")
            self.assertTrue(rows[0]["LinkedIn Draft"].strip())
            self.assertTrue(rows[0]["IG_TikTok Caption"].strip())
            self.assertTrue(rows[0]["Telegram Text"].strip())

            cfg = root / "data/social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "b1", "kind": "buffer", "channel_id": "chan1", "platform": "linkedin"}
            ]}), encoding="utf-8")
            old_env = self._env({"BUFFER_API_KEY": "key"})
            old_c = pb.create_post
            old_paths = (pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE)
            pb.create_post = lambda key, cid, text, *, draft_only=True: (True, "post1", "draft")
            pb.CONTENT_QUEUE = queue
            pb.STATE_FILE = root / "data/.buffer_state.json"
            pb.SOCIAL_CHANNELS_FILE = cfg
            try:
                pb.main()
            finally:
                pb.create_post = old_c
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_paths
                self._restore(old_env)
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "DraftedInBuffer")

            # Draft-only Buffer rows are still promoted to Ready for HQ preview,
            # preserving Buffer post IDs so Buffer will not duplicate them.
            old_q = pcf.QUEUE
            pcf.QUEUE = queue
            try:
                pcf.main()
            finally:
                pcf.QUEUE = old_q
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "Ready")
            self.assertIn("Drafted:b1=post1:draft", rows[0]["Buffer Status"])

            old_env = self._env({"TELEGRAM_HQ_CHAT_ID": "-1005664780089", "TELEGRAM_CHAT_ID": "ai-space-chat", "TELEGRAM_AI_POST_DIRECT": "false"})
            old_send, old_q, old_s = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            sent = []
            st.send_message = lambda text, **kw: (sent.append((text, kw)), True)[1]
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / "data/.telegram_state.json"
            try:
                st.send_content(respect_quiet_hours=False)
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_q, old_s
                self._restore(old_env)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1]["chat_id"], "-1005664780089")
            self.assertIn(rows[0]["IG_TikTok Caption"], sent[0][0])
            self.assertIn(rows[0]["Telegram Text"], sent[0][0])
            kb = json.dumps(sent[0][1]["reply_markup"])
            self.assertIn("social:approve", kb)
            self.assertIn("social:skip", kb)

            # Buffer failure keeps the row Ready and previewable.
            q2 = self._queue(
                root / "fail",
                "2026-12-21,ai-ml-data,Failure grounded,,li,ig,TG failure grounded,NotQueued,Ready\n",
            )
            cfg2 = root / "fail/data/social-channels.json"
            cfg2.write_text(json.dumps({"channels": [
                {"id": "b1", "kind": "buffer", "channel_id": "chan1", "platform": "linkedin"}
            ]}), encoding="utf-8")
            old_env = self._env({"BUFFER_API_KEY": "key"})
            old_c = pb.create_post
            old_paths = (pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE)
            pb.create_post = lambda *a, **kw: (False, "boom", "error")
            pb.CONTENT_QUEUE = q2
            pb.STATE_FILE = root / "fail/data/.buffer_state.json"
            pb.SOCIAL_CHANNELS_FILE = cfg2
            try:
                pb.main()
            finally:
                pb.create_post = old_c
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_paths
                self._restore(old_env)
            row2 = self._read_rows(q2)[0]
            self.assertEqual(row2["Status"], "Ready")
            self.assertIn("QueueError", row2["Buffer Status"])

    def test_hq_preview_includes_all_formats_and_youtube_fields(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "data/content-queue.csv"
            queue.parent.mkdir(parents=True)
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,"
                "LinkedIn Draft,IG_TikTok Caption,TikTok Caption,Instagram Caption,"
                "Telegram Text,YouTube Shorts Hook,YouTube Shorts Outline,"
                "YouTube Long-Form Hook,YouTube Long-Form Outline,"
                "Buffer Status,Status\n"
                "2026-12-21,ai-ml-data,Full format topic,https://example.com/ref,"
                "LINKEDIN_BODY,COMBINED_CAPTION,TIKTOK_BODY,INSTAGRAM_BODY,"
                "TELEGRAM_BODY,SHORTS_HOOK_BODY,SHORTS_OUTLINE_BODY,"
                "LONG_HOOK_BODY,LONG_OUTLINE_BODY,NotQueued,Ready\n",
                encoding="utf-8",
            )
            sent = []
            old_env = self._env({
                "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
                "TELEGRAM_CHAT_ID": "-1005632504727",
                "TELEGRAM_CHANNEL_ID": "@as_hakimo",
                "TELEGRAM_AI_POST_DIRECT": "false",
            })
            old_send, old_q, old_s = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            st.send_message = lambda text, **kw: (sent.append((text, kw)), True)[1]
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / "data/.telegram_state.json"
            try:
                st.send_content(respect_quiet_hours=False)
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_q, old_s
                self._restore(old_env)
            self.assertEqual(len(sent), 1)
            text, kwargs = sent[0]
            self.assertEqual(kwargs["chat_id"], "-1005664780089")
            self.assertIn("Telegram draft:\nTELEGRAM_BODY", text)
            self.assertIn("TikTok draft:\nTIKTOK_BODY", text)
            self.assertIn("Instagram draft:\nINSTAGRAM_BODY", text)
            self.assertIn("YouTube Shorts hook:\nSHORTS_HOOK_BODY", text)
            self.assertIn("YouTube Shorts outline:\nSHORTS_OUTLINE_BODY", text)
            self.assertIn("YouTube Long-Form hook:\nLONG_HOOK_BODY", text)
            self.assertIn("YouTube Long-Form outline:\nLONG_OUTLINE_BODY", text)
            # LinkedIn is handled in Buffer, so the HQ preview card omits it.
            self.assertNotIn("LINKEDIN_BODY", text)
            self.assertNotIn("LinkedIn", text)
            # LinkedIn Draft stays intact in the queue for Buffer.
            self.assertEqual(self._read_rows(queue)[0]["LinkedIn Draft"], "LINKEDIN_BODY")
            self.assertIn("social:approve", json.dumps(kwargs["reply_markup"]))
            self.assertIn("social:skip", json.dumps(kwargs["reply_markup"]))
            self.assertIn("social:rewrite", json.dumps(kwargs["reply_markup"]))
            self.assertNotIn("-1005632504727", text)

    def test_buffer_still_receives_linkedin_x_threads_drafts_draft_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Buffer lineup,,LINKEDIN_BODY,COMBINED,"
                "TELEGRAM_BODY,NotQueued,Ready\n",
            )
            cfg = root / "data/social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "b-li", "kind": "buffer", "channel_id": "chan-li", "platform": "linkedin"},
                {"id": "b-x", "kind": "buffer", "channel_id": "chan-x", "platform": "x"},
                {"id": "b-th", "kind": "buffer", "channel_id": "chan-th", "platform": "threads"},
            ]}), encoding="utf-8")
            old_env = self._env({"BUFFER_API_KEY": "key"})
            old_create = pb.create_post
            old_paths = (pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE)
            calls = []

            def fake_create(api_key, channel_id, text, *, draft_only=True):
                calls.append((channel_id, text, draft_only))
                return True, f"post-{channel_id}", "draft"

            pb.create_post = fake_create
            pb.CONTENT_QUEUE = queue
            pb.STATE_FILE = root / "data/.buffer_state.json"
            pb.SOCIAL_CHANNELS_FILE = cfg
            try:
                pb.main()
            finally:
                pb.create_post = old_create
                pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = old_paths
                self._restore(old_env)
            self.assertEqual(
                calls,
                [
                    ("chan-li", "LINKEDIN_BODY", True),
                    ("chan-x", "LINKEDIN_BODY", True),
                    ("chan-th", "LINKEDIN_BODY", True),
                ],
            )
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "DraftedInBuffer")
            self.assertIn("Drafted:", rows[0]["Buffer Status"])

    def test_public_content_config_has_no_personal_sources_or_broken_reddit_feed(self):
        cfg = json.loads((ROOT / "data/social-channels.example.json").read_text(encoding="utf-8"))
        sources = cfg.get("sources") or {}
        self.assertNotIn("reports_dir", sources)
        self.assertNotIn("activity_log", sources)
        urls = list(sources.get("niche_feeds") or []) + list(sources.get("release_feeds") or [])
        self.assertTrue(urls)
        self.assertTrue(all(u.startswith(("http://", "https://")) for u in urls))
        self.assertFalse(any("r/SideProject" in u for u in urls))

    def test_callback_hq_approve_publishes_to_channel_not_ai_space(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Buffer drafted direct,,li,ig,"
                "Direct channel text,Drafted:b1=post1:draft,DraftedInBuffer\n",
            )
            row = {
                "Date": "2026-12-21",
                "Topic or Certificate": "Buffer drafted direct",
                "Telegram Text": "Direct channel text",
            }
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": key}}}), encoding="utf-8")
            old_env = self._env({
                "CALLBACK_PAYLOAD_JSON": json.dumps({
                    "domain": "social",
                    "action": "approve",
                    "id": sid,
                    "telegram": {"chat_id": -1005664780089},
                }),
                "CALLBACK_EVENT_NAME": "repository_dispatch",
                "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true",
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_HQ_CHAT_ID": '  "-1005664780089"  ',
                "TELEGRAM_CHANNEL_ID": ' "@as_hakimo" ',
                "TELEGRAM_CHAT_ID": "ai-space-chat",
            })
            old = (cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen)
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            requests = []
            cb.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cb.main(), 0)
                # Clear callback dedupe state: the row's Posted status must still prevent a duplicate publish.
                state_data = json.loads(state.read_text(encoding="utf-8"))
                state_data.pop("processed_callbacks", None)
                state.write_text(json.dumps(state_data), encoding="utf-8")
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cb.main(), 0)
                # Even a stale DraftedInBuffer status must not republish when Buffer Status records direct publish.
                rows_for_guard = cb.read_csv(queue)
                rows_for_guard[0]["Status"] = "DraftedInBuffer"
                cb.write_csv(queue, rows_for_guard, cb.CONTENT_HEADERS)
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cb.main(), 0)
                self.assertEqual(cb.read_csv(queue)[0]["Status"], "DraftedInBuffer")
                rows_for_guard[0]["Status"] = "Posted"
                cb.write_csv(queue, rows_for_guard, cb.CONTENT_HEADERS)
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old
                self._restore(old_env)
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "Posted")
            self.assertEqual(rows[0]["Buffer Status"], "TelegramDirectPublished")
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], ["@as_hakimo"])
            self.assertEqual(body["text"], ["Direct channel text"])
            self.assertNotIn("ai-space-chat", requests[0].data.decode("utf-8"))
            self.assertIn("@as_...kimo", out.getvalue())
            self.assertIn('{"ok":true', out.getvalue())

    def test_callback_hq_approve_falls_back_to_public_handle_when_channel_id_not_found(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Buffer drafted direct,,li,ig,"
                "Direct channel text,Drafted:b1=post1:draft,DraftedInBuffer\n",
            )
            row = {
                "Date": "2026-12-21",
                "Topic or Certificate": "Buffer drafted direct",
                "Telegram Text": "Direct channel text",
            }
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / "data/.telegram_state.json"
            state.write_text(json.dumps({"social_action_map": {sid: {"key": key}}}), encoding="utf-8")
            old_env = self._env({
                "CALLBACK_PAYLOAD_JSON": json.dumps({
                    "domain": "social",
                    "action": "approve",
                    "id": sid,
                    "telegram": {"chat_id": -1005664780089},
                }),
                "CALLBACK_EVENT_NAME": "repository_dispatch",
                "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true",
                "TELEGRAM_BOT_TOKEN": "tok",
                "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
                "TELEGRAM_CHANNEL_ID": "-1006031780707",
                "TELEGRAM_CHAT_ID": "ai-space-chat",
            })
            old = (cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen)
            cb.CONTENT_QUEUE, cb.STATE_FILE = queue, state
            requests = []

            def fake_open(req, timeout=20):
                requests.append(req)
                chat_id = urllib.parse.parse_qs(req.data.decode("utf-8"))["chat_id"][0]
                if chat_id == "-1006031780707":
                    raise urllib.error.HTTPError(
                        req.full_url,
                        400,
                        "Bad Request",
                        {},
                        io.BytesIO(b'{"ok":false,"description":"Bad Request: chat not found"}'),
                    )
                return _Resp()

            cb.urllib.request.urlopen = fake_open
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cb.main(), 0)
            finally:
                cb.CONTENT_QUEUE, cb.STATE_FILE, cb.urllib.request.urlopen = old
                self._restore(old_env)
            rows = self._read_rows(queue)
            self.assertEqual(rows[0]["Status"], "Posted")
            self.assertEqual(rows[0]["Buffer Status"], "TelegramDirectPublished")
            self.assertEqual(len(requests), 2)
            chat_ids = [
                urllib.parse.parse_qs(req.data.decode("utf-8"))["chat_id"][0]
                for req in requests
            ]
            self.assertEqual(chat_ids, ["-1006031780707", "@as_hakimo"])
            logs = out.getvalue() + err.getvalue()
            self.assertIn("retrying with @as_hakimo", logs)
            self.assertIn("@as_...kimo", logs)

    def test_private_focus_and_voice_briefings_route_only_to_ai_space(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            reports.mkdir()
            (reports / "focus-2026-12-29.md").write_text(
                "# Focus Check-in\n## #1 Priority\ntiny step\n", encoding="utf-8"
            )
            audio = root / "briefing.mp3"
            audio.write_bytes(b"fake-mp3")
            receipt = root / "data/.telegram_delivery_receipt.json"
            old_env = self._env(
                {
                    "TELEGRAM_BOT_TOKEN": "tok",
                    "TELEGRAM_CHAT_ID": "-1005632504727",
                    "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
                    "TELEGRAM_CHANNEL_ID": "@as_hakimo",
                }
            )
            old = (
                st.REPORTS_DIR,
                st.STATE_FILE,
                st.RECEIPT_FILE,
                st.SEND_SPACING_SECONDS,
                st.urllib.request.urlopen,
            )
            st.REPORTS_DIR = reports
            st.STATE_FILE = root / "data/.telegram_state.json"
            st.RECEIPT_FILE = receipt
            st.SEND_SPACING_SECONDS = 0
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (
                requests.append(req),
                _Resp(body=b'{"ok":true,"result":{"message_id":7}}'),
            )[1]
            try:
                st.send_focus(
                    "Focus Check-in (2026-12-29)\n#1: tiny step",
                    now=datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc),
                )
                self.assertTrue(
                    st.send_voice(
                        audio,
                        caption="Morning Command Package audio briefing",
                        mode="voice",
                        now=datetime(2026, 12, 29, 9, 5, tzinfo=timezone.utc),
                    )
                )
                receipt_after_ok = json.loads(receipt.read_text(encoding="utf-8"))
                # Explicit misroutes to Social HQ or the public channel are refused without network calls.
                request_count = len(requests)
                self.assertFalse(
                    st.send_message(
                        "private leak",
                        chat_id="-1005664780089",
                        mode="focus",
                        now=datetime(2026, 12, 29, 9, 10, tzinfo=timezone.utc),
                    )
                )
                self.assertFalse(
                    st.send_message(
                        "private leak",
                        chat_id="@as_hakimo",
                        mode="focus",
                        now=datetime(2026, 12, 29, 9, 11, tzinfo=timezone.utc),
                    )
                )
                self.assertEqual(len(requests), request_count)
                # A misconfigured private target fails closed rather than falling back to a social chat.
                os.environ["TELEGRAM_CHAT_ID"] = "@as_hakimo"
                self.assertFalse(
                    st.send_message(
                        "private leak",
                        mode="focus",
                        now=datetime(2026, 12, 29, 9, 12, tzinfo=timezone.utc),
                    )
                )
                self.assertEqual(len(requests), request_count)
            finally:
                (
                    st.REPORTS_DIR,
                    st.STATE_FILE,
                    st.RECEIPT_FILE,
                    st.SEND_SPACING_SECONDS,
                    st.urllib.request.urlopen,
                ) = old
                self._restore(old_env)

            self.assertEqual(len(requests), 2)
            for req in requests:
                data = req.data.decode("utf-8", errors="replace")
                if "sendMessage" in req.full_url:
                    self.assertEqual(
                        urllib.parse.parse_qs(data).get("chat_id"),
                        ["-1005632504727"],
                    )
                else:
                    self.assertIn("sendVoice", req.full_url)
                    self.assertIn("-1005632504727", data)
                for forbidden in ("@as_hakimo", "-1005664780089", "-1006031780707"):
                    self.assertNotIn(forbidden, data)

            receipt_data = receipt_after_ok
            self.assertEqual(set(receipt_data["modes"]), {"focus", "voice"})
            for mode in ("focus", "voice"):
                self.assertEqual(
                    receipt_data["modes"][mode]["target_chat_id"], "-1005632504727"
                )

    def test_public_social_content_routes_only_to_hq_and_channel_without_focus_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = self._queue(
                root,
                "2026-12-21,ai-ml-data,Public routing topic,,li,ig,"
                "Public draft text,Drafted:b1=post1:draft,DraftedInBuffer\n",
            )
            row = {
                "Date": "2026-12-21",
                "Topic or Certificate": "Public routing topic",
                "Telegram Text": "Public draft text",
            }
            key = cb._content_key(row)
            sid = cb.short_id(key)
            state = root / "data/.telegram_state.json"
            state.write_text(
                json.dumps({"social_action_map": {sid: {"key": key}}}),
                encoding="utf-8",
            )
            receipt = root / "data/.telegram_delivery_receipt.json"
            old_env = self._env(
                {
                    "TELEGRAM_BOT_TOKEN": "tok",
                    "TELEGRAM_CHAT_ID": "-1005632504727",
                    "TELEGRAM_HQ_CHAT_ID": "-1005664780089",
                    "TELEGRAM_CHANNEL_ID": "@as_hakimo",
                    "TELEGRAM_DIRECT_PUBLISH_ON_APPROVE": "true",
                    "CALLBACK_EVENT_NAME": "repository_dispatch",
                    "CALLBACK_PAYLOAD_JSON": json.dumps(
                        {
                            "domain": "social",
                            "action": "approve",
                            "id": sid,
                            "telegram": {"chat_id": -1005664780089},
                        }
                    ),
                }
            )
            old = (
                st.CONTENT_QUEUE,
                st.STATE_FILE,
                st.RECEIPT_FILE,
                st.SEND_SPACING_SECONDS,
                cb.CONTENT_QUEUE,
                cb.STATE_FILE,
                st.urllib.request.urlopen,
            )
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = state
            st.RECEIPT_FILE = receipt
            st.SEND_SPACING_SECONDS = 0
            cb.CONTENT_QUEUE = queue
            cb.STATE_FILE = state
            requests = []
            st.urllib.request.urlopen = lambda req, timeout=20: (
                requests.append(req),
                _Resp(),
            )[1]
            out, err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    st.send_content(
                        now=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
                        respect_quiet_hours=False,
                    )
                    self.assertEqual(cb.main(), 0)
            finally:
                (
                    st.CONTENT_QUEUE,
                    st.STATE_FILE,
                    st.RECEIPT_FILE,
                    st.SEND_SPACING_SECONDS,
                    cb.CONTENT_QUEUE,
                    cb.STATE_FILE,
                    st.urllib.request.urlopen,
                ) = old
                self._restore(old_env)

            chat_ids = [
                urllib.parse.parse_qs(req.data.decode("utf-8"))["chat_id"][0]
                for req in requests
            ]
            self.assertEqual(chat_ids, ["-1005664780089", "@as_hakimo"])
            for req in requests:
                self.assertNotIn("-1005632504727", req.data.decode("utf-8"))
            receipt_data = json.loads(receipt.read_text(encoding="utf-8"))
            self.assertEqual(set(receipt_data["modes"]), {"content"})
            self.assertEqual(
                receipt_data["modes"]["content"]["target_chat_id"], "-1005664780089"
            )
            self.assertNotIn("focus", receipt_data["modes"])
            self.assertNotIn("voice", receipt_data["modes"])

    def test_calendar_sync_repeated_run_is_idempotent_without_duplicate_events(self):
        plan_date = "2026-12-25"
        events = []
        next_id = [0]

        def fake_urlopen(req, timeout=20):
            method = req.get_method()
            url = req.full_url
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            if "freeBusy" in url:
                return _Resp(
                    body=json.dumps(
                        {"calendars": {"primary": {"busy": []}}}
                    ).encode("utf-8")
                )
            if method == "GET":
                return _Resp(body=json.dumps({"items": list(events)}).encode("utf-8"))
            if method == "POST":
                next_id[0] += 1
                event = dict(body or {})
                event["id"] = f"evt-{next_id[0]}"
                events.append(event)
                return _Resp(body=json.dumps({"id": event["id"]}).encode("utf-8"))
            if method == "PATCH":
                event_id = url.rsplit("/", 1)[-1].split("?")[0]
                for idx, existing in enumerate(events):
                    if existing.get("id") == event_id:
                        updated = dict(existing)
                        updated.update(body or {})
                        updated["id"] = event_id
                        events[idx] = updated
                        return _Resp(
                            body=json.dumps(updated).encode("utf-8")
                        )
                return _Resp(body=json.dumps({"id": event_id}).encode("utf-8"))
            if method == "DELETE":
                return _Resp(body=b' {"ok":true} ')
            raise AssertionError(f"unexpected calendar method {method}")

        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
            "GCAL_ACCESS_TOKEN": "test-token",
            "GCAL_BUSY_CAL_IDS": "primary",
        }
        with mock.patch.dict("os.environ", env, clear=False), mock.patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            first = scb.sync_calendar_blocks(plan_date)
            second = scb.sync_calendar_blocks(plan_date)

        slot_keys = [slot["slot_key"] for slot in scb.SLOTS]
        self.assertFalse(first["errors"])
        self.assertEqual(first["created"], slot_keys)
        self.assertEqual(first["updated"], [])
        self.assertFalse(second["errors"])
        self.assertEqual(second["created"], [])
        self.assertEqual(sorted(second["updated"]), sorted(slot_keys))
        self.assertEqual(len(events), 3)
        self.assertEqual(len({event["id"] for event in events}), 3)
        archived_slots = [
            event["extendedProperties"]["private"]["slot_key"] for event in events
        ]
        self.assertEqual(sorted(archived_slots), sorted(slot_keys))
        self.assertEqual(len(archived_slots), len(set(archived_slots)))

    def test_compact_state_dry_run_exits_zero_on_live_repo(self):
        proc = subprocess.run(
            [sys.executable, "scripts/compact_state.py", "--dry-run"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("[compact]", proc.stdout)


if __name__ == "__main__":
    unittest.main()
