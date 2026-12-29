import csv
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import compact_state


def _snapshot(root: Path):
    dirs = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_dir())
    files = {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }
    return dirs, files


class CompactStateTests(unittest.TestCase):
    def test_old_focus_reports_archived_while_recent_reports_stay(self):
        today = datetime.now(timezone.utc).date()
        old_date = today - timedelta(days=45)
        recent_date = today - timedelta(days=5)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            reports.mkdir()
            old_name = f"focus-{old_date.isoformat()}.md"
            recent_name = f"focus-{recent_date.isoformat()}.md"
            old_content = "# Focus Check-in\nold report\n"
            recent_content = "# Focus Check-in\nrecent report\n"
            (reports / old_name).write_text(old_content, encoding="utf-8")
            (reports / recent_name).write_text(recent_content, encoding="utf-8")

            summary = compact_state.run_compaction(
                root=root,
                keep_report_days=30,
                today=today,
            )

            self.assertEqual(len(summary["reports"]), 1)
            self.assertFalse((reports / old_name).exists())
            self.assertTrue((reports / recent_name).exists())
            archive_dir = root / "data" / "archive" / f"reports-{old_date.strftime('%Y-%m')}"
            archived = archive_dir / old_name
            self.assertTrue(archived.exists())
            self.assertEqual(archived.read_text(encoding="utf-8"), old_content)

    def test_oversized_csv_compacted_with_headers_and_archived_rows(self):
        today = datetime.now(timezone.utc).date()
        header = ["Date", "Status", "Note"]
        rows = [
            [f"2026-11-{day:02d}", "Done" if day % 2 else "Partial", f"row {day}, with comma"]
            for day in range(1, 13)
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data = root / "data"
            data.mkdir()
            source = data / "jobs-log.csv"
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
            source.write_text(buf.getvalue(), encoding="utf-8")

            result = compact_state.compact_csv_file(
                source,
                data / "archive",
                max_rows=3,
                today=today,
            )

            self.assertIsNotNone(result)
            self.assertEqual(result["kept_rows"], 3)
            self.assertEqual(result["archived_rows"], 9)

            with source.open("r", encoding="utf-8", newline="") as f:
                compacted = list(csv.reader(f))
            self.assertEqual(compacted[0], header)
            self.assertEqual(compacted[1:], rows[-3:])

            archive_path = data / "archive" / "jobs-log-2026-11.csv"
            self.assertTrue(archive_path.exists())
            with archive_path.open("r", encoding="utf-8", newline="") as f:
                archived = list(csv.reader(f))
            self.assertEqual(archived[0], header)
            self.assertEqual(archived[1:], rows[:-3])

    def test_dry_run_makes_zero_filesystem_mutations(self):
        today = datetime.now(timezone.utc).date()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            data = root / "data"
            reports.mkdir()
            data.mkdir()
            old_name = f"focus-{(today - timedelta(days=90)).isoformat()}.md"
            (reports / old_name).write_text("# Focus Check-in\nold\n", encoding="utf-8")
            (reports / f"focus-{today.isoformat()}.md").write_text(
                "# Focus Check-in\nnew\n", encoding="utf-8"
            )
            csv_buf = io.StringIO()
            csv_writer = csv.writer(csv_buf, lineterminator="\n")
            csv_writer.writerow(["Date", "Status"])
            for day in range(1, 7):
                csv_writer.writerow([f"2026-10-{day:02d}", "Done"])
            (data / "activity-log.csv").write_text(csv_buf.getvalue(), encoding="utf-8")

            before = _snapshot(root)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = compact_state.main(
                    [
                        "--root",
                        str(root),
                        "--dry-run",
                        "--keep-report-days",
                        "30",
                        "--max-csv-rows",
                        "2",
                        "--archive-dir",
                        "data/archive",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(_snapshot(root), before)
            self.assertFalse((data / "archive").exists())
            self.assertIn("dry-run", out.getvalue())

    def test_running_twice_is_idempotent(self):
        today = datetime.now(timezone.utc).date()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            data = root / "data"
            reports.mkdir()
            data.mkdir()
            old_name = f"focus-{(today - timedelta(days=60)).isoformat()}.md"
            (reports / old_name).write_text("# Focus Check-in\nold\n", encoding="utf-8")
            (reports / f"focus-{today.isoformat()}.md").write_text(
                "# Focus Check-in\nnew\n", encoding="utf-8"
            )
            csv_buf = io.StringIO()
            csv_writer = csv.writer(csv_buf, lineterminator="\n")
            csv_writer.writerow(["Date", "Status"])
            for day in range(1, 9):
                csv_writer.writerow([f"2026-09-{day:02d}", "Done"])
            (data / "email-log.csv").write_text(csv_buf.getvalue(), encoding="utf-8")

            argv = [
                "--root",
                str(root),
                "--keep-report-days",
                "30",
                "--max-csv-rows",
                "3",
                "--archive-dir",
                "data/archive",
            ]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(compact_state.main(argv), 0)
            after_first = _snapshot(root)

            archive_csv = data / "archive" / "email-log-2026-09.csv"
            archive_rows = list(csv.reader(archive_csv.read_text(encoding="utf-8").splitlines()))
            self.assertEqual(len(archive_rows), 1 + 5)

            with redirect_stdout(io.StringIO()):
                self.assertEqual(compact_state.main(argv), 0)
            self.assertEqual(_snapshot(root), after_first)


if __name__ == "__main__":
    unittest.main()
