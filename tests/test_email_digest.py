import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_inputs as fi
import send_telegram as st


class CleanTextStyleStrippingTests(unittest.TestCase):
    def test_style_and_script_blocks_are_stripped_before_tags(self):
        html = (
            '<html><head><style type="text/css">'
            "div, p, a, li, td { -webkit-text-size-adjust: none; } "
            "@media (max-width: 600px) { .full { width: 100% !important } }"
            "</style>"
            "<SCRIPT>alert('boom')</SCRIPT></head>"
            "<body><p>Hello&nbsp;<b>World</b> &amp; friends</p>"
            "<style>.second{color:red}</style></body></html>"
        )
        text = fi.clean_text(html, 500)
        self.assertEqual(text, "Hello World & friends")
        for leak in ("div, p", "-webkit", "max-width", "color:red", "alert", "{"):
            self.assertNotIn(leak, text)

    def test_unclosed_style_block_is_stripped(self):
        html = "<p>Intro</p><style>body{background:#fff} .x{display:none}"
        self.assertEqual(fi.clean_text(html, 200), "Intro")

    def test_entities_nbsp_and_invisible_chars_collapsed(self):
        raw = "Hello&nbsp;&amp;&nbsp;welcome\u200b \u00ad  back\ufeff"
        self.assertEqual(fi.clean_text(raw, 200), "Hello & welcome back")


class LearningGrantPromoFilteringTests(unittest.TestCase):
    def test_reengagement_drip_and_promo_are_noise_drop(self):
        css = (
            "div, p, a, li, td { -webkit-text-size-adjust: none; } "
            "a img { border: 0 } ul li { text-align: left; }"
        )
        cases = [
            {
                "from": "Alison Learning",
                "subject": "Abdrezak, your course wants to spend Friday with you.💘 Don't you?",
                "snippet": f"Abdrezak, your course wants to spend Friday with you.💘 Don't you? {css}",
            },
            {
                "from": "Alison Learning",
                "subject": "Abdrezak, got a minute? Turn it into a learning moment! 👏🏼",
                "snippet": f"Abdrezak, got a minute? Turn it into a learning moment! 👏🏼 {css}",
            },
            {
                "from": "Alison Learning",
                "subject": "Abdrezak, guess you’re ignoring us. We’ll stop these emails then. 💔",
                "snippet": f"Abdrezak, guess you’re ignoring us. We’ll stop these emails then. 💔 {css}",
            },
            {
                "from": "eLearning Industry",
                "subject": "eLearning Unscripted - When AI Takes the Sandbox",
                "snippet": (
                    "Welcome to eLearning Unscripted, the podcast by eLearning Industry. "
                    "Join our Learning and Development professionals for episode 3."
                ),
            },
            {
                "from": "TECH Global University",
                "subject": "NEW Grand Master's in Psychological Management and Intervention in Learning Difficulties",
                "snippet": (
                    "Advanced master’s degree in Learning Difficulties. Download dossier. "
                    "The world's largest faculty of psychology. University Degree TECH."
                ),
            },
            {
                "from": "Alison Courses",
                "subject": "Abdrezak, got a little free time? Pick up a new hobby 👀",
                "snippet": f"Got a little free time? Pick up a new hobby. {css}",
            },
        ]
        for item in cases:
            with self.subTest(subject=item["subject"]):
                self.assertEqual(fi.classify_gmail_item(item), "NOISE_DROP")

    def test_real_scholarship_or_fellowship_still_learning_grant(self):
        cases = [
            {"from": "Coursera", "subject": "Your certification scholarship", "snippet": "Fellowship"},
            {
                "from": "Global Grants",
                "subject": "Fully funded fellowship application deadline",
                "snippet": "Eligibility details and mentorship for the 2027 cohort.",
            },
            {
                "from": "University Aid",
                "subject": "Scholarship application deadline",
                "snippet": "<style>div,p{color:red}</style><p>Apply now for the&nbsp;tuition bursary.</p>",
            },
        ]
        for item in cases:
            with self.subTest(subject=item["subject"]):
                self.assertEqual(fi.classify_gmail_item(item), "LEARNING_GRANT")


class DigestBodyTests(unittest.TestCase):
    def test_digest_strips_css_and_drops_drip_promo(self):
        items = [
            {
                "from": "Alison Learning",
                "subject": "Abdrezak, your course wants to spend Friday with you.💘 Don't you?",
                "snippet": "div, p, a, li, td { -webkit-text-size-adjust: none; }",
                "suggested_action": "",
            },
            {
                "from": "Coursera",
                "subject": "Your certification scholarship",
                "snippet": (
                    "<style>div, p, a, li, td { -webkit-text-size-adjust: none; }</style>"
                    "<p>Fellowship &amp; mentorship application&nbsp;open</p>"
                ),
                "suggested_action": "",
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            daily = root / "data/daily_emails.json"
            daily.write_text(json.dumps(items), encoding="utf-8")
            old_daily, old_state, old_send = st.DAILY_EMAILS_JSON, st.STATE_FILE, st.send_message
            sent: list[str] = []

            def fake_send(text, *args, **kwargs):
                sent.append(text)
                return True

            st.DAILY_EMAILS_JSON = daily
            st.STATE_FILE = root / "data/.telegram_state.json"
            st.send_message = fake_send
            try:
                st.send_digest(force=True)
            finally:
                st.DAILY_EMAILS_JSON, st.STATE_FILE, st.send_message = old_daily, old_state, old_send
        self.assertEqual(len(sent), 1)
        body = sent[0]
        self.assertIn("[LEARNING_GRANT] Your certification scholarship", body)
        self.assertIn("Fellowship & mentorship application open", body)
        self.assertNotIn("div, p", body)
        self.assertNotIn("-webkit-text-size-adjust", body)
        self.assertNotIn("Alison", body)
        self.assertIn("1 noise item(s) dropped", body)


if __name__ == "__main__":
    unittest.main()
