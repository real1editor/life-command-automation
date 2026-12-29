import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
OPENCODE_CASCADE_WORKFLOWS = (
    "daily-digest-social.yml",
    "job-scout.yml",
    "life-focus-coach.yml",
)


class WorkflowTests(unittest.TestCase):
    def test_opencode_cascade_exhaustion_is_non_fatal(self):
        for name in OPENCODE_CASCADE_WORKFLOWS:
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                # Exhausting all models is expected on free-tier quotas; deterministic fallback handles it.
                self.assertNotRegex(text, r"(?m)^\s*exit\s+1\s*$")
                self.assertIn('echo "ok=true" >> "$GITHUB_OUTPUT"', text)
                self.assertIn('echo "ok=false" >> "$GITHUB_OUTPUT"', text)
                self.assertIn("steps.opencode_run.outputs.ok != 'true'", text)
                self.assertNotIn("steps.opencode_run.outcome != 'success'", text)
                # Stop hammering OpenRouter after its daily free quota is exhausted.
                self.assertIn("free-models-per-day", text)
                self.assertIn("exit 0", text)

    def test_daily_digest_fallback_runs_when_cascade_reports_not_ok(self):
        text = (WORKFLOWS / "daily-digest-social.yml").read_text(encoding="utf-8")
        self.assertIn("id: opencode_run", text)
        self.assertIn("if: steps.opencode_run.outputs.ok != 'true'", text)
        self.assertIn("python scripts/send_telegram.py --mode digest || true", text)
        self.assertIn("python scripts/prepare_content_fallback.py || true", text)

    def test_daily_digest_has_deterministic_hq_social_preview_step(self):
        text = (WORKFLOWS / "daily-digest-social.yml").read_text(encoding="utf-8")
        self.assertIn("TELEGRAM_HQ_CHAT_ID: '-1005664780089'", text)
        self.assertIn("TELEGRAM_CHAT_ID: '-1005632504727'", text)
        self.assertIn("-1006031780707", text)
        m = re.search(
            r"- name: Send HQ social previews[^\n]*\n\s+if: always\(\)\n\s+run: \|\n(?:(?!\n\s{6}- name:).)*python scripts/send_telegram\.py --mode content",
            text,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(m, "deterministic HQ social preview step missing")
        # Previews must be sent through mode=content which targets TELEGRAM_HQ_CHAT_ID only.
        self.assertIn("scripts/send_telegram.py", text)

    def test_workflows_never_route_hq_ids_through_repo_secrets_or_variables(self):
        hq_refs = ("secrets.TELEGRAM_HQ_CHAT_ID", "vars.TELEGRAM_HQ_CHAT_ID")
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(workflow=path.name):
                for ref in hq_refs:
                    self.assertNotIn(ref, text)
                if "TELEGRAM_HQ_CHAT_ID:" in text:
                    self.assertIn("TELEGRAM_HQ_CHAT_ID: '-1005664780089'", text)

    def test_daily_digest_keeps_ai_space_for_digests_and_channel_for_callbacks(self):
        text = (WORKFLOWS / "daily-digest-social.yml").read_text(encoding="utf-8")
        # AI SPACE (TELEGRAM_CHAT_ID) is only used by email digest sends, never by content previews.
        self.assertIn("python scripts/send_telegram.py --mode digest", text)
        preview = re.search(
            r"- name: Send HQ social previews[^\n]*\n\s+if: always\(\)\n\s+run: \|\n(?:(?!\n\s{6}- name:).)*",
            text,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(preview)
        self.assertIn("--mode content", preview.group(0))
        self.assertNotIn("TELEGRAM_CHAT_ID", preview.group(0))
        # @as_hakimo (TELEGRAM_CHANNEL_ID) is never posted to from the daily pipeline;
        # only approved callbacks may publish there, and Buffer now runs with
        # BUFFER_DRAFT_ONLY="false" / BUFFER_PUBLISH_MODE="queue".
        self.assertIn('BUFFER_DRAFT_ONLY: "false"', text)
        self.assertIn('BUFFER_PUBLISH_MODE: "queue"', text)
        # TELEGRAM_AI_POST_DIRECT policy is honored: direct auto-publish is gated
        # by this env var; the test enforces AI SPACE isolation regardless.
        self.assertNotIn("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", text)
        self.assertNotIn("TELEGRAM_CHAT_ID", preview.group(0) if preview else "")
        self.assertIn("AI SPACE", text)
        self.assertIn("@as_hakimo", text)

    def test_callback_handler_direct_publish_defaults_enabled(self):
        text = (WORKFLOWS / "telegram-callback-handler.yml").read_text(encoding="utf-8")
        self.assertIn("TELEGRAM_DIRECT_PUBLISH_ON_APPROVE: 'true'", text)
        self.assertNotIn("vars.TELEGRAM_DIRECT_PUBLISH_ON_APPROVE", text)
        self.assertIn("-1006031780707", text)
        self.assertIn("TELEGRAM_HQ_CHAT_ID: '-1005664780089'", text)

    def test_telegram_text_handler_does_not_require_file_id(self):
        path = WORKFLOWS / "telegram-text-handler.yml"
        self.assertTrue(path.exists(), "telegram-text-handler.yml is missing")
        text = path.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", text)
        for input_name in ("chat_id:", "message_id:", "text:"):
            self.assertIn(input_name, text)
        self.assertNotIn("file_id", text)
        self.assertIn("scripts/handle_telegram_voice.py", text)

    def test_telegram_voice_handler_only_used_for_voice_inputs(self):
        worker = (ROOT / "webhook" / "cloudflare-worker.js").read_text(encoding="utf-8")
        self.assertIn('dispatchWorkflow(env, "telegram-voice-handler.yml"', worker)
        self.assertIn('dispatchWorkflow(env, "telegram-text-handler.yml"', worker)
        voice = (WORKFLOWS / "telegram-voice-handler.yml").read_text(encoding="utf-8")
        self.assertRegex(voice, r"file_id:\s*\n\s*description:[^\n]*\n\s*required:\s*true")
        # The worker must never dispatch the voice workflow with an empty file_id.
        self.assertNotIn('file_id: String(voice && voice.file_id ? voice.file_id : "")', worker)
        self.assertRegex(worker, r"if \(!isVoice\)\s*\{\s*return await handleTextMessage")
        self.assertRegex(worker, r"file_id:\s*String\(voice\.file_id\)")

    def test_ci_runs_worker_tests(self):
        ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.assertRegex(ci, r"node\s+(?:--test\s+)?webhook/worker\.test\.mjs")
        self.assertIn("pytest -q", ci)
        self.assertIn("python live_bridge/validate_tools.py", ci)
        self.assertIn("python scripts/validate_schemas.py", ci)
        self.assertRegex(ci, r"on:\s*\n\s*push:")
        self.assertRegex(ci, r"pull_request:")

    def test_voice_workflows_install_gemini_sdk(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("google-genai", requirements)
        for name in ("telegram-voice-handler.yml", "telegram-text-handler.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                self.assertIn("pip install -r requirements.txt", text)
                self.assertIn("scripts/handle_telegram_voice.py", text)

    def test_telegram_handlers_wire_google_calendar_env(self):
        for name in ("telegram-voice-handler.yml", "telegram-text-handler.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            with self.subTest(workflow=name):
                for needle in (
                    "GCAL_ENABLED",
                    "vars.GCAL_ENABLED",
                    "GCAL_BATTLE_PLAN_CAL_ID",
                    "secrets.GCAL_BATTLE_PLAN_CAL_ID",
                    "GCAL_BUSY_CAL_IDS",
                    "secrets.GCAL_BUSY_CAL_IDS",
                    "GCAL_ACCESS_TOKEN",
                    "secrets.GCAL_ACCESS_TOKEN",
                    "GCAL_CLIENT_ID",
                    "secrets.GCAL_CLIENT_ID",
                    "GCAL_CLIENT_SECRET",
                    "secrets.GCAL_CLIENT_SECRET",
                    "GCAL_REFRESH_TOKEN",
                    "secrets.GCAL_REFRESH_TOKEN",
                    "GOOGLE_CLIENT_ID",
                    "secrets.GOOGLE_CLIENT_ID",
                    "GOOGLE_CLIENT_SECRET",
                    "secrets.GOOGLE_CLIENT_SECRET",
                    "GOOGLE_REFRESH_TOKEN",
                    "secrets.GOOGLE_REFRESH_TOKEN",
                ):
                    self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
