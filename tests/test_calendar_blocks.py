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


class FakeHTTP:
    """Mock urllib.request.urlopen for the Google Calendar client."""

    def __init__(self, list_payload=None, patch_payload=None):
        self.list_payload = list_payload or {"items": []}
        self.patch_payload = patch_payload or {}
        self.calls = []
        self.patch_bodies = []
        self.post_bodies = []

    def __call__(self, req, timeout=None):
        method = req.get_method()
        url = req.full_url
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        body = None
        if req.data:
            try:
                body = json.loads(req.data.decode("utf-8"))
            except Exception:
                body = None
        self.calls.append(
            {
                "method": method,
                "url": url,
                "path": parsed.path,
                "query": query,
                "body": body,
            }
        )
        if method == "GET":
            return FakeResponse(self.list_payload)
        if method == "POST":
            if "freeBusy" in url:
                return FakeResponse({"calendars": {"primary": {"busy": []}}})
            if body is not None:
                self.post_bodies.append(body)
            return FakeResponse({"id": f"evt-{len(self.post_bodies)}"})
        if method == "PATCH":
            if body is not None:
                self.patch_bodies.append(body)
            return FakeResponse({"id": "evt-existing", "status": "updated"})
        if method == "DELETE":
            return FakeResponse({"id": "evt-deleted", "status": "deleted"})
        raise AssertionError(f"unexpected method {method}")


def existing_event(slot_key: str, event_id: str) -> dict:
    return {
        "id": event_id,
        "summary": f"Battle Plan (existing {slot_key})",
        "start": {"dateTime": f"{PLAN_DATE}T06:15:00+03:00", "timeZone": "Africa/Addis_Ababa"},
        "end": {"dateTime": f"{PLAN_DATE}T06:40:00+03:00", "timeZone": "Africa/Addis_Ababa"},
        "extendedProperties": {
            "private": {
                "source": scb.SOURCE,
                "plan_date": PLAN_DATE,
                "slot_key": slot_key,
            }
        },
    }


def clean_env():
    import os

    env = dict(os.environ)
    for key in list(env):
        if key.startswith("GCAL_"):
            env.pop(key)
    return env


