#!/usr/bin/env python3
"""Unified Voice & Text Bot Command OS (Milestone 3 / 4).

Parse natural-language instructions from BOTH Telegram text messages and
transcribed Telegram voice notes into structured, validated actions across 5
domains:

  a) Social & Content Control       (`social`)
  b) Plans, Ideas & Memory          (`plan_idea`)
  c) Calendar & Schedule              (`calendar`)
  d) System Instructions & Rules      (`system_directive`)
  e) Workflow Dispatch                (`workflow_run`)

Privacy rule: private life/focus/calendar/schedule commands stay strictly in
AI SPACE / private state (data/, memory/, reports/) and NEVER leak into public
social queues or @as_hakimo.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# --- ROOT & DATA PATHS ---
ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
MEMORY_DIR = ROOT / "memory"
REPORTS_DIR = ROOT / "reports"
SCHEDULE_FILE = DATA_DIR / "schedule.json"
IDEAS_BACKLOG = DATA_DIR / "ideas-backlog.json"
BOT_DIRECTIVES = DATA_DIR / "bot-directives.json"
ACTIVITY_LOG = DATA_DIR / "activity-log.csv"

# -- Fixed: parse_order matters! Calendar/plan_idea must be carefully ordered.
# "add" is tried as social-first only when prefixed with /social; plain "add idea"
# should go to plan_idea. Calendar is checked before plan_idea for "add" commands
# that contain time/date patterns.

# --- 5 DOMAIN PARSERS ---

def parse_social_command(text: str) -> dict | None:
    """Parse social domain commands.

    Supported patterns (case-insensitive, flexible):
      create post <topic> [engineering|income_gigs|monetization|experience_sharing]
      rewrite draft <id>
      tone <short|medium|long|brief> for <platform>
      pause auto-publish / resume auto-publish
      trigger generation / generate now
    """
    t = text.strip().lower()

    # create post + signal detection
    # Structure: "create post <topic>" optionally followed by a signal keyword
    m = re.match(r"create\s+post\s+(.+?)(?:\s+(engineering|income_gigs|monetization|experience_sharing))?\s*$", t)
    if m:
        topic = m.group(1).strip()
        # Determine signal from topic keywords if not explicitly stated
        # Order: check more specific signals first to avoid "monetiz" matching "income_gigs"
        explicitly_stated = m.group(2)  # may be None
        if explicitly_stated:
            signal = explicitly_stated
        elif any(k in topic for k in ["monetization", "monetise", "monetize"]):
            signal = "monetization"
        elif any(k in topic for k in ["income", "gig", "freelance", "earn"]):
            signal = "income_gigs"
        elif any(k in topic for k in ["experience", "share"]):
            signal = "experience_sharing"
        else:
            signal = "engineering"
        return {
            "domain": "social",
            "action": "create_post",
            "topic": topic,
            "signal": signal,
        }

    # rewrite draft
    m = re.match(r"rewrite\s+draft\s+(?:row|id)?\s*([a-f0-9]+)?$", t)
    if m:
        return {"domain": "social", "action": "rewrite_draft", "id": m.group(1) or None}

    # tone/length/instructions
    m = re.match(r"tone\s+(short|medium|long|brief)\s+for\s+(\w+)", t)
    if m:
        length = m.group(1)
        platform = m.group(2)
        return {
            "domain": "social",
            "action": "change_tone_length",
            "length": length,
            "platform": platform,
        }

    # pause/resume auto-publish
    if t == "pause auto-publish" or t == "pause auto-publish":
        return {"domain": "social", "action": "pause_auto_publish"}
    if t == "resume auto-publish" or t == "resume auto-publish":
        return {"domain": "social", "action": "resume_auto_publish"}

    # trigger immediate generation
    if t == "trigger generation" or t == "generate now":
        return {"domain": "social", "action": "trigger_generation"}

    return None


def parse_plan_idea_command(text: str) -> dict | None:
    """Parse plans/ideas/memory domain commands.

    Supported patterns:
      add <idea>                          -> new project/business/content idea
      record lesson <text>                -> record a real lesson/milestone
      priority <track> <up|down|high|med|low> -> update track priorities
    """
    t = text.strip().lower()

    # add idea: only match when followed by a description that is NOT a time/date pattern.
    # Explicitly exclude patterns that match calendar commands (contain "at <time> on <date>")
    if re.match(r"add\s+(.+?)\s+at\s+\d{1,2}:\d{2}\s+on\s+\d{4}-\d{2}-\d{2}", t):
        # This looks like a calendar "add event" command, skip to calendar parser
        return None

    # NEW: If the text mentions calendar/schedule/reminder intent without explicit
    # HH:MM or YYYY-MM-DD, route to calendar parser instead of plan_idea,
    # so it gets a clean default/unscheduled slot rather than falling into ideas backlog.
    if re.search(r"\b(calendar|schedule|remind)\b", t) and not re.search(
        r'\d{1,2}:\d{2}\s+on\s+\d{4}-\d{2}-\d{2}', t
    ):
        return None

    m = re.match(r"add\s+(.+)$", t)
    if m:
        idea = m.group(1).strip()
        if not idea:
            return None
        # ensure ideas-backlog.json exists
        IDEAS_BACKLOG.parent.mkdir(parents=True, exist_ok=True)
        if IDEAS_BACKLOG.exists():
            ideas = json.loads(IDEAS_BACKLOG.read_text(encoding="utf-8"))
        else:
            ideas = []
        ideas.append(
            {
                "id": re.sub(r"[^a-z0-9]", "", (idea + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                "idea": idea,
                "created": datetime.now(timezone.utc).isoformat(),
                "status": "pending",
            }
        )
        IDEAS_BACKLOG.write_text(json.dumps(ideas, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"domain": "plan_idea", "action": "add_idea", "idea": idea}

    # record lesson milestone
    m = re.match(r"record\s+lesson\s+(.+)$", t)
    if m:
        lesson_text = m.group(1).strip()
        lessons_file = MEMORY_DIR / "lessons-learned.md"
        lessons_file.parent.mkdir(parents=True, exist_ok=True)
        # Append lesson with timestamp, replacing placeholder text
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        entry = f"- **{timestamp}**: {lesson_text}\n"
        if not lessons_file.exists():
            content = entry + "\n<!-- WEEKLY_RETRO:START -->\n<!-- WEEKLY_RETRO:END -->\n"
        else:
            existing_text = lessons_file.read_text(encoding="utf-8", errors="replace")
            if "<!-- WEEKLY_RETRO:START -->" not in existing_text:
                content = entry + "\n<!-- WEEKLY_RETRO:START -->\n<!-- WEEKLY_RETRO:END -->\n"
            else:
                lines = existing_text.split("\n")
                insert_idx = 0
                for i, line in enumerate(lines):
                    if "<!-- WEEKLY_RETRO:START -->" in line:
                        insert_idx = i
                        break
                lines.insert(insert_idx, entry.rstrip("\n"))
                content = "\n".join(lines)
        lessons_file.write_text(content, encoding="utf-8")
        return {
            "domain": "plan_idea",
            "action": "record_lesson",
            "lesson": lesson_text,
        }

    # update priorities
    m = re.match(r"priority\s+([\w-]+)\s+(up|down|high|medium|low)$", t)
    if m:
        track = m.group(1)
        level_word = m.group(2)
        # Determine level from the matched word
        level_map = {"up": "up", "down": "down", "high": "high", "medium": "medium", "low": "low"}
        level = level_map.get(level_word, "medium")

        # Update bot-directives.json
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives.setdefault("track_priorities", {})[track] = level
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "plan_idea",
            "action": "update_priorities",
            "track": track,
            "level": level,
        }

    return None


def parse_calendar_command(text: str) -> dict | None:
    """Parse calendar/schedule domain commands.

    Stay in private state - data/schedule.json. Never leak into public social queues.
    """
    t = text.strip().lower()

    # add event: "add <task> at <HH:MM> on <YYYY-MM-DD>"
    m = re.match(r"add\s+(.+?)\s+at\s+(\d{1,2}:\d{2})\s+on\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        time_val = m.group(2)
        date_val = m.group(3)
        # Load/update schedule.json (private state)
        SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
        else:
            schedule = []
        schedule.append(
            {
                "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                "task": task,
                "time": time_val,
                "date": date_val,
                "created": datetime.now(timezone.utc).isoformat(),
            }
        )
        SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "calendar",
            "action": "add_event",
            "task": task,
            "time": time_val,
            "date": date_val,
        }

    # NEW: add event without explicit time/date.
    # Covers "add task on my calendar", "schedule review COA notes tomorrow",
    # "remind me to check inbox", and any calendar/schedule/reminder intent
    # without explicit HH:MM or YYYY-MM-DD. Route to calendar with a clean
    # default/unscheduled slot instead of plan_idea.
    if re.search(r"\b(calendar|schedule|remind)\b", t):
        # Try "add <task>" patterns
        m_add = re.match(r"add\s+(.+?)\s*$", t)
        if m_add:
            task = m_add.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }
        # Try "schedule <task>" patterns
        m_sched = re.match(r"schedule\s+(.+?)\s+(?:tomorrow|next [a-z]+)?\s*$", t)
        if m_sched:
            task = m_sched.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }
        # Try "remind me <task>" patterns
        m_remind = re.match(r"remind\s+me\s+(.+?)\s*$", t)
        if m_remind:
            task = m_remind.group(1).strip()
            SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
            if SCHEDULE_FILE.exists():
                schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            else:
                schedule = []
            schedule.append(
                {
                    "id": re.sub(r"[^a-z0-9]", "", (task + str(datetime.now(timezone.utc).timestamp()))[-16:]),
                    "task": task,
                    "time": "",
                    "date": "",
                    "created": datetime.now(timezone.utc).isoformat(),
                }
            )
            SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {
                "domain": "calendar",
                "action": "add_event",
                "task": task,
                "time": "",
                "date": "",
            }

    # reschedule event: "reschedule <task> to <HH:MM> on <YYYY-MM-DD>"
    m = re.match(r"reschedule\s+(.+?)\s+to\s+(\d{1,2}:\d{2})\s+on\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        new_time = m.group(2)
        new_date = m.group(3)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            for entry in schedule:
                if entry.get("task", "").lower() == task.lower():
                    entry["time"] = new_time
                    entry["date"] = new_date
                    SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    return {
                        "domain": "calendar",
                        "action": "reschedule",
                        "task": task,
                        "new_time": new_time,
                        "new_date": new_date,
                    }
        return None

    # cancel event: "cancel <task>"
    m = re.match(r"cancel\s+(.+)$", t)
    if m:
        task = m.group(1).strip()
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            original_len = len(schedule)
            schedule = [e for e in schedule if e.get("task", "").lower() != task.lower()]
            if len(schedule) < original_len:
                SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                return {
                    "domain": "calendar",
                    "action": "cancel_event",
                    "task": task,
                }
        return None

    # update deadline: "update <task> deadline <YYYY-MM-DD>"
    m = re.match(r"update\s+(.+?)\s+deadline\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        task = m.group(1).strip()
        new_deadline = m.group(2)
        if SCHEDULE_FILE.exists():
            schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
            for entry in schedule:
                if entry.get("task", "").lower() == task.lower():
                    entry["date"] = new_deadline
                    SCHEDULE_FILE.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    return {
                        "domain": "calendar",
                        "action": "update_deadline",
                        "task": task,
                        "new_deadline": new_deadline,
                    }
        return None

    return None


def parse_system_directive_command(text: str) -> dict | None:
    """Parse system instructions/rules domain commands.

    Store persistent user directives in data/bot-directives.json:
      - style adjustments
      - platform focus shifts
      - weekly cap changes
      - workflow triggers
    """
    t = text.strip().lower()

    # style adjustment
    m = re.match(r"set\s+style\s+(.+)$", t)
    if m:
        style = m.group(1).strip()
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["style"] = style
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"domain": "system_directive", "action": "set_style", "style": style}

    # platform focus shift
    m = re.match(r"set\s+platform\.focus\s+(\w+)$", t)
    if m:
        platform = m.group(1).strip()
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["platform_focus"] = platform
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "system_directive",
            "action": "set_platform_focus",
            "platform": platform,
        }

    # weekly cap change
    m = re.match(r"set\s+weekly\s+cap\s+(\d+)$", t)
    if m:
        cap = int(m.group(1).strip())
        if BOT_DIRECTIVES.exists():
            directives = json.loads(BOT_DIRECTIVES.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["weekly_cap"] = cap
        BOT_DIRECTIVES.parent.mkdir(parents=True, exist_ok=True)
        BOT_DIRECTIVES.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {
            "domain": "system_directive",
            "action": "set_weekly_cap",
            "cap": cap,
        }

    # workflow trigger: "trigger workflow <name>"
    m = re.match(r"trigger\s+workflow\s+(\w+(?:-\w+)*)$", t)
    if m:
        workflow_name = m.group(1).strip()
        try:
            from live_bridge.github_client import GitHubClient, validate_workflow_file

            client = GitHubClient(dry_run=True)
            wf_file = validate_workflow_file(workflow_name)
            result = client.trigger_github_workflow(wf_file, inputs={"trigger": "telegram_command"})
            return {
                "domain": "workflow_run",
                "action": "trigger_workflow",
                "workflow": workflow_name,
                "result": result,
            }
        except Exception as e:
            return {
                "domain": "workflow_run",
                "action": "trigger_workflow",
                "workflow": workflow_name,
                "error": str(e),
            }

    return None


def parse_command(text: str) -> dict | None:
    """Parse a natural-language command into a structured action across 5 domains.

    Order matters: social -> plan_idea (with calendar exclusion) -> calendar -> 
    system_directive -> workflow_run.
    """
    if not text or not text.strip():
        return None

    # Try each domain parser in order.
    # Note: plan_idea's "add" has a calendar-exclusion guard above; plain "add idea"
    # goes here, calendar "add event" goes to parse_calendar_command.

    result = parse_social_command(text)
    if result:
        return result

    result = parse_plan_idea_command(text)
    if result:
        return result

    result = parse_calendar_command(text)
    if result:
        return result

    result = parse_system_directive_command(text)
    if result:
        return result

    # workflow_run is handled within parse_system_directive_command via "trigger workflow"

    return None


# --- DISPATCHERS (write-side) ---

def dispatch_social(action: dict) -> dict:
    """Execute a social domain action. Returns {ok, result, error}."""
    act = action.get("action")
    if act == "create_post":
        topic = action.get("topic", "")
        signal = action.get("signal", "engineering")
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives.setdefault("pending_social", {})[topic] = {
            "signal": signal,
            "generated": False,
            "created": datetime.now(timezone.utc).isoformat(),
        }
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": f"Social create_post queued for topic: {topic} (signal: {signal})"}

    if act == "rewrite_draft":
        draft_id = action.get("id")
        return {
            "ok": True,
            "result": f"Social rewrite_draft queued for draft ID: {draft_id}" if draft_id else {"ok": False, "error": "Missing draft ID"},
        }

    if act == "change_tone_length":
        length = action.get("length", "")
        platform = action.get("platform", "")
        return {
            "ok": True,
            "result": f"Social tone/length change: {length} for {platform}",
        }

    if act == "pause_auto_publish":
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["auto_publish"] = "paused"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": "Auto-pause enabled"}

    if act == "resume_auto_publish":
        directives_path = DATA_DIR / "bot-directives.json"
        if directives_path.exists():
            directives = json.loads(directives_path.read_text(encoding="utf-8"))
        else:
            directives = {}
        directives["auto_publish"] = "resumed"
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        directives_path.write_text(json.dumps(directives, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "result": "Auto-publish resumed"}

    if act == "trigger_generation":
        return {"ok": True, "result": "Immediate generation triggered"}

    return {"ok": False, "error": f"Unknown social action: {act}"}


def dispatch_plan_idea(action: dict) -> dict:
    """Execute a plan_idea domain action."""
    act = action.get("action")
    if act == "add_idea":
        return {"ok": True, "result": f"Idea added: {action.get('idea', '')[:80]}..."}

    if act == "record_lesson":
        return {"ok": True, "result": f"Lesson recorded: {action.get('lesson', '')[:80]}..."}

    if act == "update_priorities":
        track = action.get("track", "")
        level = action.get("level", "")
        return {
            "ok": True,
            "result": f"Track priority updated: {track} -> {level}",
        }

    return {"ok": False, "error": f"Unknown plan_idea action: {act}"}


def dispatch_calendar(action: dict) -> dict:
    """Execute a calendar domain action. Private state only."""
    act = action.get("action")
    if act == "add_event":
        return {"ok": True, "result": f"Calendar event added: {action.get('task', '')} at {action.get('time', '')} on {action.get('date', '')}"}

    if act == "reschedule":
        return {
            "ok": True,
            "result": f"Calendar event rescheduled: {action.get('task', '')} to {action.get('new_time', '')} on {action.get('new_date', '')}",
        }

    if act == "cancel_event":
        return {
            "ok": True,
            "result": f"Calendar event cancelled: {action.get('task', '')}",
        }

    if act == "update_deadline":
        return {
            "ok": True,
            "result": f"Calendar deadline updated: {action.get('task', '')} -> {action.get('new_deadline', '')}",
        }

    return {"ok": False, "error": f"Unknown calendar action: {act}"}


def dispatch_system_directive(action: dict) -> dict:
    """Execute a system_directive domain action. Already handles storage in parse."""
    act = action.get("action")
    return {
        "ok": True,
        "result": f"System directive: {action.get('action', '')}",
    }


def dispatch_workflow_run(action: dict) -> dict:
    """Execute a workflow_run domain action. Trigger GitHub workflow dispatch."""
    act = action.get("action")
    workflow = action.get("workflow")
    result = action.get("result", {})

    if act == "trigger_workflow":
        if "error" in result:
            return {"ok": False, "error": result["error"]}
        return {
            "ok": result.get("ok", False),
            "result": f"Workflow dispatch: {workflow}" if result.get("ok") else f"Workflow dispatch failed: {workflow}",
            "dispatch_result": result,
        }

    return {"ok": False, "error": f"Unknown workflow action: {act}"}


# --- MAIN ENTRY POINT ---

def _process_command_impl(text: str, target_chat: str = "AI_SPACE") -> dict:
    """Process a text/voice transcript command and return a structured response.

    Args:
        text: The command text or voice transcript.
        target_chat: Chat context - "AI_SPACE" (private) or "SocialHQ" (public).

    Returns:
        dict with keys: ok, response, domain, action, affected_private, affected_public
    """
    parsed = parse_command(text)
    if not parsed:
        return {
            "ok": False,
            "response": "I didn't understand that command. Try: /status, /calendar, help with social ideas, or a voice note.",
            "domain": None,
            "action": None,
            "affected_private": False,
            "affected_public": False,
        }

    domain = parsed["domain"]
    action = parsed["action"]

    # Privacy: calendar and system_directive are private-only;
    # social and workflow_run may affect public state depending on context
    affected_private = domain in {"calendar", "system_directive"}
    affected_public = domain in {"social", "workflow_run"}

    # For AI SPACE private chat, restrict public-affecting actions
    # But still include emoji-formatted confirmation with private note
    if target_chat == "AI_SPACE" and affected_public and domain != "system_directive":
        # In AI_SPACE, social/workflow commands are confirmed as private-only
        # but we still show the emoji confirmation with private state note
        emoji = "🛠️" if domain == "social" else "⚙️"
        private_note = " (updates private state only)"
        response_text = f"{emoji} **{domain.title()}** `{action}`{private_note}\n✅ Queued for AI SPACE private state only. No public content affected."
        return {
            "ok": True,
            "response": response_text,
            "domain": domain,
            "action": action,
            "affected_private": True,
            "affected_public": False,
        }

    # Dispatch based on domain
    dispatch_fn = {
        "social": dispatch_social,
        "plan_idea": dispatch_plan_idea,
        "calendar": dispatch_calendar,
        "system_directive": dispatch_system_directive,
        "workflow_run": dispatch_workflow_run,
    }.get(domain)

    if not dispatch_fn:
        return {
            "ok": False,
            "response": f"Unknown domain: {domain}",
            "domain": domain,
            "action": action,
            "affected_private": False,
            "affected_public": False,
        }

    dispatch_result = dispatch_fn(parsed)

    # Build emoji-formatted confirmation
    emoji = "🛠️" if domain == "social" else "💡" if domain == "plan_idea" else "📅" if domain == "calendar" else "🔧" if domain == "system_directive" else "⚙️"

    private_note = ""
    if affected_private:
        private_note = " (updates private state only)"
    if affected_public and not private_note:
        private_note = " (updates may propagate to public queues)"

    response_text = f"{emoji} **{domain.title()}** `{action}`{private_note}\n✅ Updated: {dispatch_result.get('result', 'ok')}"

    return {
        "ok": True,
        "response": response_text,
        "domain": domain,
        "action": action,
        "affected_private": affected_private,
        "affected_public": affected_public,
        "dispatch_meta": dispatch_result,
    }


def process_command(text: str, target_chat: str = "AI_SPACE") -> dict:
    """Process a text/voice transcript command and record the ledger outcome.

    This is the public entry point used by the Telegram text/voice handler
    pipelines. The internal implementation is ``_process_command_impl``.
    """
    response = _process_command_impl(text, target_chat)
    try:
        try:
            import publish_ledger as pl
        except ImportError:
            from scripts import publish_ledger as pl
        status = pl.STATUS_OK if response.get("ok") else pl.STATUS_ERROR
        pl.record_command(
            subject=str(text or "")[:200],
            status=status,
            detail=str(response.get("response", ""))[:300],
        )
    except Exception:
        # The ledger must never break command processing.
        pass
    return response


def generate_confirmation(response: dict) -> str:
    """Generate the emoji-formatted confirmation message to send back to user.

    This is what gets sent to the user's private Telegram chat (AI SPACE / DM).
    """
    if not response.get("ok"):
        return f"❌ Could not parse command: {response.get('response', 'unknown error')}"

    return response.get("response", "Command processed.")


def ideas_backlog(a: dict[str, Any]) -> dict[str, Any]:
    """Read or append to ideas-backlog.json.

    Action 'read' returns the current ideas list.
    Action 'append' adds a new idea entry.
    """
    import json as _json
    import re
    from datetime import datetime
    from pathlib import Path

    ROOT = Path(__file__).resolve().parents[1]
    ideas_path = ROOT / "data" / "ideas-backlog.json"
    action = a.get("action", "read")
    idea = a.get("idea", "")

    try:
        if action == "read":
            if ideas_path.exists():
                content = ideas_path.read_text(encoding="utf-8")
                return {"ok": True, "result": _json.loads(content)}
            else:
                return {"ok": True, "result": []}
        elif action == "append":
            existing = []
            if ideas_path.exists():
                existing = _json.loads(ideas_path.read_text(encoding="utf-8"))
            new_id = re.sub(r"[^a-z0-9]", "", (idea + str(datetime.now(timezone.utc).timestamp()))[-16:])
            entry = {"id": new_id, "idea": idea, "created": datetime.now(timezone.utc).isoformat(), "status": "pending"}
            existing.append(entry)
            # Write back
            ideas_path.parent.mkdir(parents=True, exist_ok=True)
            ideas_path.write_text(_json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return {"ok": True, "result": f"Idea appended: {idea[:60]}..."}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# --- VOICE TRANSCRIPT PROCESSING ---

def process_voice_transcript(transcript: str, chat_context: str = "AI_SPACE") -> dict:
    """Process a voice note transcript through the command OS.

    This is the integration point for handle_telegram_voice.py and the
    telegram-voice-handler.yml workflow.
    """
    return process_command(transcript, chat_context=chat_context)


def process_text_command(text: str, chat_context: str = "AI_SPACE") -> dict:
    """Process a Telegram text message through the command OS.

    This is the integration point for the webhook worker and
    telegram-text-handler.yml workflow.
    """
    return process_command(text, chat_context=chat_context)