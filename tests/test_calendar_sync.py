import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sync_calendar_blocks as scb  # noqa: E402

PLAN_DATE = "2026-12-25"


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CalendarSyncTestCase(unittest.TestCase):
    def setUp(self):
        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
            "GCAL_ACCESS_TOKEN": "test-token",
            "GCAL_BUSY_CAL_IDS": "primary",
        }
        self.env_patch = mock.patch.dict("os.environ", env, clear=False)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_disabled_by_default(self):
        with mock.patch.dict("os.environ", {"GCAL_ENABLED": "false"}, clear=False):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["created"], [])

    def test_default_conflict_free_placement(self):
        def mock_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "freeBusy" in url:
                return FakeResponse({"calendars": {"primary": {"busy": []}}})
            elif "events" in url:
                if req.get_method() == "GET":
                    return FakeResponse({"items": []})
                elif req.get_method() == "POST":
                    return FakeResponse({"id": "evt-new"})
            return FakeResponse({})

        with mock.patch("urllib.request.urlopen", side_effect=mock_urlopen):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["created"]), 3)

    def test_automatic_shifting_around_busy_block_with_buffer(self):
        # Busy block on primary from 06:10 to 06:30 EAT.
        # Anchor 06:15 collides with busy (06:10-06:30) + 10m buffer (06:00-06:40).
        # Should shift forward in 15-min increments to 06:45.
        posted_bodies = []

        def mock_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "freeBusy" in url:
                return FakeResponse({
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": f"{PLAN_DATE}T06:10:00+03:00",
                                    "end": f"{PLAN_DATE}T06:30:00+03:00",
                                }
                            ]
                        }
                    }
                })
            elif "events" in url:
                if req.get_method() == "GET":
                    return FakeResponse({"items": []})
                elif req.get_method() == "POST":
                    body = json.loads(req.data.decode("utf-8")) if req.data else {}
                    posted_bodies.append(body)
                    return FakeResponse({"id": "evt-new"})
            return FakeResponse({})

        with mock.patch("urllib.request.urlopen", side_effect=mock_urlopen):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["errors"])
        self.assertEqual(len(posted_bodies), 3)
        # First block (slot_0615) should start at 06:45 instead of 06:15
        slot1_start = posted_bodies[0]["start"]["dateTime"]
        self.assertIn("T06:45:00", slot1_start)

    def test_calendar_full_graceful_skip(self):
        def mock_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "freeBusy" in url:
                return FakeResponse({
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": f"{PLAN_DATE}T06:00:00+03:00",
                                    "end": f"{PLAN_DATE}T20:00:00+03:00",
                                }
                            ]
                        }
                    }
                })
            elif "events" in url:
                if req.get_method() == "GET":
                    return FakeResponse({"items": []})
            return FakeResponse({})

        with mock.patch("urllib.request.urlopen", side_effect=mock_urlopen):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertIn("slot_0615", result["calendar_full"])
        self.assertIn("slot_0830", result["calendar_full"])
        self.assertIn("slot_1600", result["calendar_full"])

    def test_idempotent_upsert_and_snoozed_skip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "focus_state.json"
            state_path.write_text(json.dumps({PLAN_DATE: {"slot_0615": "snoozed"}}), encoding="utf-8")

            def mock_urlopen(req, timeout=20):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if "freeBusy" in url:
                    return FakeResponse({"calendars": {"primary": {"busy": []}}})
                elif "events" in url:
                    if req.get_method() == "GET":
                        return FakeResponse({"items": []})
                    elif req.get_method() == "POST":
                        return FakeResponse({"id": "evt-new"})
                return FakeResponse({})

            with mock.patch("urllib.request.urlopen", side_effect=mock_urlopen):
                result = scb.sync_calendar_blocks(PLAN_DATE, focus_state_path=state_path)
            self.assertEqual(result["skipped_slots"], ["slot_0615"])
            self.assertNotIn("slot_0615", result["created"])


if __name__ == "__main__":
    unittest.main()