class CalendarBlocksTests(unittest.TestCase):
    def setUp(self):
        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
            "GCAL_ACCESS_TOKEN": "test-token",
        }
        self.env_patch = mock.patch.dict("os.environ", env, clear=False)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_disabled_by_default(self):
        with mock.patch.dict("os.environ", clean_env(), clear=True):
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["created"], [])
        self.assertEqual(result["updated"], [])
        self.assertEqual(result["skipped_slots"], [])
        self.assertEqual(result["errors"], [])
        self.assertEqual(fake.calls, [])

    def test_never_touches_primary_calendar(self):
        env = clean_env()
        env["GCAL_ENABLED"] = "true"
        env["GCAL_BATTLE_PLAN_CAL_ID"] = "primary"
        with mock.patch.dict("os.environ", env, clear=True):
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertTrue(any("primary" in e for e in result["errors"]))
        self.assertEqual(fake.calls, [])

    def test_missing_calendar_id_is_refused(self):
        env = clean_env()
        env["GCAL_ENABLED"] = "true"
        with mock.patch.dict("os.environ", env, clear=True):
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertTrue(any("not configured" in e for e in result["errors"]))
        self.assertEqual(fake.calls, [])

    def test_creates_three_blocks_with_private_property_keys(self):
        fake = FakeHTTP()
        with mock.patch("urllib.request.urlopen", fake):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["errors"])
        self.assertEqual(result["created"], [s["slot_key"] for s in scb.SLOTS])
        self.assertEqual(result["updated"], [])
        self.assertEqual(len(fake.post_bodies), 3)
        # One list call, one freeBusy call, plus three create calls.
        self.assertEqual(len(fake.calls), 5)
        get_call = fake.calls[0]
        self.assertIn(f"/calendars/cal-battle-plan/events", get_call["path"])
        self.assertIn("privateExtendedProperty=source%3Dlife-command-automation", get_call["url"])
        self.assertIn(
            f"privateExtendedProperty=plan_date%3D{PLAN_DATE}", get_call["url"]
        )
        for slot, body in zip(scb.SLOTS, fake.post_bodies):
            priv = body["extendedProperties"]["private"]
            self.assertEqual(priv["source"], "life-command-automation")
            self.assertEqual(priv["plan_date"], PLAN_DATE)
            self.assertIn(priv["slot_key"], [s["slot_key"] for s in scb.SLOTS])
            self.assertEqual(body["start"]["timeZone"], "Africa/Addis_Ababa")
            self.assertIn(
                f"T{slot['start']}:00+03:00", body["start"]["dateTime"]
            )
            self.assertIn(
                f"T{slot['end']}:00+03:00", body["end"]["dateTime"]
            )
        self.assertEqual(
            [b["extendedProperties"]["private"]["slot_key"] for b in fake.post_bodies],
            [s["slot_key"] for s in scb.SLOTS],
        )

    def test_upsert_is_idempotent_patch_existing(self):
        existing = [existing_event("slot_0615", "evt-existing")]
        fake = FakeHTTP(list_payload={"items": existing})
        with mock.patch("urllib.request.urlopen", fake):
            result = scb.sync_calendar_blocks(PLAN_DATE)
        self.assertFalse(result["errors"])
        self.assertEqual(result["updated"], ["slot_0615"])
        self.assertEqual(
            result["created"],
            [s["slot_key"] for s in scb.SLOTS if s["slot_key"] != "slot_0615"],
        )
        patch_calls = [c for c in fake.calls if c["method"] == "PATCH"]
        self.assertEqual(len(patch_calls), 1)
        self.assertIn("/events/evt-existing", patch_calls[0]["path"])
        self.assertEqual(
            patch_calls[0]["body"]["extendedProperties"]["private"]["slot_key"],
            "slot_0615",
        )
        self.assertEqual(len(fake.post_bodies), 2)

    def test_skips_snoozed_slot_from_focus_state(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "focus_state.json"
            state_path.write_text(
                json.dumps({PLAN_DATE: {"slot_0615": "snoozed"}}),
                encoding="utf-8",
            )
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE, focus_state_path=state_path)
        self.assertFalse(result["errors"])
        self.assertEqual(result["skipped_slots"], ["slot_0615"])
        self.assertEqual(result["created"], ["slot_0830", "slot_1600"])
        self.assertEqual(len(fake.post_bodies), 2)

    def test_skips_skipped_status_from_focus_state(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "focus_state.json"
            state_path.write_text(
                json.dumps({"2026-12-25": {"slot_1600": {"status": "skipped"}}}),
                encoding="utf-8",
            )
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE, focus_state_path=state_path)
        self.assertEqual(result["skipped_slots"], ["slot_1600"])
        self.assertEqual(result["created"], ["slot_0615", "slot_0830"])

    def test_all_slots_blocked_makes_no_http_calls(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "focus_state.json"
            state_path.write_text(
                json.dumps(
                    {
                        PLAN_DATE: {
                            "slot_0615": "snoozed",
                            "slot_0830": "skipped",
                            "slot_1600": "snooze",
                        }
                    }
                ),
                encoding="utf-8",
            )
            fake = FakeHTTP()
            with mock.patch("urllib.request.urlopen", fake):
                result = scb.sync_calendar_blocks(PLAN_DATE, focus_state_path=state_path)
        self.assertEqual(
            result["skipped_slots"],
            [s["slot_key"] for s in scb.SLOTS],
        )
        self.assertEqual(result["created"], [])
        self.assertEqual(result["updated"], [])
        self.assertEqual(result["errors"], [])
        self.assertEqual(fake.calls, [])

    def test_workflow_has_optional_calendar_step(self):
        text = (ROOT / ".github/workflows/morning-command.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/sync_calendar_blocks.py", text)
        self.assertIn("GCAL_BATTLE_PLAN_CAL_ID", text)
        self.assertIn("GCAL_BUSY_CAL_IDS", text)
        self.assertIn("GOOGLE_CLIENT_ID", text)
        self.assertIn("vars.GCAL_ENABLED", text)
        self.assertIn("continue-on-error: true", text)


if __name__ == "__main__":
    unittest.main()
