import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import failure_watchdog as wd
import send_telegram as st

AI_SPACE = "-1005632504727"
SOCIAL_HQ = "-1005664780089"
PUBLIC_CHANNEL = "@as_hakimo"
PUBLIC_CHANNEL_NUMERIC = "-1006031780707"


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


class DeliveryReceiptWritingTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.receipt_path = self.root / "data/.telegram_delivery_receipt.json"
        self.old_receipt = st.RECEIPT_FILE
        self.old_open = st.urllib.request.urlopen
        self.old_pace = st.SEND_SPACING_SECONDS
        self.old_env = {
            k: os.environ.get(k)
            for k in (
                "TELEGRAM_BOT_TOKEN",
                "TELEGRAM_CHAT_ID",
                "TELEGRAM_CHANNEL_ID",
                "TELEGRAM_HQ_CHAT_ID",
            )
        }
        st.RECEIPT_FILE = self.receipt_path
        st.SEND_SPACING_SECONDS = 0
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
        os.environ["TELEGRAM_CHANNEL_ID"] = PUBLIC_CHANNEL_NUMERIC
        os.environ["TELEGRAM_HQ_CHAT_ID"] = SOCIAL_HQ

    def tearDown(self):
        st.RECEIPT_FILE = self.old_receipt
        st.urllib.request.urlopen = self.old_open
        st.SEND_SPACING_SECONDS = self.old_pace
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def _read_receipt(self):
        return json.loads(self.receipt_path.read_text(encoding="utf-8"))

    def test_write_delivery_receipt_focus_and_voice_with_eat_timestamps_and_modes_map(self):
        now = datetime(2026, 12, 29, 9, 30, 15, tzinfo=timezone.utc)  # 12:30:15 EAT
        st.write_delivery_receipt("focus", True, 101, now, target_chat_id=AI_SPACE)
        st.write_delivery_receipt("voice", False, None, now, target_chat_id=AI_SPACE)

        receipt = self._read_receipt()
        self.assertEqual(receipt["last_delivered_mode"], "voice")
        self.assertEqual(receipt["last_delivered_date"], "2026-12-29")
        self.assertEqual(receipt["delivered_at_utc"], "2026-12-29T09:30:15+00:00")
        self.assertEqual(receipt["delivered_at_eat"], "2026-12-29 12:30:15")
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["target_chat_id"], AI_SPACE)

        self.assertEqual(set(receipt["modes"]), {"focus", "voice"})
        focus = receipt["modes"]["focus"]
        self.assertTrue(focus["ok"])
        self.assertEqual(focus["message_id"], 101)
        self.assertEqual(focus["last_delivered_date"], "2026-12-29")
        self.assertEqual(focus["delivered_at_eat"], "2026-12-29 12:30:15")
        voice = receipt["modes"]["voice"]
        self.assertFalse(voice["ok"])
        self.assertEqual(voice["message_id"], "")
        self.assertEqual(voice["target_chat_id"], AI_SPACE)
        # No lingering temp files after the atomic replace.
        self.assertEqual([p.name for p in self.receipt_path.parent.glob("*.tmp*")], [])

    def test_write_delivery_receipt_target_chat_id_reflects_override_not_raw_env(self):
        now = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)
        st.write_delivery_receipt(
            "jobs", True, 55, now, target_chat_id="-1009999999999"
        )
        receipt = self._read_receipt()
        self.assertEqual(receipt["target_chat_id"], "-1009999999999")
        self.assertEqual(receipt["modes"]["jobs"]["target_chat_id"], "-1009999999999")

    def test_send_message_captures_message_id_and_actual_chat_override(self):
        requests = []

        def fake_open(req, timeout=20):
            requests.append(req)
            return _Resp(body=b'{"ok":true,"result":{"message_id":777}}')

        st.urllib.request.urlopen = fake_open
        now = datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
        ok = st.send_message(
            "hello", chat_id="-1007777777777", mode="jobs", now=now
        )
        self.assertTrue(ok)
        self.assertEqual(len(requests), 1)
        receipt = self._read_receipt()
        entry = receipt["modes"]["jobs"]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["target_chat_id"], "-1007777777777")
        self.assertEqual(entry["message_id"], 777)
        self.assertEqual(entry["delivered_at_eat"], "2026-12-29 11:00:00")

    def test_focus_send_records_focus_mode_receipt(self):
        requests = []

        def fake_open(req, timeout=20):
            requests.append(req)
            return _Resp(body=b'{"ok":true,"result":{"message_id":42}}')

        st.urllib.request.urlopen = fake_open
        old_state = st.STATE_FILE
        st.STATE_FILE = self.root / "data/.telegram_state.json"
        try:
            st.send_focus(
                "Focus Check-in (2026-12-29)\n#1: tiny step",
                now=datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc),
            )
        finally:
            st.STATE_FILE = old_state
        self.assertEqual(len(requests), 1)
        body = urllib.parse.parse_qs(requests[0].data.decode("utf-8"))
        self.assertEqual(body["chat_id"], [AI_SPACE])
        entry = self._read_receipt()["modes"]["focus"]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["target_chat_id"], AI_SPACE)
        self.assertEqual(entry["message_id"], 42)

    def test_send_voice_captures_message_id_and_records_voice_receipt(self):
        audio = self.root / "briefing.mp3"
        audio.write_bytes(b"fake-mp3")
        requests = []

        def fake_open(req, timeout=30):
            requests.append(req)
            return _Resp(body=b'{"ok":true,"result":{"message_id":888}}')

        st.urllib.request.urlopen = fake_open
        now = datetime(2026, 12, 29, 2, 30, tzinfo=timezone.utc)
        ok = st.send_voice(audio, caption="Morning Command Package audio briefing", mode="voice", now=now)
        self.assertTrue(ok)
        self.assertEqual(len(requests), 1)
        self.assertIn(AI_SPACE.encode(), requests[0].data)
        entry = self._read_receipt()["modes"]["voice"]
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["target_chat_id"], AI_SPACE)
        self.assertEqual(entry["message_id"], 888)
        self.assertEqual(entry["delivered_at_eat"], "2026-12-29 05:30:00")

    def test_dry_run_path_writes_failed_receipt_without_network(self):
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        requests = []
        st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
        with redirect_stderr(io.StringIO()):
            ok = st.send_message("dry", mode="focus")
        self.assertFalse(ok)
        self.assertEqual(requests, [])
        entry = self._read_receipt()["modes"]["focus"]
        self.assertFalse(entry["ok"])
        self.assertEqual(entry["target_chat_id"], AI_SPACE)


class AiSpaceIsolationTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.audio = self.root / "voice.mp3"
        self.audio.write_bytes(b"audio")
        self.old_receipt = st.RECEIPT_FILE
        self.old_open = st.urllib.request.urlopen
        self.old_pace = st.SEND_SPACING_SECONDS
        self.old_env = {
            k: os.environ.get(k)
            for k in (
                "TELEGRAM_BOT_TOKEN",
                "TELEGRAM_CHAT_ID",
                "TELEGRAM_CHANNEL_ID",
                "TELEGRAM_HQ_CHAT_ID",
            )
        }
        st.RECEIPT_FILE = self.root / "data/receipt.json"
        st.SEND_SPACING_SECONDS = 0
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
        os.environ["TELEGRAM_CHANNEL_ID"] = PUBLIC_CHANNEL_NUMERIC
        os.environ["TELEGRAM_HQ_CHAT_ID"] = SOCIAL_HQ

    def tearDown(self):
        st.RECEIPT_FILE = self.old_receipt
        st.urllib.request.urlopen = self.old_open
        st.SEND_SPACING_SECONDS = self.old_pace
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def test_focus_rejects_forbidden_env_and_explicit_overrides(self):
        for forbidden in (PUBLIC_CHANNEL, PUBLIC_CHANNEL_NUMERIC, SOCIAL_HQ):
            with self.subTest(forbidden=forbidden):
                requests = []
                st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
                os.environ["TELEGRAM_CHAT_ID"] = forbidden
                with redirect_stderr(io.StringIO()):
                    ok = st.send_message("private focus", mode="focus")
                self.assertFalse(ok)
                self.assertEqual(requests, [])

                os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
                with redirect_stderr(io.StringIO()):
                    ok = st.send_message("private focus", chat_id=forbidden, mode="focus")
                self.assertFalse(ok)
                self.assertEqual(requests, [])

    def test_voice_rejects_forbidden_targets(self):
        for forbidden in (PUBLIC_CHANNEL, PUBLIC_CHANNEL_NUMERIC, SOCIAL_HQ):
            with self.subTest(forbidden=forbidden):
                requests = []
                st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
                os.environ["TELEGRAM_CHAT_ID"] = forbidden
                with redirect_stderr(io.StringIO()):
                    ok = st.send_voice(self.audio, mode="voice")
                self.assertFalse(ok)
                self.assertEqual(requests, [])

                os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
                with redirect_stderr(io.StringIO()):
                    ok = st.send_voice(self.audio, chat_id=forbidden, mode="voice")
                self.assertFalse(ok)
                self.assertEqual(requests, [])

    def test_private_modes_refuse_when_ai_space_env_missing(self):
        os.environ.pop("TELEGRAM_CHAT_ID", None)
        requests = []
        st.urllib.request.urlopen = lambda req, timeout=20: (requests.append(req), _Resp())[1]
        with redirect_stderr(io.StringIO()):
            self.assertFalse(st.send_message("focus", mode="focus"))
            self.assertFalse(st.send_voice(self.audio, mode="voice"))
        self.assertEqual(requests, [])


class WatchdogDeliveryReceiptTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.receipt_path = self.root / "receipt.json"
        self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
        self.old_env = {
            k: os.environ.get(k)
            for k in (
                "TELEGRAM_BOT_TOKEN",
                "TELEGRAM_CHAT_ID",
                "TELEGRAM_CHANNEL_ID",
                "TELEGRAM_HQ_CHAT_ID",
                "TELEGRAM_WATCHDOG_CHAT_ID",
                "TELEGRAM_DM_CHAT_ID",
                "WATCHDOG_FALLBACK_TO_TELEGRAM_CHAT_ID",
            )
        }
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        os.environ["TELEGRAM_CHAT_ID"] = AI_SPACE
        os.environ["TELEGRAM_WATCHDOG_CHAT_ID"] = SOCIAL_HQ
        os.environ.pop("TELEGRAM_DM_CHAT_ID", None)
        os.environ.pop("WATCHDOG_FALLBACK_TO_TELEGRAM_CHAT_ID", None)
        self.old_send = wd.send_telegram
        self.old_state = wd.STATE_FILE
        wd.STATE_FILE = self.root / "watchdog_state.json"
        self.alerts = []

        def fake_send(token, chat_id, text, timeout=15):
            self.alerts.append((token, chat_id, text))
            return True, "ok"

        wd.send_telegram = fake_send

    def tearDown(self):
        wd.send_telegram = self.old_send
        wd.STATE_FILE = self.old_state
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def _write_receipt(self, mode="focus", *, ok=True, target=AI_SPACE, age_hours=1.0):
        delivered = datetime.now(timezone.utc) - timedelta(hours=age_hours)
        receipt = {
            "modes": {
                mode: {
                    "last_delivered_mode": mode,
                    "target_chat_id": target,
                    "delivered_at_utc": delivered.isoformat(),
                    "ok": ok,
                    "message_id": 1,
                }
            }
        }
        self.receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    def _assert_fails_with_alert(self, mode="focus", max_age=24):
        self.alerts.clear()
        with redirect_stderr(io.StringIO()):
            result = wd.check_delivery_mode(mode, self.receipt_path, max_age, False)
        self.assertFalse(result)
        self.assertEqual(len(self.alerts), 1, "watchdog alert should be sent on failure")
        self.assertIn(mode, self.alerts[0][2])

    def test_passing_receipt_returns_true_without_alert(self):
        self._write_receipt("focus", ok=True, target=AI_SPACE, age_hours=1)
        self.assertTrue(wd.check_delivery_mode("focus", self.receipt_path, 24, True))
        self.assertEqual(self.alerts, [])

    def test_missing_receipt_triggers_alert(self):
        missing = self.root / "does-not-exist.json"
        self.alerts.clear()
        with redirect_stderr(io.StringIO()):
            result = wd.check_delivery_mode("focus", missing, 24, False)
        self.assertFalse(result)
        self.assertEqual(len(self.alerts), 1)

    def test_unreadable_receipt_triggers_alert(self):
        self.receipt_path.write_text("{not valid json", encoding="utf-8")
        self._assert_fails_with_alert("focus")

    def test_failed_receipt_triggers_alert(self):
        self._write_receipt("focus", ok=False, target=AI_SPACE, age_hours=0.1)
        self._assert_fails_with_alert("focus")

    def test_stale_receipt_triggers_alert(self):
        self._write_receipt("voice", ok=True, target=AI_SPACE, age_hours=30)
        self._assert_fails_with_alert("voice", max_age=24)

    def test_misrouted_receipt_triggers_alert(self):
        for target in (PUBLIC_CHANNEL, PUBLIC_CHANNEL_NUMERIC, SOCIAL_HQ):
            with self.subTest(target=target):
                self._write_receipt("focus", ok=True, target=target, age_hours=0.1)
                self._assert_fails_with_alert("focus")

    def test_strict_exit_cli_returns_nonzero_on_failure_and_zero_on_pass(self):
        missing = self.root / "missing.json"
        with redirect_stderr(io.StringIO()):
            rc = wd.main(
                [
                    "--check-delivery-mode",
                    "voice",
                    "--receipt-path",
                    str(missing),
                    "--strict-exit",
                ]
            )
        self.assertEqual(rc, 1)

        self._write_receipt("voice", ok=True, target=AI_SPACE, age_hours=0.1)
        with redirect_stderr(io.StringIO()):
            rc_ok = wd.main(
                [
                    "--check-delivery-mode",
                    "voice",
                    "--receipt-path",
                    str(self.receipt_path),
                    "--dry-run",
                    "--strict-exit",
                ]
            )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(len(self.alerts), 1)


if __name__ == "__main__":
    unittest.main()
