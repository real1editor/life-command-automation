import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import formatter as fmt
import handle_telegram_callback as cb
import publish_buffer as pb
import send_telegram as st

AI_SPACE = "-1005632504727"
SOCIAL_HQ = "-1005664780089"
PUBLIC_CHANNEL = "@as_hakimo"


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"ok":true,"result":{"message_id":1}}'


class FormatterCoreTests(unittest.TestCase):
    def test_strips_raw_markdown_escapes_and_junk(self):
        raw = (
            "## Heading\r\n\r\n**Bold** and __under__ and *italic* and _em_ "
            "with `code` and ~~strike~~ \\*escaped\\*\u200b\ufeff\x07 "
            "dY'~ [Docs](https://example.com/docs) #AIEngineering\n\n\n\nDone."
        )
        out = fmt.format_for_channel(raw, "linkedin")
        for artifact in ("##", "**", "__", "`", "~~", "\\*", "\u200b", "\ufeff", "\x07", "dY"):
            self.assertNotIn(artifact, out, artifact)
        for kept in ("Heading", "Bold", "under", "italic", "em", "code", "strike", "escaped", "Docs", "https://example.com/docs", "#AIEngineering"):
            self.assertIn(kept, out)
        self.assertIn("\n\nDone.", out)
        self.assertNotIn("\n\n\n", out)
        self.assertEqual(out, out.strip())

    def test_channel_profiles_preserve_emphasis_and_are_idempotent(self):
        raw = "## Hook\n\n**Bold** _italic_ `snippet`\n\nParagraph two. #AIEngineering"
        outputs = {p: fmt.format_for_channel(raw, p) for p in fmt.CHANNEL_PROFILES}
        self.assertEqual(len(set(outputs.values())), 2)
        for profile in ("telegram_private", "telegram_public"):
            self.assertIn("Hook", outputs[profile])
            self.assertIn("<b>Bold</b>", outputs[profile])
            self.assertIn("<i>italic</i>", outputs[profile])
            self.assertIn("<code>snippet</code>", outputs[profile])
            self.assertNotIn("**", outputs[profile])
            self.assertNotIn("##", outputs[profile])
        for profile in ("linkedin", "threads", "x", "buffer_draft"):
            self.assertNotIn("<b>", outputs[profile])
            self.assertNotIn("**", outputs[profile])
            self.assertNotIn("##", outputs[profile])
            self.assertIn("Hook\nBold italic snippet", outputs[profile])
            self.assertIn("#AIEngineering", outputs[profile])
        for profile, out in outputs.items():
            with self.subTest(profile=profile):
                self.assertEqual(fmt.format_for_channel(out, profile), out)

    def test_channel_aliases_and_send_profile_resolution(self):
        self.assertEqual(fmt.normalize_channel("ai_space"), "telegram_private")
        self.assertEqual(fmt.normalize_channel("AI SPACE"), "telegram_private")
        self.assertEqual(fmt.normalize_channel("@as_hakimo"), "telegram_public")
        self.assertEqual(fmt.normalize_channel("Social HQ"), "telegram_public")
        self.assertEqual(fmt.normalize_channel("LI"), "linkedin")
        self.assertEqual(fmt.normalize_channel("twitter"), "x")
        self.assertEqual(fmt.normalize_channel("unknown"), "buffer_draft")
        self.assertEqual(st._format_channel_for_send("focus", AI_SPACE), "telegram_private")
        self.assertEqual(st._format_channel_for_send("digest", AI_SPACE), "telegram_private")
        self.assertEqual(st._format_channel_for_send("content", SOCIAL_HQ), "telegram_public")
        self.assertEqual(st._format_channel_for_send(None, PUBLIC_CHANNEL), "telegram_public")


