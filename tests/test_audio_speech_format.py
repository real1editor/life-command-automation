import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from generate_audio_briefing import format_for_speech


class SpeechSanitizerTests(unittest.TestCase):
    def test_paths_slashes_and_extensions_removed(self):
        raw = (
            "Review AI-ML-data notes in reports/focus-2026-12-29.md, "
            "run QA, then queue/post using data/activity-log.csv."
        )
        out = format_for_speech(raw)
        self.assertNotIn("/", out)
        self.assertNotIn("slash", out.lower())
        self.assertNotIn(".csv", out)
        self.assertNotIn(".md", out)
        self.assertIn("the activity log", out)
        self.assertIn("queue and post", out)
        self.assertIn("AI and ML data", out)
        self.assertIn("Q A", out)

    def test_if_blocked_duplicate_replaced_with_canonical_fallback(self):
        action = (
            "Process 4 pending content item(s): generate drafts, QA, "
            "then queue/post"
        )
        raw = (
            f"Priority 1: {action}. "
            f"If blocked: {action}. "
            "Also, If blocked: update data/activity-log.csv with what happened (2 minutes). "
            "Next five minute step: Set a timer."
        )
        out = format_for_speech(raw)
        self.assertIn(
            "If blocked, log the blocker in the activity log within two minutes.",
            out,
        )
        self.assertEqual(out.count("Process 4 pending content"), 1)
        self.assertEqual(out.lower().count("if blocked"), 1)
        self.assertNotIn("data/activity-log.csv", out)
        self.assertNotIn("queue/post", out)

    def test_inbox_highlights_strips_tags_slugs_emojis_and_promos(self):
        raw = (
            "Inbox highlights: [GitHub] newsletter-2026: Your interview invite "
            "is ready 🚀. 40% off MAX for your first 6 months! "
            "Abdrezak, got a little free time? Pick up a new hobby 👀. "
            "Keep the scope small. Start one timer."
        )
        out = format_for_speech(raw)
        low = out.lower()
        self.assertNotIn("[github]", low)
        self.assertNotIn("newsletter-2026", low)
        self.assertNotIn("🚀", out)
        self.assertNotIn("👀", out)
        self.assertNotIn("40%", out)
        self.assertNotIn("new hobby", low)
        self.assertNotIn("free time", low)
        self.assertIn("Your interview invite is ready", out)
        self.assertIn("Keep the scope small", out)

    def test_phonetic_name_and_clean_section_pauses(self):
        raw = (
            "Good morning. Priority one: Review Abdrezak proposal. "
            "Next five minute step: Start one timer."
        )
        out = format_for_speech(raw)
        self.assertNotIn("Abdrezak", out)
        self.assertIn("Ab-dre-zak", out)
        self.assertIn("\n\n", out)
        self.assertNotIn("..", out)

    def test_sanitizer_is_idempotent(self):
        raw = (
            "Priority one: Do QA then queue/post in data/activity-log.csv. "
            "If blocked: Do QA then queue and post in the activity log. "
            "Inbox highlights: 40% off promo! Abdrezak, got a little free time?"
        )
        once = format_for_speech(raw)
        twice = format_for_speech(once)
        self.assertEqual(once, twice)
        self.assertTrue(once.endswith("."))


if __name__ == "__main__":
    unittest.main()
