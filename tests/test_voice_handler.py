import contextlib
import inspect
import io
import os
import sys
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
        rc = hv.main(["--chat-id", "123", "--message-id", "9", "--text", "/status"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.downloads, [])
        self.assertTrue(self.replies)
        self.assertIn("Transcript: hello from voice", self.replies[-1])

    def test_transcribe_voice_requires_gemini_key(self):
        os.environ.pop("GEMINI_API_KEY", None)
        hv.transcribe_voice = self.old["transcribe_voice"]
        with self.assertRaises(RuntimeError) as ctx:
            hv.transcribe_voice("prompt", None)
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
