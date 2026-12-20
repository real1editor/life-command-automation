import json
import os
import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_inputs as fi
import handle_telegram_callback as cb
import publish_buffer as pb


class Batch2Tests(unittest.TestCase):
    def test_non_job_prefilter_drops_security_newsletter_promo(self):
        self.assertEqual(fi.non_job_reason({"Job Title": "Please verify your new device", "Description": "security alert", "Job URL": "https://linkedin.com"}), "non-job-keyword")
        self.assertEqual(fi.non_job_reason({"Job Title": "Weekly newsletter: top deals", "Description": "Unsubscribe here", "Job URL": "https://example.com"}), "non-job-keyword")
        self.assertIsNone(fi.non_job_reason({"Job Title": "Python automation freelancer", "Description": "Need script to automate CSV and API", "Job URL": "https://example.com/job/1"}))

    def test_dedupe_key_and_merge(self):
        a = {"Job URL": "https://Example.com/jobs/123/?utm_source=x", "Job Title": "Python Automation", "Platform": "X"}
        b = {"Job URL": "https://example.com/jobs/123", "Job Title": "Python Automation ", "Platform": "X"}
        self.assertEqual(fi.dedupe_key(a["Job URL"], a["Job Title"], a["Platform"]), fi.dedupe_key(b["Job URL"], b["Job Title"], b["Platform"]))
        existing = [{"Job URL": "https://example.com/jobs/123", "Job Title": "Old", "Platform": "X"}]
        merged, added = fi.merge_new_jobs(existing, [b])
        self.assertEqual(added, 0)
        self.assertEqual(len(merged), 1)

    def test_score_job_tracks_and_proposal_gating(self):
        row = {
            "Job Title": "Need Next.js + TypeScript + Supabase dashboard",
            "Description": "Build a React dashboard with Supabase auth and Postgres. Clear scope and milestones.",
            "Job URL": "https://example.com/job/2",
            "Platform": "Upwork",
            "Skill Track": "",
        }
        score, missing, suggested = fi.score_job(row)
        self.assertGreaterEqual(score, 7)
        self.assertEqual(suggested, "fullstack-web")
        self.assertEqual(missing, "None")
        facts = {"fullstack-web": ["Built Next.js dashboard with Supabase auth in this repo."]}
        proposal = fi.build_grounded_proposal({**row, "Skill Track": "fullstack-web", "Match Score": str(score)}, facts)
        self.assertIn("Supabase", proposal)
        self.assertNotIn("10 years", proposal.lower())

    def test_callback_approve_skip_wiring(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            state = {
                "job_action_map": {
                    "abc123def4567890": {"key": "url:https://example.com/job/2", "legacy_key": "https://example.com/job/2"}
                }
            }
            (root / "data/.telegram_state.json").write_text(json.dumps(state), encoding="utf-8")
            tracker = root / "data/job-tracker.csv"
            tracker.write_text(
                "Date,Skill Track,Platform,Job Title,Job URL,Description,Match Score,Missing Requirements,Tailored Cover Letter,Status\n"
                "2026-01-01,fullstack-web,Upwork,Next.js dev,https://example.com/job/2,desc,8,None,Real proposal,Drafted\n",
                encoding="utf-8",
            )
            old_root = cb.ROOT
            old_state = cb.STATE_FILE
            old_tracker = cb.JOB_TRACKER
            cb.ROOT = root
            cb.STATE_FILE = root / "data/.telegram_state.json"
            cb.JOB_TRACKER = tracker
            try:
                self.assertTrue(cb.handle_job("approve", "abc123def4567890"))
                rows = cb.read_csv(tracker)
                self.assertEqual(rows[0]["Status"], "Approved")
                self.assertTrue(cb.handle_job("skip", "abc123def4567890"))
                rows = cb.read_csv(tracker)
                self.assertEqual(rows[0]["Status"], "Skipped")
            finally:
                cb.ROOT = old_root
                cb.STATE_FILE = old_state
                cb.JOB_TRACKER = old_tracker

    def test_buffer_draft_payload_mode(self):
        captured = {}
        def fake_gql(query, variables, api_key):
            captured["variables"] = variables
            return {"data": {"createPost": {"__typename": "Post", "id": "post1", "status": "draft"}}}
        old = pb.gql
        pb.gql = fake_gql
        try:
            ok, post_id, status = pb.create_post("key", "chan1", "hello", draft_only=True)
            self.assertTrue(ok)
            self.assertEqual(post_id, "post1")
            inp = captured["variables"]["input"]
            self.assertEqual(inp["mode"], "customized")
            self.assertTrue(inp.get("saveToDraft"))
            self.assertEqual(inp["idea"]["text"], "hello")
        finally:
            pb.gql = old


if __name__ == "__main__":
    unittest.main()
