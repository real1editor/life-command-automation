import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sync_calendar_blocks as scb  # noqa: E402
import handle_telegram_voice as hv  # noqa: E402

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


class DotenvLoadingTests(unittest.TestCase):
    def test_load_dotenv_populates_unset_vars_only(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "# comment",
                        "GOOGLE_CLIENT_ID=from-file",
                        "export GOOGLE_REFRESH_TOKEN='ref-token'",
                        'GCAL_BATTLE_PLAN_CAL_ID="cal-id" # trailing note',
                        "GCAL_ENABLED=true",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.dict("os.environ", {"GOOGLE_CLIENT_ID": "from-shell"}, clear=True):
                loaded = scb.load_dotenv(env_file)
                import os

                self.assertEqual(os.environ["GOOGLE_CLIENT_ID"], "from-shell")
                self.assertEqual(os.environ["GOOGLE_REFRESH_TOKEN"], "ref-token")
                self.assertEqual(os.environ["GCAL_BATTLE_PLAN_CAL_ID"], "cal-id")
                self.assertEqual(os.environ["GCAL_ENABLED"], "true")
                self.assertEqual(loaded["GOOGLE_CLIENT_ID"], "from-file")

    def test_load_dotenv_missing_file_is_noop(self):
        loaded = scb.load_dotenv(ROOT / "does-not-exist.env")
        self.assertEqual(loaded, {})

    def test_resolve_access_token_accepts_google_oauth_names(self):
        captured = []

        def fake_open(req, timeout=20):
            captured.append(req)
            return FakeResponse({"access_token": "tok-from-google-names"})

        env = {
            "GOOGLE_CLIENT_ID": "cid",
            "GOOGLE_CLIENT_SECRET": "csecret",
            "GOOGLE_REFRESH_TOKEN": "rtok",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("urllib.request.urlopen", fake_open):
                token = scb.resolve_access_token()
        self.assertEqual(token, "tok-from-google-names")
        self.assertEqual(len(captured), 1)
        data = captured[0].data.decode("utf-8")
        self.assertIn("client_id=cid", data)
        self.assertIn("client_secret=csecret", data)
        self.assertIn("refresh_token=rtok", data)

    def test_resolve_access_token_accepts_gcal_names_and_access_token(self):
        env = {
            "GCAL_CLIENT_ID": "cid2",
            "GCAL_CLIENT_SECRET": "csecret2",
            "GCAL_REFRESH_TOKEN": "rtok2",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch(
                "urllib.request.urlopen",
                lambda req, timeout=20: FakeResponse({"access_token": "tok-gcal"}),
            ):
                self.assertEqual(scb.resolve_access_token(), "tok-gcal")
        with mock.patch.dict("os.environ", {"GCAL_ACCESS_TOKEN": "direct-token"}, clear=True):
            self.assertEqual(scb.resolve_access_token(), "direct-token")


class LiveCalendarQueryTests(unittest.TestCase):
    def _env(self, **overrides):
        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
            "GCAL_ACCESS_TOKEN": "test-token",
        }
        env.update(overrides)
        return env

    def test_list_battle_plan_events_returns_live_events_for_day(self):
        events = [
            {
                "id": "evt-1",
                "summary": "Battle Plan: Battle Plan #1: Money / Contract Move",
                "start": {"dateTime": f"{PLAN_DATE}T06:15:00+03:00", "timeZone": "Africa/Addis_Ababa"},
                "end": {"dateTime": f"{PLAN_DATE}T06:40:00+03:00", "timeZone": "Africa/Addis_Ababa"},
                "status": "confirmed",
            },
            {
                "id": "evt-2",
                "summary": "All-day thing",
                "start": {"date": PLAN_DATE},
                "end": {"date": "2026-12-26"},
            },
            {
                "id": "evt-cancelled",
                "summary": "Cancelled event",
                "start": {"dateTime": f"{PLAN_DATE}T09:00:00+03:00"},
                "end": {"dateTime": f"{PLAN_DATE}T09:30:00+03:00"},
                "status": "cancelled",
            },
        ]
        calls = []

        def fake_open(req, timeout=20):
            calls.append(req)
            return FakeResponse({"items": events})

        with mock.patch.dict("os.environ", self._env(), clear=True):
            with mock.patch("urllib.request.urlopen", fake_open):
                result = scb.list_battle_plan_events(PLAN_DATE)

        self.assertTrue(result["enabled"])
        self.assertEqual(result["plan_date"], PLAN_DATE)
        self.assertFalse(result["errors"])
        self.assertEqual([e["id"] for e in result["events"]], ["evt-2", "evt-1"])
        first = next(e for e in result["events"] if e["id"] == "evt-1")
        self.assertEqual(first["start"], "06:15")
        self.assertEqual(first["end"], "06:40")
        self.assertIn("Battle Plan #1", first["summary"])
        all_day = next(e for e in result["events"] if e["id"] == "evt-2")
        self.assertTrue(all_day["all_day"])

        self.assertEqual(len(calls), 1)
        url = calls[0].full_url
        parsed = urllib.parse.urlparse(url)
        self.assertIn("/calendars/cal-battle-plan/events", parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        # EAT day boundaries converted to UTC (UTC+3): 00:00 EAT == 21:00Z previous day.
        self.assertEqual(query["timeMin"], ["2026-12-24T21:00:00Z"])
        self.assertEqual(query["timeMax"], ["2026-12-25T21:00:00Z"])
        self.assertEqual(query["singleEvents"], ["true"])
        self.assertEqual(query["orderBy"], ["startTime"])

    def test_list_battle_plan_events_disabled_makes_no_calls(self):
        def fail_open(*args, **kwargs):
            raise AssertionError("urlopen should not be called when disabled")

        with mock.patch.dict("os.environ", self._env(GCAL_ENABLED="false"), clear=True):
            with mock.patch("urllib.request.urlopen", fail_open):
                result = scb.list_battle_plan_events(PLAN_DATE)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["events"], [])
        self.assertEqual(result["errors"], [])

    def test_list_battle_plan_events_refuses_primary_calendar(self):
        def fail_open(*args, **kwargs):
            raise AssertionError("urlopen should not be called for primary calendar")

        with mock.patch.dict(
            "os.environ", self._env(GCAL_BATTLE_PLAN_CAL_ID="primary"), clear=True
        ):
            with mock.patch("urllib.request.urlopen", fail_open):
                result = scb.list_battle_plan_events(PLAN_DATE)
        self.assertTrue(any("primary" in e for e in result["errors"]))
        self.assertEqual(result["events"], [])

    def test_calendar_fast_path_queries_live_events_when_enabled(self):
        fake_result = {
            "enabled": True,
            "plan_date": PLAN_DATE,
            "events": [
                {
                    "id": "evt-1",
                    "summary": "Battle Plan: Battle Plan #1: Money / Contract Move",
                    "start": "06:15",
                    "end": "06:40",
                    "all_day": False,
                    "location": "",
                    "status": "confirmed",
                }
            ],
            "errors": [],
        }
        with mock.patch.dict("os.environ", {"GCAL_ENABLED": "true"}, clear=False):
            with mock.patch.object(
                scb, "list_battle_plan_events", return_value=fake_result
            ) as mock_list:
                result = hv.fast_path_intent("calendar")
        self.assertIsNotNone(result)
        self.assertEqual(result["intent"], "read_calendar")
        self.assertIn("06:15–06:40", result["reply_text"])
        self.assertIn("Money / Contract Move", result["reply_text"])
        self.assertIn("Life Command — Battle Plan", result["reply_text"])
        mock_list.assert_called_once()

    def test_calendar_fast_path_static_when_disabled(self):
        with mock.patch.dict("os.environ", {"GCAL_ENABLED": "false"}, clear=False):
            with mock.patch.object(
                scb, "list_battle_plan_events", side_effect=AssertionError("should not query")
            ):
                result = hv.fast_path_intent("calendar")
        self.assertIsNotNone(result)
        self.assertEqual(result["intent"], "read_calendar")
        self.assertIn("GCAL_ENABLED is off", result["reply_text"])
        self.assertIn("06:15, 08:30, 16:00", result["reply_text"])


class CalendarMultiDayAndRoutingTests(unittest.TestCase):
    def _env(self, **overrides):
        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
            "GCAL_BUSY_CAL_IDS": "primary",
            "GCAL_ACCESS_TOKEN": "test-token",
        }
        env.update(overrides)
        return env

    def _fake_result(self):
        return {
            "enabled": True,
            "plan_date": PLAN_DATE,
            "dates": [PLAN_DATE, "2026-12-26"],
            "calendars": [
                {"id": "cal-battle-plan", "label": "Battle Plan"},
                {"id": "primary", "label": "Primary"},
            ],
            "events": [
                {
                    "id": "evt-1",
                    "summary": "Battle Plan: Money / Contract Move",
                    "start": "06:15",
                    "end": "06:40",
                    "date": PLAN_DATE,
                    "all_day": False,
                    "calendar_id": "cal-battle-plan",
                    "calendar_label": "Battle Plan",
                },
                {
                    "id": "evt-2",
                    "summary": "Team sync",
                    "start": "08:00",
                    "end": "08:30",
                    "date": "2026-12-26",
                    "all_day": False,
                    "calendar_id": "primary",
                    "calendar_label": "Primary",
                },
            ],
            "errors": [],
        }

    def test_multi_day_query_reads_utc_events_formatted_in_eat_with_sources(self):
        def fake_open(req, timeout=20):
            path = urllib.parse.urlparse(req.full_url).path
            if "/calendars/cal-battle-plan/events" in path:
                return FakeResponse(
                    {
                        "items": [
                            {
                                "id": "evt-1",
                                "summary": "Battle Plan: Money / Contract Move",
                                "start": {"dateTime": f"{PLAN_DATE}T03:15:00Z"},
                                "end": {"dateTime": f"{PLAN_DATE}T03:40:00Z"},
                            }
                        ]
                    }
                )
            if "/calendars/primary/events" in path:
                return FakeResponse(
                    {
                        "items": [
                            {
                                "id": "evt-2",
                                "summary": "Team sync",
                                "start": {"dateTime": "2026-12-26T05:00:00Z"},
                                "end": {"dateTime": "2026-12-26T05:30:00Z"},
                            }
                        ]
                    }
                )
            raise AssertionError(f"unexpected URL: {req.full_url}")

        with mock.patch.dict("os.environ", self._env(), clear=True):
            with mock.patch("urllib.request.urlopen", fake_open):
                result = scb.list_battle_plan_events(
                    PLAN_DATE, days=2, include_busy_calendars=True
                )

        self.assertEqual(result["dates"], [PLAN_DATE, "2026-12-26"])
        self.assertEqual(
            [(e["summary"], e["start"], e["end"], e["calendar_label"]) for e in result["events"]],
            [
                ("Battle Plan: Money / Contract Move", "06:15", "06:40", "Battle Plan"),
                ("Team sync", "08:00", "08:30", "Primary"),
            ],
        )
        self.assertEqual(result["events"][0]["date"], PLAN_DATE)
        self.assertEqual(result["events"][1]["date"], "2026-12-26")

        reply = hv.format_calendar_reply(result, PLAN_DATE)
        self.assertIn("Today (2026-12-25)", reply)
        self.assertIn("Tomorrow (2026-12-26)", reply)
        self.assertIn("06:15–06:40", reply)
        self.assertIn("Money / Contract Move", reply)
        self.assertIn("(Battle Plan)", reply)
        self.assertIn("08:00–08:30", reply)
        self.assertIn("Team sync", reply)
        self.assertIn("(Primary)", reply)

    def test_calendar_command_routes_to_live_two_day_multi_calendar_query(self):
        with mock.patch.dict("os.environ", {"GCAL_ENABLED": "true"}, clear=False):
            with mock.patch("eat_schedule.eat_date", return_value=PLAN_DATE):
                with mock.patch.object(
                    scb, "list_battle_plan_events", return_value=self._fake_result()
                ) as mock_list:
                    result = hv.fast_path_intent("/calendar")
        self.assertIsNotNone(result)
        self.assertEqual(result["intent"], "read_calendar")
        mock_list.assert_called_once_with(
            PLAN_DATE, days=2, include_busy_calendars=True
        )
        self.assertIn("06:15–06:40", result["reply_text"])
        self.assertIn("(Battle Plan)", result["reply_text"])
        self.assertIn("Team sync", result["reply_text"])
        self.assertIn("(Primary)", result["reply_text"])

    def test_calander_typo_alias_routes_same_as_calendar(self):
        for command in ("/calander", "/calander@my_bot", "calander"):
            with self.subTest(command=command):
                with mock.patch.dict("os.environ", {"GCAL_ENABLED": "true"}, clear=False):
                    with mock.patch("eat_schedule.eat_date", return_value=PLAN_DATE):
                        with mock.patch.object(
                            scb, "list_battle_plan_events", return_value=self._fake_result()
                        ) as mock_list:
                            result = hv.fast_path_intent(command)
                self.assertIsNotNone(result)
                self.assertEqual(result["intent"], "read_calendar")
                mock_list.assert_called_once_with(
                    PLAN_DATE, days=2, include_busy_calendars=True
                )
                self.assertIn("Team sync", result["reply_text"])

    def test_natural_language_schedule_queries_route_to_calendar(self):
        queries = [
            "what's on my calendar",
            "what is on my calendar for today and tomorrow",
            "my schedule today",
            "what is my schedule tomorrow",
            "today's schedule",
            "show my calendar",
            "what do I have on my agenda today",
            "upcoming events",
            "/calendar@my_bot",
        ]
        for query in queries:
            with self.subTest(query=query):
                with mock.patch.dict("os.environ", {"GCAL_ENABLED": "true"}, clear=False):
                    with mock.patch("eat_schedule.eat_date", return_value=PLAN_DATE):
                        with mock.patch.object(
                            scb, "list_battle_plan_events", return_value=self._fake_result()
                        ) as mock_list:
                            result = hv.fast_path_intent(query)
                self.assertIsNotNone(result)
                self.assertEqual(result["intent"], "read_calendar")
                mock_list.assert_called_once_with(
                    PLAN_DATE, days=2, include_busy_calendars=True
                )
                self.assertIn("Team sync", result["reply_text"])

    def test_missing_credentials_returns_clear_diagnostic_without_network(self):
        def fail_open(*args, **kwargs):
            raise AssertionError("urlopen should not be called without credentials")

        env = {
            "GCAL_ENABLED": "true",
            "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("urllib.request.urlopen", fail_open):
                result = scb.list_battle_plan_events(
                    PLAN_DATE, days=2, include_busy_calendars=True
                )
                with mock.patch("eat_schedule.eat_date", return_value=PLAN_DATE):
                    reply = hv.fast_path_intent("/calendar")["reply_text"]
        self.assertEqual(result["events"], [])
        self.assertTrue(any("credentials" in e for e in result["errors"]))
        self.assertIn("Could not read calendar", reply)
        self.assertIn("credentials", reply)

    def test_unreachable_calendar_returns_diagnostic_without_crashing(self):
        def broken_open(req, timeout=20):
            raise OSError("network unreachable")

        with mock.patch.dict(
            "os.environ",
            {
                "GCAL_ENABLED": "true",
                "GCAL_BATTLE_PLAN_CAL_ID": "cal-battle-plan",
                "GCAL_ACCESS_TOKEN": "test-token",
                "GCAL_BUSY_CAL_IDS": "primary",
            },
            clear=True,
        ):
            with mock.patch("urllib.request.urlopen", broken_open):
                with mock.patch("eat_schedule.eat_date", return_value=PLAN_DATE):
                    reply = hv.calendar_reply()
        self.assertIn("Could not read calendar", reply)
        self.assertIn("request failed", reply)


if __name__ == "__main__":
    unittest.main()
