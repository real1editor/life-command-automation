import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import content_safety as safety
import formatter as fmt
import platform_routing as routing
import prepare_content_fallback as pcf
import social_draft_studio as sds


EXPECTED_LANES = {
    "linkedin": routing.LANE_BUFFER,
    "threads": routing.LANE_BUFFER,
    "x": routing.LANE_BUFFER,
    "telegram_ai_post": routing.LANE_TELEGRAM_APPROVAL,
    "tiktok": routing.LANE_SOCIAL_HQ_MANUAL,
    "youtube_shorts": routing.LANE_SOCIAL_HQ_MANUAL,
    "youtube_long": routing.LANE_SOCIAL_HQ_MANUAL,
    "instagram": routing.LANE_SOCIAL_HQ_MANUAL,
    "facebook": routing.LANE_SOCIAL_HQ_MANUAL,
}


class PlatformRoutingContractTests(unittest.TestCase):
    def test_canonical_matrix_covers_all_nine_targets_and_lanes(self):
        self.assertEqual(set(routing.PLATFORM_ROUTING), set(EXPECTED_LANES))
        self.assertEqual(set(routing.all_platforms()), set(EXPECTED_LANES))
        for target, expected_lane in EXPECTED_LANES.items():
            with self.subTest(target=target):
                cfg = routing.get_platform_config(target)
                self.assertIsNotNone(cfg)
                self.assertEqual(cfg["lane"], expected_lane)
                self.assertEqual(routing.classify_platform(target), expected_lane)
                self.assertEqual(routing.platform_lane(target), expected_lane)
                self.assertTrue(routing.is_supported_platform(target))

    def test_lane_classification_buckets(self):
        self.assertEqual(
            set(routing.platforms_for_lane(routing.LANE_BUFFER)),
            {"linkedin", "threads", "x"},
        )
        self.assertEqual(
            set(routing.platforms_for_lane("buffer_auto")),
            {"linkedin", "threads", "x"},
        )
        self.assertEqual(
            set(routing.platforms_for_lane(routing.LANE_TELEGRAM_APPROVAL)),
            {"telegram_ai_post"},
        )
        self.assertEqual(
            set(routing.platforms_for_lane(routing.LANE_SOCIAL_HQ_MANUAL)),
            {"tiktok", "youtube_shorts", "youtube_long", "instagram", "facebook"},
        )
        for target in ("linkedin", "threads", "x"):
            self.assertTrue(routing.is_buffer_lane(target))
            self.assertFalse(routing.is_telegram_approval_lane(target))
            self.assertFalse(routing.is_social_hq_manual_lane(target))
        self.assertTrue(routing.is_telegram_approval_lane("telegram_ai_post"))
        self.assertTrue(routing.is_telegram_approval_lane("@as_hakimo"))
        for target in ("tiktok", "youtube_shorts", "youtube_long", "instagram", "facebook"):
            self.assertTrue(routing.is_social_hq_manual_lane(target))
            self.assertFalse(routing.is_buffer_lane(target))

    def test_telegram_lane_is_pinned_to_as_hakimo_with_hq_approval(self):
        cfg = routing.get_platform_config("telegram_ai_post")
        self.assertEqual(cfg["channel_handle"], "@as_hakimo")
        self.assertEqual(cfg["approval_via"], "Social HQ")
        self.assertTrue(cfg["requires_approval"])
        self.assertEqual(cfg["format_channel"], "telegram_public")
        self.assertEqual(
            set(routing.get_platform_config("telegram_ai_post")["pillars"]),
            {"AI tooling", "agentic workflows", "practical tech drops"},
        )
        # Aliases still classify into the Telegram approval lane.
        for alias in ("telegram", "tg", "@as_hakimo", "as_hakimo"):
            self.assertEqual(routing.classify_platform(alias), routing.LANE_TELEGRAM_APPROVAL)

    def test_skill_pillar_emphasis_per_lane(self):
        linkedin = routing.get_platform_config("linkedin")
        for pillar in (
            "ECE/Computer Engineering",
            "AI/ML/DL",
            "networking",
            "systems architecture",
        ):
            self.assertIn(pillar, linkedin["skill_pillars"])
        self.assertIn("Software Development & Emerging Technologies", linkedin["positioning"])
        self.assertNotIn("cybersecurity", linkedin["positioning"].lower())
        self.assertIn("not an active cybersecurity role", linkedin["notes"].lower())

        tg = routing.get_platform_config("telegram_ai_post")
        self.assertIn("AI tooling", tg["skill_emphasis"])
        self.assertIn("agentic workflows", tg["skill_emphasis"])
        self.assertIn("practical tech drops", tg["skill_emphasis"])

        for target in ("tiktok", "youtube_shorts", "youtube_long"):
            emphasis = routing.get_platform_config(target)["skill_emphasis"]
            self.assertIn("skill-journey storytelling", emphasis)
            self.assertIn("how you built your capabilities", emphasis)
            self.assertIn("explainers", emphasis)

        for target in ("instagram", "facebook"):
            emphasis = routing.get_platform_config(target)["skill_emphasis"]
            self.assertIn("visual carousels/snapshots", emphasis)
            self.assertIn("accessible community tech breakdowns", emphasis)

    def test_insa_positioning_normalization(self):
        fixed = safety.normalize_insa_positioning(
            "Worked as an INSA cybersecurity engineer before moving into AI."
        )
        self.assertIn("Software Development & Emerging Technologies", fixed)
        self.assertNotIn("cybersecurity engineer", fixed.lower())


