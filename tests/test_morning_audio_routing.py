import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import send_telegram as st

AI_SPACE = "-1005632504727"
AI_CHANNEL = "-1006031780707"
SOCIAL_HQ = "-1005664780089"
BRIEFING_CAPTION = "Morning Command Package audio briefing"

ENV_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_CHANNEL_ID",
    "TELEGRAM_HQ_CHAT_ID",
)


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b'{"ok":true}'


class MorningAudioBriefingRoutingTests(unittest.TestCase):
    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
        os.environ["TELEGRAM_CHANNEL_ID"] = AI_CHANNEL
        os.environ["TELEGRAM_HQ_CHAT_ID"] = SOCIAL_HQ
        self.old_open = st.urllib.request.urlopen
        self.old_pace = st.SEND_SPACING_SECONDS
        st.SEND_SPACING_SECONDS = 0
        self.td = tempfile.TemporaryDirectory()
        self.audio = Path(self.td.name) / "morning-briefing.mp3"
        self.audio.write_bytes(b"fake-mp3-audio")

    def tearDown(self):
        st.urllib.request.urlopen = self.old_open
        st.SEND_SPACING_SECONDS = self.old_pace
        self.td.cleanup()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _capture(self):
        requests = []

        def fake_open(req, timeout=20):
            requests.append(req)
            return _Resp()

        st.urllib.request.urlopen = fake_open
        return requests

    def test_morning_audio_sends_only_to_ai_space_despite_other_env(self):
        requests = self._capture()
        ok = st.send_voice(self.audio, caption=BRIEFING_CAPTION)
        self.assertTrue(ok)
        self.assertEqual(len(requests), 1)
        body = requests[0].data
        self.assertIn(AI_SPACE.encode(), body)
        self.assertNotIn(AI_CHANNEL.encode(), body)
        self.assertNotIn(SOCIAL_HQ.encode(), body)

    def test_morning_audio_refuses_when_chat_id_missing(self):
        os.environ.pop("TELEGRAM_CHAT_ID", None)
        requests = self._capture()
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            ok = st.send_voice(self.audio, caption=BRIEFING_CAPTION)
        self.assertFalse(ok)
        self.assertEqual(requests, [])
        self.assertIn("TELEGRAM_CHAT_ID not set", stderr.getvalue())

    def test_morning_audio_refuses_when_chat_id_matches_public_or_hq(self):
        for forbidden in (AI_CHANNEL, SOCIAL_HQ):
            with self.subTest(forbidden=forbidden):
                os.environ["TELEGRAM_CHAT_ID"] = forbidden
                requests = self._capture()
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    ok = st.send_voice(self.audio, caption=BRIEFING_CAPTION)
                self.assertFalse(ok)
                self.assertEqual(requests, [])
                self.assertIn("refusing to send", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
