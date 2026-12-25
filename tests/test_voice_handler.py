import contextlib
import inspect
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import handle_telegram_voice as hv


class VoiceHandlerMainTests(unittest.TestCase):
    def setUp(self):
        self.replies = []
        self.audits = []
        self.downloads = []
        self.old = {
            "telegram_reply": hv.telegram_reply,
            "append_audit": hv.append_audit,
            "grounding_context": hv.grounding_context,
            "telegram_get_file": hv.telegram_get_file,
            "transcribe_voice": hv.transcribe_voice,
        }
        self.env_keys = (
            "TELEGRAM_BOT_TOKEN",
            "GEMINI_API_KEY",
            "VOICE_ENABLE_WRITES",
            "ENABLE_AUDIO_BRIEFING",
        )
        self.old_env = {k: os.environ.get(k) for k in self.env_keys}
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["GEMINI_API_KEY"] = "test-gemini-key"
        os.environ["VOICE_ENABLE_WRITES"] = "false"
        os.environ.pop("ENABLE_AUDIO_BRIEFING", None)

        hv.telegram_reply = lambda chat_id, message_id, text: self.replies.append(text)
        hv.append_audit = lambda entry: self.audits.append(entry)
        hv.grounding_context = lambda: "test context"

        def fake_download(file_id, dest, max_bytes=20 * 1024 * 1024):
            self.downloads.append((file_id, str(dest)))
            dest.write_bytes(b"fake-ogg")
            return True

        hv.telegram_get_file = fake_download
        hv.transcribe_voice = lambda prompt, audio_path=None: {
            "transcript": "hello from voice",
            "intent": "read_status",
            "reply_text": "You are on track.",
        }

    def tearDown(self):
        for name, value in self.old.items():
            setattr(hv, name, value)
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_voice_file_id_uses_module_tempfile_without_shadowing(self):
        main_source = inspect.getsource(hv.main)
        self.assertNotIn("import tempfile", main_source)
        rc = hv.main([
            "--chat-id", "123",
            "--message-id", "9",
            "--file-id", "file-abc",
            "--duration", "3",
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.downloads), 1)
        self.assertEqual(self.downloads[0][0], "file-abc")
        self.assertFalse(Path(self.downloads[0][1]).exists())
        self.assertTrue(self.replies)
        self.assertIn("Transcript: hello from voice", self.replies[-1])
        self.assertEqual(self.audits[-1]["intent"], "read_status")

    def test_temp_file_is_removed_when_download_raises(self):
        temp_paths = []

        def broken_download(file_id, dest, max_bytes=20 * 1024 * 1024):
            temp_paths.append(Path(dest))
            dest.write_bytes(b"partial")
            raise RuntimeError("network down")

        hv.telegram_get_file = broken_download
        with self.assertRaises(RuntimeError):
            hv.main(["--chat-id", "123", "--message-id", "9", "--file-id", "file-abc"])
        self.assertEqual(len(temp_paths), 1)
        self.assertFalse(temp_paths[0].exists())

    def test_missing_inputs_print_clear_error_context(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = hv.main(["--chat-id", "123", "--message-id", "9"])
        err = stderr.getvalue()
        self.assertEqual(rc, 2)
        self.assertIn("[voice-handler][ERROR]", err)
        self.assertIn("missing input", err)
        self.assertIn("--file-id", err)
        self.assertIn("chat_id=123", err)
        self.assertIn("message_id=9", err)
        self.assertIn("file_id=(none)", err)
        self.assertTrue(self.replies)
        self.assertIn("Send a voice note or a text command", self.replies[-1])

    def test_missing_chat_id_prints_clear_error_context(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = hv.main(["--file-id", "file-abc"])
        self.assertEqual(rc, 2)
        self.assertIn("missing required input --chat-id", stderr.getvalue())
        self.assertIn("chat_id=(missing)", stderr.getvalue())
        self.assertEqual(self.replies, [])

    def test_missing_bot_token_prints_clear_error_context(self):
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = hv.main(["--chat-id", "123", "--text", "hi"])
        self.assertEqual(rc, 2)
        self.assertIn("missing TELEGRAM_BOT_TOKEN", stderr.getvalue())
        self.assertIn("chat_id=123", stderr.getvalue())
        self.assertEqual(self.replies, [])

    def test_download_failure_prints_context_and_notifies_user(self):
        hv.telegram_get_file = lambda *args, **kwargs: False
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = hv.main(["--chat-id", "123", "--message-id", "9", "--file-id", "file-abc"])
        self.assertEqual(rc, 1)
        err = stderr.getvalue()
        self.assertIn("voice download failed", err)
        self.assertIn("file_id=file-abc", err)
        self.assertIn("chat_id=123", err)
        self.assertIn("could not download that voice note", self.replies[-1])

    def test_transcription_failure_prints_context_and_replies(self):
        def boom(prompt, audio_path=None):
            raise RuntimeError("quota exceeded")

        hv.transcribe_voice = boom
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = hv.main(["--chat-id", "123", "--message-id", "9", "--file-id", "file-abc"])
        self.assertEqual(rc, 0)
        err = stderr.getvalue()
        self.assertIn("transcription failed", err)
        self.assertIn("RuntimeError", err)
        self.assertIn("quota exceeded", err)
        self.assertIn("chat_id=123", err)
        self.assertIn("message_id=9", err)
        self.assertIn("file_id=file-abc", err)
        self.assertIn("couldn't transcribe that voice note", self.replies[-1])

    def test_text_command_does_not_require_download(self):
        rc = hv.main(["--chat-id", "123", "--message-id", "9", "--text", "log a short build step"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.downloads, [])
        self.assertTrue(self.replies)
        self.assertIn("Transcript: hello from voice", self.replies[-1])

    def test_default_model_is_current_gemini_flash_lite(self):
        self.assertEqual(hv.DEFAULT_GEMINI_MODEL, "gemini-3.5-flash-lite")
        source = Path(hv.__file__).read_text(encoding="utf-8")
        self.assertNotIn("gemini-2" + ".5", source)

    def test_transcribe_voice_uses_new_model_for_audio_and_text(self):
        calls = []

        class FakeResponse:
            text = '{"transcript":"ok","intent":"unknown","reply_text":"done"}'

        class FakeModels:
            def generate_content(self, *, model, contents, config):
                calls.append((model, len(contents)))
                return FakeResponse()

        class FakeClient:
            def __init__(self, api_key):
                self.models = FakeModels()

        class FakePart:
            @staticmethod
            def from_bytes(data, mime_type):
                return {"data": data, "mime_type": mime_type}

        fake_google = types.ModuleType("google")
        fake_genai = types.ModuleType("google.genai")
        fake_types = types.ModuleType("google.genai.types")
        fake_genai.Client = FakeClient
        fake_types.Part = FakePart
        fake_types.GenerateContentConfig = lambda **kwargs: kwargs
        fake_google.genai = fake_genai
        saved = {k: sys.modules.get(k) for k in ("google", "google.genai", "google.genai.types")}
        sys.modules.update({
            "google": fake_google,
            "google.genai": fake_genai,
            "google.genai.types": fake_types,
        })
        old_model = os.environ.pop("GEMINI_MODEL", None)
        hv.transcribe_voice = self.old["transcribe_voice"]
        try:
            with tempfile.TemporaryDirectory() as td:
                audio = Path(td) / "voice.ogg"
                audio.write_bytes(b"audio")
                voice_result = hv.transcribe_voice("voice prompt", audio)
            text_result = hv.transcribe_voice("text prompt", None)
        finally:
            if old_model is not None:
                os.environ["GEMINI_MODEL"] = old_model
            for key, value in saved.items():
                if value is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = value
        self.assertEqual(voice_result["transcript"], "ok")
        self.assertEqual(text_result["transcript"], "ok")
        self.assertEqual([c[0] for c in calls], ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite"])
        self.assertEqual(calls[0][1], 2)  # prompt + audio
        self.assertEqual(calls[1][1], 1)  # text only

    def test_transcribe_voice_requires_gemini_key(self):
        os.environ.pop("GEMINI_API_KEY", None)
        hv.transcribe_voice = self.old["transcribe_voice"]
        with self.assertRaises(RuntimeError) as ctx:
            hv.transcribe_voice("prompt", None)
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
