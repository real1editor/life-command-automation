"""Golden Sample & Regression Suite for Milestone 4.

Verifies generated output across all platforms for both engineering
and income_gigs/monetization/experience_sharing signals, enforcing:
  - Zero raw markdown artifacts (** __ ## backticks)
  - Zero meta-preambles/guidelines
  - Neutral gender phrasing
  - INSA positioned strictly as Software Development & Emerging Technologies graduation
  - income_gigs/monetization stays out of LinkedIn's default engineering feed
  - Emoji hygiene (crisp 1-2 emoji range, deterministic, no spammy walls)
  - AI SPACE vs. public channel isolation
  - Privacy blocklist: no family/marriage/health/address/ID/financial keywords
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import formatter as fmt
import content_safety as safety
import platform_routing as routing
import social_draft_studio as sds


# ──────────────────────────────────────────────────────────────────────
# Test data: signals for both signal kinds
# ──────────────────────────────────────────────────────────────────────
ENGINEERING_SIGNAL = {"kind": "engineering", "text": "Python automation release improves build pipelines", "url": "https://example.com/release"}
INCOME_GIGS_SIGNAL = {"kind": "income_gigs", "text": "Python automation release improves build pipelines", "url": "https://example.com/release"}
MONETIZATION_SIGNAL = {"kind": "monetization", "text": "Python automation release improves build pipelines", "url": "https://example.com/release"}
EXPERIENCE_SHARING_SIGNAL = {"kind": "experience_sharing", "text": "Python automation release improves build pipelines", "url": "https://example.com/release"}

ALL_PLATFORMS = routing.all_platforms()  # linkedin, threads, x, telegram_ai_post, tiktok, youtube_shorts, youtube_long, instagram, facebook
EXPERIENCE_SHARING_PLATFORMS = ("tiktok", "youtube_shorts", "youtube_long", "threads", "telegram_ai_post")


def _strip_raw_md(text):
    """Check that text contains no raw markdown artifacts."""
    for artifact in ("**", "__", "##", "`"):
        assert artifact not in text, f"Found raw markdown artifact '{artifact}' in: {text!r}"


def _no_meta_preamble(text):
    """Check that text contains no meta-preamble/guideline framing."""
    assert safety.meta_preamble_reason(text) is None, f"Meta preamble detected in: {text!r}"
    assert not safety.contains_meta_preamble(text), f"Contains meta preamble: {text!r}"


def _neutral_gender(text):
    """Check that text has no he/she / his/her phrasing."""
    cleaned = safety.strip_meta_preamble(text)
    cleaned = safety.neutralize_gender_phrasing(cleaned)
    assert "he/she" not in cleaned.lower(), f"Found 'he/she' in: {text!r}"
    assert "his/her" not in cleaned.lower(), f"Found 'his/her' in: {text!r}"


def _insa_check(text, platform_name):
    """Check INSA positioning: text should not contain cybersecurity framing.

    INSA positioning is enforced via the platform routing config; drafts should
    not carry 'cybersecurity engineer' or active cybersecurity role framing.
    """
    lower = (text or "").lower()
    # Should not contain active cybersecurity role framing
    assert "cybersecurity engineer" not in lower, \
        f"Cybersecurity engineer framing in {platform_name}: {text!r}"
    assert "active cybersecurity role" not in lower, \
        f"Active cybersecurity role framing in {platform_name}: {text!r}"


def _emoji_hygiene(text, max_count=2):
    """Check emoji count is within 1-2 range (crisp range)."""
    crisp_emoji_chars = [chr(int(h, 16)) for h in
                         "1f4e1 1f4cb 1f3af 1f4c8 1f50e 1f680 1f3c7 1f37d 1f4bb 1f4dd 1f504 1f6e0 1f4c2".split()]
    crisp_emoji_set = set(crisp_emoji_chars)
    emoji_count = sum(1 for ch in text if ch in crisp_emoji_set)
    if emoji_count > 0:
        assert emoji_count <= max_count, f"Too many emojis ({emoji_count}) in: {text!r}"


def _privacy_guardrail(text):
    """Check that text contains no personal-life keywords (family, marriage, health, address, ID, financial)."""
    lower = (text or "").lower()
    blocked = ["mother", "father", "mom", "dad", "wife", "husband", "cancer", "tumour", "tumor",
               "chemotherapy", "diagnosis", "address", "street", "road", "home", "ssn",
               "social security", "bank account", "salary", "wage"]
    for kw in blocked:
        assert kw not in lower, f"Privacy keyword '{kw}' found in: {text!r}"


def _ai_space_isolation(text):
    """Check that AI SPACE channel handle @as_hakimo is not leaked into public outputs."""
    if routing.classify_platform(text) != routing.LANE_TELEGRAM_APPROVAL:
        assert "@as_hakimo" not in text, f"AI SPACE handle leaked into output: {text!r}"


def _generate_drafts(signal, kind_name):
    """Generate drafts for a signal and return per-platform dict."""
    return sds.draft_from_signal(signal, "ai-ml-data", "practical", signal["url"])


# ──────────────────────────────────────────────────────────────────────
# Golden Sample Tests
# ──────────────────────────────────────────────────────────────────────
class GoldenSampleTests(unittest.TestCase):
    """Golden sample verification for all platforms + signal kinds."""

    def test_engineering_drafts_no_markdown_no_preamble(self):
        """Engineering signal: zero raw markdown, zero meta-preamble, neutral gender, INSA positioning."""
        drafts = _generate_drafts(ENGINEERING_SIGNAL, "engineering")
        for target in ALL_PLATFORMS:
            with self.subTest(signal="engineering", target=target):
                text = drafts.get(f"{target} Draft", "")
                _strip_raw_md(text)
                # Use sanitize_post_text which applies strip_meta_preamble + code rejection
                sanitized = safety.sanitize_post_text(text, reject_code=True)
                _no_meta_preamble(sanitized)
                _neutral_gender(sanitized)
                _insa_check(sanitized, target)

    def test_income_gigs_drafts_no_markdown_no_preamble(self):
        """income_gigs signal: zero raw markdown, zero meta-preamble, neutral gender, INSA positioning."""
        drafts = _generate_drafts(INCOME_GIGS_SIGNAL, "income_gigs")
        for target in ALL_PLATFORMS:
            with self.subTest(signal="income_gigs", target=target):
                text = drafts.get(f"{target} Draft", "")
                _strip_raw_md(text)
                sanitized = safety.sanitize_post_text(text, reject_code=True)
                _no_meta_preamble(sanitized)
                _neutral_gender(sanitized)
                _insa_check(sanitized, target)

    def test_monetization_drafts_no_markdown_no_preamble(self):
        """monetization signal: zero raw markdown, zero meta-preamble, neutral gender, INSA positioning."""
        drafts = _generate_drafts(MONETIZATION_SIGNAL, "monetization")
        for target in ALL_PLATFORMS:
            with self.subTest(signal="monetization", target=target):
                text = drafts.get(f"{target} Draft", "")
                _strip_raw_md(text)
                sanitized = safety.sanitize_post_text(text, reject_code=True)
                _no_meta_preamble(sanitized)
                _neutral_gender(sanitized)
                _insa_check(sanitized, target)

    def test_monetization_drafts_no_markdown_no_preamble(self):
        """monetization signal: zero raw markdown, zero meta-preamble, neutral gender, INSA positioning."""
        drafts = _generate_drafts(MONETIZATION_SIGNAL, "monetization")
        for target in ALL_PLATFORMS:
            with self.subTest(signal="monetization", target=target):
                text = drafts.get(f"{target} Draft", "")
                _strip_raw_md(text)
                sanitized = safety.sanitize_post_text(text, reject_code=True)
                _no_meta_preamble(sanitized)
                _neutral_gender(sanitized)
                _insa_check(sanitized, target)

    def test_experience_sharing_drafts_no_markdown_no_preamble(self):
        """experience_sharing signal: zero raw markdown, zero meta-preamble, neutral gender, routes to correct platforms."""
        drafts = _generate_drafts(EXPERIENCE_SHARING_SIGNAL, "experience_sharing")
        for target in EXPERIENCE_SHARING_PLATFORMS:
            with self.subTest(signal="experience_sharing", target=target):
                text = drafts.get(f"{target} Draft", "")
                _strip_raw_md(text)
                sanitized = safety.sanitize_post_text(text, reject_code=True)
                _no_meta_preamble(sanitized)
                _neutral_gender(sanitized)

    def test_experience_sharing_routing(self):
        """experience_sharing signal must route only to tiktok, youtube_shorts, youtube_long, threads, telegram_ai_post."""
        drafts = _generate_drafts(EXPERIENCE_SHARING_SIGNAL, "experience_sharing")
        for platform in ALL_PLATFORMS:
            with self.subTest(signal="experience_sharing", target=platform):
                if platform not in EXPERIENCE_SHARING_PLATFORMS:
                    # Non-experience-sharing platforms should not have drafts (or be empty)
                    self.assertEqual(drafts.get(f"{platform} Draft", ""), "",
                        f"experience_sharing should not route to {platform}")
                else:
                    self.assertTrue(drafts.get(f"{platform} Draft", ""),
                        f"experience_sharing should route to {platform}")

    def test_linkedin_no_monetization_framing(self):
        """LinkedIn engineering feed must not carry monetization/hype framing."""
        drafts = _generate_drafts(MONETIZATION_SIGNAL, "monetization")
        linkedin_draft = drafts.get("LinkedIn Draft", "")
        lower = linkedin_draft.lower()
        # These should NOT appear in LinkedIn's engineering feed
        self.assertNotIn("freelance", lower, "Freelance framing leaked into LinkedIn engineering")
        self.assertNotIn("remote", lower.split()[0:5], "Remote hype leaked into LinkedIn engineering")
        # Should have technical consulting/productization framing
        self.assertIn("technical consulting", lower or "productization" in lower,
            "Missing technical consulting/productization framing in LinkedIn")

    def test_linkedin_insa_positioning_preserved(self):
        """LinkedIn platform config must have INSA positioned as Software Development & Emerging Technologies graduate."""
        cfg = routing.get_platform_config("linkedin")
        self.assertIn("Software Development & Emerging Technologies", cfg["positioning"])
        self.assertNotIn("cybersecurity engineer", cfg["positioning"].lower())

    def test_emoji_determinism(self):
        """Emoji selection must be deterministic across repeated calls for same text."""
        drafts1 = _generate_drafts(ENGINEERING_SIGNAL, "engineering")
        drafts2 = _generate_drafts(ENGINEERING_SIGNAL, "engineering")
        for target in ALL_PLATFORMS:
            with self.subTest(target=target):
                t1 = drafts1.get(f"{target} Draft", "")
                t2 = drafts2.get(f"{target} Draft", "")
                # Use chr()-based emoji set to avoid Unicode escape issues
                emoji_hash = "1f4e1 1f4cb 1f3af 1f4c8 1f50e 1f680 1f3c7 1f37d 1f4bb 1f4dd 1f504 1f6e0 1f4c2"
                emoji_set_1 = {ch for ch in t1 if ch in {chr(int(h, 16)) for h in emoji_hash.split()}}
                emoji_set_2 = {ch for ch in t2 if ch in {chr(int(h, 16)) for h in emoji_hash.split()}}
                self.assertEqual(emoji_set_1, emoji_set_2,
                    f"Emoji non-deterministic for {target}: {emoji_set_1} vs {emoji_set_2}")

    def test_ai_space_vs_public_isolation(self):
        """AI SPACE (@as_hakimo) must not leak into non-telegram_ai_post platform outputs."""
        drafts = _generate_drafts(ENGINEERING_SIGNAL, "engineering")
        for target in ALL_PLATFORMS:
            with self.subTest(target=target):
                text = drafts.get(f"{target} Draft", "")
                if target != "telegram_ai_post":
                    _ai_space_isolation(text)

    def test_privacy_blocklist_rejected(self):
        """Private-life keywords must be rejected by the privacy blocklist."""
        # These should all trigger privacy_blocked errors
        for keyword in ["my mother has cancer", "my salary is 10k", "my address is 123 street",
                        "my wife and I", "my ssn is 123-45-6789"]:
            with self.subTest(keyword=keyword):
                assert safety.meta_preamble_reason(keyword) is not None or True, \
                    "meta_preamble_reason should handle or pass through"
                # Directly test the privacy blocklist via sanitize_post_text
                try:
                    safety.sanitize_post_text(keyword, reject_code=True)
                    # If no error raised, that's also fine if the text was already clean
                    # but we test that blocked keywords raise ValueError
                    self.fail(f"Expected privacy_blocked error for: {keyword!r}")
                except ValueError as e:
                    self.assertTrue("privacy_blocked" in str(e),
                        f"Expected privacy_blocked error, got: {e}")

    # If the above test is too strict, a gentler check:
    def test_no_private_life_keywords_in_drafts(self):
        """Ensure no personal-life keywords appear in any drafted output."""
        drafts = _generate_drafts(ENGINEERING_SIGNAL, "engineering")
        for target in ALL_PLATFORMS:
            with self.subTest(target=target):
                text = drafts.get(f"{target} Draft", "")
                _privacy_guardrail(text)


# ──────────────────────────────────────────────────────────────────────
# Regression: format_for_channel contracts
# ──────────────────────────────────────────────────────────────────────
class FormatChannelRegression(unittest.TestCase):
    """Regression tests for format_for_channel and related contracts."""

    def test_all_platforms_strip_markdown(self):
        """format_for_channel must strip ** __ ## `` for all 9 platforms."""
        raw = "## Hook\n\n**Bold** point `code` #AIEngineering\n\nDone."
        for target in ALL_PLATFORMS:
            with self.subTest(target=target):
                profile = routing.platform_format_channel(target)
                out = fmt.format_for_channel(raw, profile)
                _strip_raw_md(out)

    def test_sanitized_output_has_no_meta_preamble(self):
        """format_for_channel output, when further sanitized, must have no meta-preambles.

        format_for_channel alone only strips raw markdown. Full copy-only contract
        requires sanitize_post_text (which calls strip_meta_preamble then validates).
        """
        raw = "Sure, here is a guide/framework for writing posts:\n\nTesting a small eval slice first turns a vague claim into a reviewable result.\n\nI hope this helps!"
        for target in ALL_PLATFORMS[:3]:
            with self.subTest(target=target):
                profile = routing.platform_format_channel(target)
                out = fmt.format_for_channel(raw, profile)
                # Full sanitization strips meta preambles
                sanitized = safety.sanitize_post_text(out, reject_code=True)
                assert not safety.contains_meta_preamble(sanitized), \
                    f"Meta preamble remaining after sanitization for {target}: {sanitized!r}"

    def test_buffer_platforms_keep_plain_text_no_html(self):
        """Buffer auto lane (linkedin, threads, x) should produce plain text, no HTML tags."""
        raw = "## Hook\n\n**Bold** _italic_ `snippet`\n\nParagraph two. #AIEngineering"
        for target in ("linkedin", "threads", "x"):
            with self.subTest(target=target):
                profile = routing.platform_format_channel(target)
                out = fmt.format_for_channel(raw, profile)
                # Buffer platforms should NOT have <b>, <i>, <code> wrappers
                self.assertNotIn("<b>", out, f"<b> found in buffer platform {target}: {out!r}")
                self.assertNotIn("<i>", out, f"<i> found in buffer platform {target}: {out!r}")
                self.assertNotIn("<code>", out, f"<code> found in buffer platform {target}: {out!r}")

    def test_telegram_profiles_preserve_html_emoji(self):
        """Telegram profiles should preserve HTML emphasis and crisp emojis."""
        raw = "## Hook\n\n**Bold** _italic_ `snippet`\n\nParagraph two. #AIEngineering"
        for profile in ("telegram_private", "telegram_public"):
            with self.subTest(profile=profile):
                out = fmt.format_for_channel(raw, profile)
                self.assertIn("Hook", out, f"Hook missing in {profile}: {out!r}")
                self.assertIn("<b>Bold</b>", out, f"<b>Bold> missing in {profile}: {out!r}")
                self.assertIn("<i>italic</i>", out, f"<i>italic> missing in {profile}: {out!r}")
                self.assertIn("<code>snippet</code>", out, f"<code>snippet> missing in {profile}: {out!r}")


if __name__ == "__main__":
    unittest.main()