class CopyOnlyOutputContractTests(unittest.TestCase):
    def test_strips_meta_preamble_and_framework_framing(self):
        raw = (
            "Sure, here is a guide/framework for writing posts:\n\n"
            "Testing a small eval slice first turns a vague claim into a reviewable result.\n\n"
            "I hope this helps!"
        )
        cleaned = safety.strip_meta_preamble(raw)
        self.assertNotIn("here is a guide", cleaned.lower())
        self.assertNotIn("framework", cleaned.lower())
        self.assertNotIn("i hope this helps", cleaned.lower())
        self.assertIn("Testing a small eval slice first", cleaned)

        cleaned2 = safety.sanitize_copy_only(
            "Here is a framework:\n\nStart with the engineering constraint.\n\n"
            "Rubric:\n- Hook\n- CTA\n"
        )
        self.assertIn("Start with the engineering constraint.", cleaned2)
        self.assertNotIn("rubric", cleaned2.lower())
        self.assertNotIn("Here is a framework", cleaned2)

    def test_rejects_guideline_and_meta_preamble_text(self):
        guidelines = "Guidelines: keep it under 50 words, include a hook and a CTA."
        self.assertIsNotNone(safety.meta_preamble_reason(guidelines))
        self.assertTrue(safety.contains_meta_preamble(guidelines))
        with self.assertRaises(ValueError):
            safety.validate_copy_only(guidelines)
        with self.assertRaises(ValueError):
            safety.reject_meta_preamble("Rubric:\n- Hook\n- Value\n- CTA")

        meta = "Here is a guide/framework for this post:\n\nReal copy."
        with self.assertRaises(ValueError):
            safety.validate_copy_only(meta)
        with self.assertRaises(ValueError):
            safety.sanitize_post_text("Guidelines: keep it under 50 words")

        # Plain publishable prose remains valid and unchanged.
        prose = "Adding custom CodeQL queries to Code Scanning gives a reproducible check."
        self.assertIsNone(safety.meta_preamble_reason(prose))
        self.assertEqual(safety.validate_copy_only(prose), prose)
        self.assertEqual(safety.sanitize_post_text(prose), prose)

    def test_neutral_gender_phrasing(self):
        cleaned = safety.strip_meta_preamble(
            "A builder should share what he/she tested; his/her notes help the team."
        )
        self.assertNotIn("he/she", cleaned.lower())
        self.assertNotIn("his/her", cleaned.lower())
        self.assertIn("they", cleaned.lower())
        self.assertIn("their", cleaned.lower())

    def test_format_for_channel_integration_for_all_targets(self):
        raw = "## Hook\n\n**Bold** point `code` #AIEngineering"
        for target in routing.all_platforms():
            profile = routing.platform_format_channel(target)
            out = fmt.format_for_channel(raw, profile)
            self.assertTrue(out)
            self.assertNotIn("##", out)
            self.assertNotIn("**", out)
            self.assertIn("Hook", out)
        self.assertEqual(fmt.normalize_channel("telegram_ai_post"), "telegram_public")
        self.assertEqual(fmt.normalize_channel("facebook"), "buffer_draft")
        self.assertEqual(fmt.normalize_channel("youtube_shorts"), "buffer_draft")

    def test_generated_drafts_cover_all_targets_without_meta_preamble(self):
        signal = {
            "kind": "feed",
            "text": "Python automation release improves build pipelines",
            "url": "https://example.com/release",
        }
        drafts = sds.draft_from_signal(signal, "ai-ml-data", "practical", signal["url"])
        for target in routing.all_platforms():
            for field in routing.platform_queue_fields(target):
                with self.subTest(target=target, field=field):
                    self.assertIn(field, drafts)
                    self.assertTrue(drafts[field].strip())
                    self.assertIsNone(
                        safety.meta_preamble_reason(drafts[field]),
                        f"{target}/{field} leaked meta framing: {drafts[field]}",
                    )
                    self.assertNotIn("Here is a guide", drafts[field])
                    self.assertNotIn("Here's a framework", drafts[field])
        self.assertIn("Software Development", routing.get_platform_config("linkedin")["positioning"])
        self.assertIn("ECE/Computer Engineering", drafts["LinkedIn Draft"])

    def test_fallback_strips_meta_preamble_and_fills_facebook(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            queue = root / "content-queue.csv"
            queue.write_text(
                "Date,Skill Track,Topic or Certificate,Reference URL,"
                "LinkedIn Draft,Telegram Text,Status\n"
                "2026-12-29,ai-ml-data,Grounded topic,https://example.com/ref,"
                "\"Here is a guide/framework:\n\nShip one small check.\","
                "\"Guidelines: keep it under 50 words\",Pending\n",
                encoding="utf-8",
            )
            old = pcf.QUEUE
            pcf.QUEUE = queue
            try:
                pcf.main()
            finally:
                pcf.QUEUE = old
            with queue.open("r", encoding="utf-8", newline="") as f:
                row = next(csv.DictReader(f))
            self.assertEqual(row["Status"], "Ready")
            self.assertTrue(row["Facebook Caption"].strip())
            self.assertNotIn("Here is a guide", row["LinkedIn Draft"])
            self.assertIn("Ship one small check.", row["LinkedIn Draft"])
            self.assertNotIn("Guidelines:", row["Telegram Text"])
            self.assertTrue(row["Telegram Text"].strip())
            for field in (
                "TikTok Caption", "Instagram Caption", "Facebook Caption",
                "YouTube Shorts Hook", "YouTube Shorts Outline",
                "YouTube Long-Form Hook", "YouTube Long-Form Outline",
            ):
                self.assertTrue(row[field].strip(), field)
                self.assertIsNone(safety.meta_preamble_reason(row[field]), field)


if __name__ == "__main__":
    unittest.main()