class FormatterRoutingIsolationTests(unittest.TestCase):
    def _env(self, updates=None):
        keys = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_HQ_CHAT_ID", "TELEGRAM_CHANNEL_ID")
        old = {k: os.environ.get(k) for k in keys}
        for k in keys:
            os.environ.pop(k, None)
        os.environ.update(updates or {})
        return old

    def _restore(self, old):
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_private_ai_space_message_is_formatted_and_never_routed_public(self):
        old_env = self._env({
            "TELEGRAM_BOT_TOKEN": "tok",
            "TELEGRAM_CHAT_ID": AI_SPACE,
            "TELEGRAM_HQ_CHAT_ID": SOCIAL_HQ,
            "TELEGRAM_CHANNEL_ID": PUBLIC_CHANNEL,
        })
        old_open = st.urllib.request.urlopen
        old_receipt = st.RECEIPT_FILE
        old_pace = st.SEND_SPACING_SECONDS
        requests = []
        st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
        st.RECEIPT_FILE = Path(tempfile.mkdtemp()) / "receipt.json"
        st.SEND_SPACING_SECONDS = 0
        try:
            ok = st.send_message("## Focus\n**#1** ship small", mode="focus")
            self.assertTrue(ok)
            self.assertEqual(len(requests), 1)
            body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
            self.assertEqual(body["chat_id"], [AI_SPACE])
            self.assertEqual(body["parse_mode"], ["HTML"])
            self.assertIn("Focus\n<b>#1</b> ship small", body["text"][0])
            self.assertNotIn("**", body["text"][0])
            self.assertNotIn("##", body["text"][0])
            for forbidden in (SOCIAL_HQ, PUBLIC_CHANNEL):
                self.assertNotIn(forbidden, requests[0].data.decode("utf-8"))
            self.assertFalse(st.send_message("private leak", chat_id=SOCIAL_HQ, mode="focus"))
            self.assertFalse(st.send_message("private leak", chat_id=PUBLIC_CHANNEL, mode="focus"))
            self.assertEqual(len(requests), 1)
        finally:
            st.urllib.request.urlopen = old_open
            st.RECEIPT_FILE = old_receipt
            st.SEND_SPACING_SECONDS = old_pace
            self._restore(old_env)

    def test_hq_preview_formats_drafts_and_is_hq_only(self):
        old_env = self._env({
            "TELEGRAM_HQ_CHAT_ID": SOCIAL_HQ,
            "TELEGRAM_CHAT_ID": AI_SPACE,
            "TELEGRAM_CHANNEL_ID": PUBLIC_CHANNEL,
        })
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,LinkedIn Draft,"
                "IG_TikTok Caption,Telegram Text,Buffer Status,Status\n"
                "2026-12-29,ai-ml-data,Markdown topic,,li,**IG hook**,## TG heading **bold**,NotQueued,Drafted\n",
                encoding="utf-8",
            )
            sent = []
            old_send, old_q, old_state = st.send_message, st.CONTENT_QUEUE, st.STATE_FILE
            st.send_message = lambda text, **kw: (sent.append((text, kw)), True)[1]
            st.CONTENT_QUEUE = queue
            st.STATE_FILE = root / ".telegram_state.json"
            try:
                st.send_content()
            finally:
                st.send_message, st.CONTENT_QUEUE, st.STATE_FILE = old_send, old_q, old_state
                self._restore(old_env)
            self.assertEqual(len(sent), 1)
            text, kwargs = sent[0]
            self.assertEqual(kwargs.get("chat_id"), SOCIAL_HQ)
            self.assertNotIn(AI_SPACE, text)
            self.assertNotIn("##", text)
            self.assertNotIn("**", text)
            self.assertIn("TG heading <b>bold</b>", text)
            self.assertIn("IG hook", text)

    def test_buffer_dispatch_formats_all_platforms_draft_only(self):
        old_env = self._env({"BUFFER_API_KEY": "test-key"})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "social-channels.json"
            cfg.write_text(json.dumps({"channels": [
                {"id": "li", "kind": "buffer", "channel_id": "chan-li", "platform": "linkedin"},
                {"id": "x", "kind": "buffer", "channel_id": "chan-x", "platform": "x"},
                {"id": "th", "kind": "buffer", "channel_id": "chan-th", "platform": "threads"},
                {"id": "tg", "kind": "buffer", "channel_id": "chan-tg", "platform": "telegram"},
            ]}), encoding="utf-8")
            queue = root / "content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,LinkedIn Draft,"
                "X Draft,Threads Draft,Telegram Text,Buffer Status,Status\n"
                "2026-12-29,ai-ml-data,Buffer topic,,## **LI** hook,"
                "**X** hook,**Threads** hook,## **TG** hook,NotQueued,Ready\n",
                encoding="utf-8",
            )
            calls = []
            old_create, old_paths = pb.create_post, (pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE)
            pb.create_post = lambda key, cid, text, *, draft_only=True: (
                calls.append((cid, text, draft_only)), (True, "post", "draft")
            )[1]
            pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE = (
                queue, root / ".buffer_state.json", cfg
            )
            try:
                pb.main()
            finally:
                pb.create_post, (pb.CONTENT_QUEUE, pb.STATE_FILE, pb.SOCIAL_CHANNELS_FILE) = (
                    old_create, old_paths
                )
                self._restore(old_env)
            self.assertEqual(len(calls), 4)
            by_id = dict((cid, (text, draft_only)) for cid, text, draft_only in calls)
            for cid, (text, draft_only) in by_id.items():
                self.assertTrue(draft_only, cid)
                self.assertNotIn("##", text)
                self.assertNotIn("**", text)
                self.assertIn("hook", text)
            self.assertNotIn("<b>", by_id["chan-li"][0])
            self.assertIn("<b>TG</b>", by_id["chan-tg"][0])

    def test_direct_public_publish_formats_and_never_targets_ai_space(self):
        old_env = self._env({
            "TELEGRAM_BOT_TOKEN": "tok",
            "TELEGRAM_CHANNEL_ID": PUBLIC_CHANNEL,
            "TELEGRAM_CHAT_ID": AI_SPACE,
        })
        requests = []
        old_open = cb.urllib.request.urlopen
        cb.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
        try:
            ok, info = cb.publish_social_to_telegram({"Telegram Text": "## Clean\n**public** post"})
        finally:
            cb.urllib.request.urlopen = old_open
            self._restore(old_env)
        self.assertTrue(ok, info)
        self.assertEqual(len(requests), 1)
        body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
        self.assertEqual(body["chat_id"], [PUBLIC_CHANNEL])
        self.assertEqual(body["parse_mode"], ["HTML"])
        self.assertIn("Clean\n<b>public</b> post", body["text"][0])
        self.assertNotIn("**", body["text"][0])
        self.assertNotIn(AI_SPACE, requests[0].data.decode("utf-8"))
