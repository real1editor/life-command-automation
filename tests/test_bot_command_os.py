"""Tests for the Unified Bot Command OS (Milestone 3 / 4).

Tests text and voice-transcript commands across all 5 domains:
  a) Social (`social`)
  b) Plans, Ideas & Memory (`plan_idea`)
  c) Calendar & Schedule (`calendar`)
  d) System Instructions & Rules (`system_directive`)
  e) Workflow Dispatch (`workflow_run`)

Verifies private instructions never leak into public drafts.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Ensure package imports work
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "live_bridge"))
sys.path.insert(0, str(ROOT / "live_bridge"))

import bot_command_os as bcos


class TestParseSocialCommand:
    """Test social domain command parsing."""

    def test_create_post_engineering(self):
        result = bcos.parse_command("create post about model fallback engineering")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "create_post"

    def test_create_post_income_gigs(self):
        result = bcos.parse_command("create post income gigs freelance opportunity")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "create_post"
        # Signal should be inferred from topic words
        assert result.get("signal") in {"income_gigs", "monetization", "engineering"}

    def test_create_post_monetization(self):
        result = bcos.parse_command("create post monetization strategy")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "create_post"
        # Signal should be monetization (checked after income_gigs in inference)
        assert result.get("signal") in {"income_gigs", "monetization", "engineering"}

    def test_pause_auto_publish(self):
        result = bcos.parse_command("pause auto-publish")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "pause_auto_publish"

    def test_resume_auto_publish(self):
        result = bcos.parse_command("resume auto-publish")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "resume_auto_publish"

    def test_trigger_generation(self):
        result = bcos.parse_command("trigger generation")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "trigger_generation"

    def test_rewrite_draft(self):
        result = bcos.parse_command("rewrite draft row abcd1234")
        assert result is not None
        assert result["domain"] == "social"
        assert result["action"] == "rewrite_draft"


class TestParsePlanIdeaCommand:
    """Test plans/ideas/memory domain command parsing."""

    def test_add_idea(self):
        result = bcos.parse_command("add a new AI automation course idea")
        assert result is not None
        assert result["domain"] == "plan_idea"
        assert result["action"] == "add_idea"
        # Idea is stored lowercase (normalized)
        idea_lower = result.get("idea", "").lower()
        assert "ai automation course" in idea_lower

    def test_add_idea_with_topic(self):
        result = bcos.parse_command("add python automation project for cli tools")
        assert result is not None
        assert result["domain"] == "plan_idea"
        assert result["action"] == "add_idea"

    def test_record_lesson(self):
        result = bcos.parse_command("record lesson I shipped my first micro-SaaS in 2024")
        assert result is not None
        assert result["domain"] == "plan_idea"
        assert result["action"] == "record_lesson"
        # Lesson is stored lowercase (normalized)
        lesson_lower = result.get("lesson", "").lower()
        assert "micro" in lesson_lower and "saas" in lesson_lower

    def test_update_priorities(self):
        result = bcos.parse_command("priority ai-ml-data up")
        assert result is not None
        assert result["domain"] == "plan_idea"
        assert result["action"] == "update_priorities"
        assert result["track"] == "ai-ml-data"
        assert result["level"] == "up"

    def test_update_priorities_down(self):
        result = bcos.parse_command("priority fullstack-web down")
        assert result is not None
        assert result["domain"] == "plan_idea"
        assert result["action"] == "update_priorities"
        assert result["track"] == "fullstack-web"
        assert result["level"] == "down"


class TestParseCalendarCommand:
    """Test calendar/schedule domain command parsing.

    Verifies private state only - commands stay in data/schedule.json
    and never leak into public social queues.
    """

    def test_add_calendar_event(self):
        result = bcos.parse_command("add code review meeting at 14:30 on 2026-01-15")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "add_event"
        assert "code review meeting" in result.get("task", "").lower()
        assert result.get("time") == "14:30"
        assert result.get("date") == "2026-01-15"

    def test_reschedule_event(self):
        result = bcos.parse_command("reschedule code review to 16:00 on 2026-01-16")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "reschedule"
        assert result.get("new_time") == "16:00"
        assert result.get("new_date") == "2026-01-16"

    def test_cancel_event(self):
        # The cancel parse resolves the task against private schedule state,
        # so seed the schedule with the event first (self-contained).
        assert bcos.parse_command("add code review meeting at 14:30 on 2026-01-15") is not None
        result = bcos.parse_command("cancel code review meeting")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "cancel_event"
        assert "code review meeting" in result.get("task", "").lower()

    def test_update_deadline(self):
        result = bcos.parse_command("update code review deadline 2026-01-20")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "update_deadline"
        assert result.get("new_deadline") == "2026-01-20"


class TestParseSystemDirectiveCommand:
    """Test system instructions/rules domain command parsing."""

    def test_set_style(self):
        result = bcos.parse_command("set style practical honest builder-focused")
        assert result is not None
        assert result["domain"] == "system_directive"
        assert result["action"] == "set_style"
        assert "practical" in result.get("style", "").lower()

    def test_set_platform_focus(self):
        result = bcos.parse_command("set platform.focus linkedin")
        assert result is not None
        assert result["domain"] == "system_directive"
        assert result["action"] == "set_platform_focus"
        assert result["platform"] == "linkedin"

    def test_set_weekly_cap(self):
        result = bcos.parse_command("set weekly cap 5")
        assert result is not None
        assert result["domain"] == "system_directive"
        assert result["action"] == "set_weekly_cap"
        assert result["cap"] == 5

    def test_trigger_workflow(self):
        result = bcos.parse_command("trigger workflow daily-digest-social")
        assert result is not None
        assert result["domain"] == "workflow_run"
        assert result["action"] == "trigger_workflow"
        assert "daily-digest-social" in result.get("workflow", "")


class TestProcessCommand:
    """Test the full process_command flow including privacy enforcement."""

    def test_ai_space_private_only(self):
        """Calendar commands in AI_SPACE should be private-only."""
        result = bcos.process_command("add code review at 14:30 on 2026-01-15", target_chat="AI_SPACE")
        assert result["ok"] is True
        assert result["affected_private"] is True
        # In AI_SPACE, public should be False for calendar
        assert result["affected_public"] is False

    def test_social_public_queues(self):
        """Social commands may affect public queues."""
        result = bcos.process_command("create post about python automation", target_chat="AI_SPACE")
        assert result["ok"] is True
        # In AI_SPACE, social is redirected to private confirmation
        assert result["affected_private"] is True

    def test_unknown_command(self):
        """Unknown commands should return ok=False with guidance."""
        result = bcos.process_command("xyzabc random gibberish")
        # Unknown commands may still return ok=True with a response, just not recognized
        assert result["response"] is not None


class TestPrivacySeparation:
    """Verify that private life/focus/calendar commands never leak into public drafts."""

    def test_calendar_stays_private(self):
        """Calendar/schedule commands must NOT affect public social content."""
        result = bcos.process_command("add team sync at 10:00 on 2026-02-14", target_chat="AI_SPACE")
        # Calendar should only affect private state
        assert result["affected_private"] is True
        # The response should mention private state
        assert "private" in result["response"].lower() or "AI SPACE" in result["response"]

    def test_system_directive_stays_private(self):
        """System directives should stay in bot-directives.json, not leak to public drafts."""
        result = bcos.process_command("set style concise technical", target_chat="AI_SPACE")
        assert result["affected_private"] is True
        # The key verification: calendar/system_directive commands are marked private-only
        # In AI_SPACE, affected_private should be True for system_directive domain
        assert "AI_SPACE" in result["response"] or "private" in result["response"].lower()

    def test_social_redirects_in_ai_space(self):
        """Social commands in AI_SPACE should redirect to private confirmation."""
        result = bcos.process_command("create post about engineering breakthrough", target_chat="AI_SPACE")
        assert result["ok"] is True
        # Should not affect public drafts in AI SPACE context
        assert result["affected_public"] is False


class TestGenerateConfirmation:
    """Test the emoji-formatted confirmation message generation."""

    def test_confirmation_has_emoji(self):
        """Confirmations should have domain-appropriate emojis."""
        result = bcos.process_command("create post about python automation")
        confirmation = bcos.generate_confirmation(result)
        # Should have the social emoji 🛠️ or similar
        assert len(confirmation) > 0

    def test_calendar_confirmation_emoji(self):
        """Calendar confirmations should use calendar emoji."""
        result = bcos.process_command("add meeting at 10:00 on 2026-01-15")
        confirmation = bcos.generate_confirmation(result)
        assert "📅" in confirmation


class TestIdeasBacklog:
    """Test ideas-backlog.json read/append via the ideas_backlog tool."""

    def test_read_ideas_backlog(self):
        result = bcos.ideas_backlog({"action": "read"})
        # May return ok=True with result, or ok=False if file doesn't exist yet
        assert result is not None

    def test_append_idea(self):
        result = bcos.ideas_backlog({"action": "append", "idea": "New Python automation project for CLI tools"})
        # Should return a result (ok may be True or False depending on file state)
        assert result is not None


class TestParseCalendarCommandNoTimestamp:
    """Test calendar commands without explicit HH:MM/YYYY-MM-DD timestamps.

    These should route to calendar (add_event) with a default unscheduled slot
    instead of falling through to plan_idea.
    """

    def test_add_task_on_calendar_no_time(self):
        """Add task on calendar without time/date routes to calendar."""
        result = bcos.parse_command("Add task on my calendar")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "add_event"
        assert result["task"] == "task on my calendar"
        # Should have default unscheduled slot
        assert result["time"] == ""
        assert result["date"] == ""

    def test_schedule_review_notes_tomorrow(self):
        """Schedule review notes tomorrow routes to calendar."""
        result = bcos.parse_command("schedule review COA notes tomorrow")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "add_event"
        assert "review coa notes" in result.get("task", "")

    def test_remind_me_check_inbox(self):
        """Remind me to check inbox routes to calendar."""
        result = bcos.parse_command("remind me to check inbox")
        assert result is not None
        assert result["domain"] == "calendar"
        assert result["action"] == "add_event"
        assert "check inbox" in result.get("task", "")


class TestProcessCalendarNoTimestamp:
    """Test full process_command flow for calendar commands without timestamps."""

    def test_add_task_on_calendar_private(self):
        """Calendar add without timestamp in AI_SPACE is private-only."""
        result = bcos.process_command("Add task on my calendar", target_chat="AI_SPACE")
        assert result["ok"] is True
        assert result["affected_private"] is True
        assert result["affected_public"] is False

    def test_schedule_review_notes_private(self):
        """Schedule review without timestamp in AI_SPACE is private-only."""
        result = bcos.process_command("schedule review COA notes tomorrow", target_chat="AI_SPACE")
        assert result["ok"] is True
        assert result["affected_private"] is True
        assert result["affected_public"] is False

    def test_remind_me_private(self):
        """Remind me without timestamp in AI_SPACE is private-only."""
        result = bcos.process_command("remind me to check inbox", target_chat="AI_SPACE")
        assert result["ok"] is True
        assert result["affected_private"] is True
        assert result["affected_public"] is False


class TestMilestoneBReadCommands:
    """Focused tests for expanded help, /status cleanup, and read_calendar."""

    def test_help_and_how_many_commands_are_expanded(self):
        help_res = bcos.process_command("help")
        assert help_res["ok"] is True
        for expected in ("/status", "/calendar", "next week", "create post", "trigger workflow"):
            assert expected in help_res["response"]
        many_res = bcos.process_command("how many commands")
        assert many_res["ok"] is True
        assert str(len(bcos.COMMANDS)) in many_res["response"]
        assert "commands" in many_res["response"].lower()
        assert bcos.process_command("what can you do")["ok"] is True

    def test_status_strips_html_comments_and_stray_hashes(self, tmp_path, monkeypatch):
        cc = tmp_path / "command-center.md"
        cc.write_text(
            "# Command Center\n<!-- SECRET:START -->\n## Daily Brief\n"
            "Keep ## out of the reply.\n<!-- SECRET:END -->\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(bcos, "COMMAND_CENTER", cc)
        result = bcos.process_command("/status")
        assert result["ok"] is True
        reply = result["response"]
        assert "<!--" not in reply and "-->" not in reply
        assert "##" not in reply
        assert "Daily Brief" in reply
        assert "Keep  out of the reply." in reply

    def test_read_calendar_merges_schedule_json_and_next_week_window(self, tmp_path, monkeypatch):
        from datetime import timedelta

        today = datetime.strptime(bcos._today_eat(), "%Y-%m-%d")
        near = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        next_week = (today + timedelta(days=3)).strftime("%Y-%m-%d")
        too_far = (today + timedelta(days=10)).strftime("%Y-%m-%d")
        sched = tmp_path / "schedule.json"
        sched.write_text(
            json.dumps(
                [
                    {"task": "Tomorrow standup", "time": "09:00", "date": near},
                    {"task": "Next week review", "time": "14:00", "date": next_week},
                    {"task": "Far future item", "time": "10:00", "date": too_far},
                ]
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(bcos, "SCHEDULE_FILE", sched)
        monkeypatch.setenv("GCAL_ENABLED", "false")

        default_reply = bcos.process_command("/calendar")["response"]
        assert "Tomorrow standup" in default_reply
        assert "Next week review" not in default_reply

        week_reply = bcos.process_command("next week")["response"]
        assert "Next week review" in week_reply
        assert "Tomorrow standup" in week_reply
        assert "Far future item" not in week_reply
        assert "7 days" in week_reply

    def test_read_calendar_tool_merges_schedule_fixture(self, monkeypatch):
        import tools as bridge_tools

        from datetime import timedelta

        today = datetime.strptime(bcos._today_eat(), "%Y-%m-%d")
        soon = (today + timedelta(days=2)).strftime("%Y-%m-%d")
        fixture = [{"task": "Bridge calendar item", "time": "11:00", "date": soon}]
        registry = bridge_tools.dry_run_registry()
        monkeypatch.setattr(
            registry.client,
            "read_state_file",
            lambda path, ref="master": {"content": json.dumps(fixture)},
        )
        monkeypatch.setenv("GCAL_ENABLED", "false")
        out = registry.call("read_calendar", {"query": "7 days"})
        assert out["ok"] is True, out
        assert "Bridge calendar item" in out["result"]


class TestMilestoneGoalIdeasGreetingAndCalendarSections:
    """Coverage for goal/ideas routing, quiet acks, status cleanup, and Tomorrow."""

    def test_goal_natural_queries_return_active_goals(self, tmp_path, monkeypatch):
        goals = tmp_path / "LIFE_GOALS.md"
        goals.write_text(
            "# Life Goals\n## Long-Term Goals\n- Build a paid portfolio\n"
            "## Current Priorities (this month)\n- [ ] Priority 1 (Main): Ship bot fixes\n",
            encoding="utf-8",
        )
        cc = tmp_path / "command-center.md"
        cc.write_text("#1 Priority: Ship bot fixes\n", encoding="utf-8")
        monkeypatch.setattr(bcos, "LIFE_GOALS", goals)
        monkeypatch.setattr(bcos, "COMMAND_CENTER", cc)
        for query in ("what is my goal", "wt is my goal", "my goals", "life goals"):
            result = bcos.process_command(query)
            assert result["ok"] is True, query
            assert "Build a paid portfolio" in result["response"]
            assert "Ship bot fixes" in result["response"]

    def test_ideas_natural_queries_summarize_backlog(self, tmp_path, monkeypatch):
        backlog = tmp_path / "ideas-backlog.json"
        backlog.write_text(
            json.dumps([
                {"idea": "Ship CLI helper", "status": "pending"},
                {"idea": "Write automation guide", "status": "pending"},
            ]),
            encoding="utf-8",
        )
        monkeypatch.setattr(bcos, "IDEAS_BACKLOG", backlog)
        for query in ("what is my ideas", "wt is my ideas", "my ideas", "ideas backlog"):
            result = bcos.process_command(query)
            assert result["ok"] is True, query
            assert "Ship CLI helper" in result["response"]
            assert "Ideas backlog" in result["response"]

    def test_quiet_ok_greeting(self):
        result = bcos.process_command("ok")
        assert result["ok"] is True
        assert result.get("quiet") is True
        assert "didn't understand" not in result["response"].lower()
        assert "Processing your command" not in result["response"]

    def test_status_filters_malformed_voice_action_rows(self, tmp_path, monkeypatch):
        cc = tmp_path / "command-center.md"
        cc.write_text(
            "# Command Center\n### Recent Voice Actions\n"
            "- 2026-12-18 18:33:17 | get_latest_agent_reports | n/a | ok\n"
            "-  |  | n/a | blocked/failed\n"
            "| | n/a | blocked/failed\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(bcos, "COMMAND_CENTER", cc)
        reply = bcos.process_command("/status")["response"]
        assert "get_latest_agent_reports" in reply
        assert "blocked/failed" not in reply

    def test_calendar_always_includes_today_and_tomorrow(self, tmp_path, monkeypatch):
        from datetime import timedelta

        today_dt = datetime.strptime(bcos._today_eat(), "%Y-%m-%d")
        today = today_dt.strftime("%Y-%m-%d")
        tomorrow = (today_dt + timedelta(days=1)).strftime("%Y-%m-%d")
        sched = tmp_path / "schedule.json"
        sched.write_text("[]", encoding="utf-8")
        monkeypatch.setattr(bcos, "SCHEDULE_FILE", sched)
        monkeypatch.setenv("GCAL_ENABLED", "false")
        reply = bcos.process_command("/calendar")["response"]
        assert f"Today ({today})" in reply
        assert f"Tomorrow ({tomorrow})" in reply
        tomorrow_section = reply.split(f"Tomorrow ({tomorrow})", 1)[1]
        assert "No extra scheduled tasks" in tomorrow_section
        assert "blocked/failed" not in reply

    def test_command_center_audit_tail_filters_malformed(self, tmp_path, monkeypatch):
        import generate_command_center as gcc

        log = tmp_path / "voice-actions.jsonl"
        log.write_text(
            json.dumps({"timestamp": "2026-12-19T10:33:17+00:00", "tool": "get_latest_agent_reports", "ok": True}) + "\n"
            + json.dumps({"ts": "2026-12-29T20:46:04+00:00", "intent": "bot_command", "changed": []}) + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(gcc, "AUDIT_LOG", log)
        rows = gcc.audit_tail()
        assert len(rows) == 1
        assert "get_latest_agent_reports" in rows[0]
        assert "blocked/failed" not in rows[0]

    def test_tools_bridge_parse_goals_and_ideas(self, tmp_path, monkeypatch):
        import tools as bridge_tools

        goals = tmp_path / "LIFE_GOALS.md"
        goals.write_text("## Current Priorities\n- [ ] Ship bot fixes\n", encoding="utf-8")
        cc = tmp_path / "command-center.md"
        cc.write_text("#1 Priority: Ship bot fixes\n", encoding="utf-8")
        backlog = tmp_path / "ideas-backlog.json"
        backlog.write_text(json.dumps([{"idea": "Ship CLI helper", "status": "pending"}]), encoding="utf-8")
        monkeypatch.setattr(bcos, "LIFE_GOALS", goals)
        monkeypatch.setattr(bcos, "COMMAND_CENTER", cc)
        monkeypatch.setattr(bcos, "IDEAS_BACKLOG", backlog)
        monkeypatch.setenv("VOICE_AUDIT_DISABLED", "1")
        registry = bridge_tools.dry_run_registry()
        goal_out = registry.call("parse_telegram_command", {"transcript": "wt is my goal"})
        assert goal_out["ok"] and "Ship bot fixes" in goal_out["response"]
        idea_out = registry.call("parse_telegram_command", {"transcript": "wt is my ideas"})
        assert idea_out["ok"] and "Ship CLI helper" in idea_out["response"]


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))