#!/usr/bin/env python3
"""Compact state and report rotation (stdlib only, idempotent).

Rotates old ``reports/focus-YYYY-MM-DD.md`` files into
``data/archive/reports-YYYY-MM/`` and compacts oversized append-only CSV logs
in ``data/`` by moving older rows into ``data/archive/<stem>-YYYY-MM.csv``
while keeping the newest rows and headers intact.

Safe defaults:
  * ``--dry-run`` makes zero filesystem mutations.
  * Running twice in a row is a no-op the second time.
  * No external dependencies beyond the Python standard library.
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import re
import shutil
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOCUS_REPORT_RE = re.compile(r"^focus-(\d{4}-\d{2}-\d{2})\.md$")
DATE_MONTH_RE = re.compile(r"^\s*(\d{4})[-/](\d{1,2})")
DEFAULT_KEEP_REPORT_DAYS = 30
DEFAULT_MAX_CSV_ROWS = 1000
DEFAULT_ARCHIVE_DIR = "data/archive"


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _coerce_date(value: date | datetime | None) -> date:
    if value is None:
        return _today_utc()
    if isinstance(value, datetime):
        return value.date()
    return value


def _move_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
    except OSError:
        shutil.copy2(src, dest)
        src.unlink()


def compact_reports(
    reports_dir: Path | str,
    archive_dir: Path | str,
    keep_report_days: int = DEFAULT_KEEP_REPORT_DAYS,
    *,
    today: date | datetime | None = None,
    dry_run: bool = False,
) -> list[dict]:
    """Archive focus reports older than ``keep_report_days``.

    Reports are moved to ``<archive_dir>/reports-YYYY-MM/<original name>``.
    The most recent report is always retained in ``reports_dir`` even when all
    reports are older than the retention window.
    """
    reports_dir = Path(reports_dir)
    archive_dir = Path(archive_dir)
    if not reports_dir.is_dir():
        return []

    today_date = _coerce_date(today)
    cutoff = today_date - timedelta(days=max(0, int(keep_report_days)))

    candidates: list[tuple[date, Path]] = []
    for path in sorted(reports_dir.iterdir()):
        if not path.is_file():
            continue
        match = FOCUS_REPORT_RE.match(path.name)
        if not match:
            continue
        try:
            report_date = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        candidates.append((report_date, path))

    if not candidates:
        return []

    to_archive = [(d, p) for d, p in candidates if d < cutoff]
    # Never rotate away every report: keep the newest one in reports/.
    if to_archive and len(to_archive) == len(candidates):
        newest_date = max(d for d, _ in candidates)
        to_archive = [(d, p) for d, p in to_archive if d != newest_date]
    if not to_archive:
        return []

    actions: list[dict] = []
    for report_date, source in sorted(to_archive, key=lambda item: (item[0], item[1].name)):
        month = report_date.strftime("%Y-%m")
        dest_dir = archive_dir / f"reports-{month}"
        dest = dest_dir / source.name
        action = {
            "source": str(source),
            "destination": str(dest),
            "month": month,
            "dry_run": dry_run,
        }
        if dry_run:
            actions.append(action)
            continue

        dest_dir.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            if dest.read_bytes() == source.read_bytes():
                source.unlink()
                action["deduplicated"] = True
            else:
                counter = 1
                while True:
                    alternate = dest_dir / f"{source.stem}-{counter}{source.suffix}"
                    if not alternate.exists():
                        break
                    counter += 1
                _move_file(source, alternate)
                action["destination"] = str(alternate)
        else:
            _move_file(source, dest)
        actions.append(action)
    return actions


def _read_csv(path: Path) -> tuple[list[list[str]], bool, str]:
    raw = path.read_bytes()
    had_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = list(csv.reader(io.StringIO(text, newline="")))
    return rows, had_bom, newline


def _write_csv_atomic(
    path: Path,
    rows: list[list[str]],
    *,
    had_bom: bool,
    newline: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}")
    encoding = "utf-8-sig" if had_bom else "utf-8"
    try:
        with tmp.open("w", encoding=encoding, newline="") as handle:
            writer = csv.writer(handle, lineterminator=newline)
            writer.writerows(rows)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _date_column_index(header: list[str]) -> int:
    for index, column in enumerate(header):
        normalized = column.strip().lower()
        if normalized in {"date", "timestamp", "created_at", "time"}:
            return index
    return 0


def _row_month(row: list[str], date_index: int, fallback_month: str) -> str:
    value = ""
    if 0 <= date_index < len(row):
        value = row[date_index]
    elif row:
        value = row[0]
    match = DATE_MONTH_RE.match(value or "")
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}"
    return fallback_month


def compact_csv_file(
    path: Path | str,
    archive_dir: Path | str,
    max_rows: int = DEFAULT_MAX_CSV_ROWS,
    *,
    today: date | datetime | None = None,
    dry_run: bool = False,
) -> dict | None:
    """Compact one CSV log if it has more than ``max_rows`` data rows."""
    path = Path(path)
    archive_dir = Path(archive_dir)
    if not path.is_file():
        return None

    rows, had_bom, newline = _read_csv(path)
    if not rows:
        return None
    header = rows[0]
    data_rows = rows[1:]
    max_rows = max(0, int(max_rows))
    if len(data_rows) <= max_rows:
        return None

    if max_rows == 0:
        archived_rows = data_rows
        kept_rows: list[list[str]] = []
    else:
        split = len(data_rows) - max_rows
        archived_rows = data_rows[:split]
        kept_rows = data_rows[split:]

    fallback_month = _coerce_date(today).strftime("%Y-%m")
    date_index = _date_column_index(header)
    grouped: dict[str, list[list[str]]] = {}
    for row in archived_rows:
        month = _row_month(row, date_index, fallback_month)
        grouped.setdefault(month, []).append(row)

    archive_actions: list[dict] = []
    for month in sorted(grouped):
        archive_path = archive_dir / f"{path.stem}-{month}.csv"
        grouped_rows = grouped[month]
        action = {
            "source": str(path),
            "archive": str(archive_path),
            "rows": len(grouped_rows),
            "month": month,
            "dry_run": dry_run,
        }
        if dry_run:
            archive_actions.append(action)
            continue

        if archive_path.exists():
            existing_rows, archive_bom, archive_newline = _read_csv(archive_path)
            if existing_rows and existing_rows[0] != header:
                raise ValueError(
                    f"Archive header mismatch for {archive_path}: "
                    f"{existing_rows[0]!r} != {header!r}"
                )
            combined = existing_rows if existing_rows else [header]
            combined = combined + grouped_rows
            _write_csv_atomic(
                archive_path,
                combined,
                had_bom=archive_bom,
                newline=archive_newline,
            )
        else:
            _write_csv_atomic(
                archive_path,
                [header] + grouped_rows,
                had_bom=had_bom,
                newline=newline,
            )
        archive_actions.append(action)

    if not dry_run:
        _write_csv_atomic(
            path,
            [header] + kept_rows,
            had_bom=had_bom,
            newline=newline,
        )

    return {
        "source": str(path),
        "kept_rows": len(kept_rows),
        "archived_rows": len(archived_rows),
        "archives": archive_actions,
        "dry_run": dry_run,
    }


def run_compaction(
    root: Path | str | None = None,
    *,
    reports_dir: Path | str | None = None,
    data_dir: Path | str | None = None,
    archive_dir: Path | str | None = None,
    keep_report_days: int = DEFAULT_KEEP_REPORT_DAYS,
    max_csv_rows: int = DEFAULT_MAX_CSV_ROWS,
    dry_run: bool = False,
    today: date | datetime | None = None,
) -> dict:
    """Run report rotation and CSV compaction under ``root``."""
    base = Path(root) if root is not None else ROOT
    reports_path = Path(reports_dir) if reports_dir is not None else base / "reports"
    data_path = Path(data_dir) if data_dir is not None else base / "data"

    if archive_dir is None:
        archive_path = data_path / "archive"
    else:
        archive_path = Path(archive_dir)
        if not archive_path.is_absolute():
            archive_path = base / archive_path

    today_date = _coerce_date(today)
    report_actions = compact_reports(
        reports_path,
        archive_path,
        keep_report_days,
        today=today_date,
        dry_run=dry_run,
    )

    csv_results: list[dict] = []
    if data_path.is_dir():
        csv_files = sorted(
            p
            for p in data_path.iterdir()
            if p.is_file() and p.suffix.lower() == ".csv"
        )
        for csv_path in csv_files:
            result = compact_csv_file(
                csv_path,
                archive_path,
                max_csv_rows,
                today=today_date,
                dry_run=dry_run,
            )
            if result is not None:
                csv_results.append(result)

    return {
        "dry_run": dry_run,
        "reports_dir": str(reports_path),
        "data_dir": str(data_path),
        "archive_dir": str(archive_path),
        "reports": report_actions,
        "csv": csv_results,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rotate old focus reports and compact oversized CSV state logs."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report planned actions without writing or deleting anything.",
    )
    parser.add_argument(
        "--keep-report-days",
        type=int,
        default=DEFAULT_KEEP_REPORT_DAYS,
        help=f"Retain focus reports newer than this many days (default: {DEFAULT_KEEP_REPORT_DAYS}).",
    )
    parser.add_argument(
        "--max-csv-rows",
        type=int,
        default=DEFAULT_MAX_CSV_ROWS,
        help=f"Maximum data rows to keep per CSV log (default: {DEFAULT_MAX_CSV_ROWS}).",
    )
    parser.add_argument(
        "--archive-dir",
        default=DEFAULT_ARCHIVE_DIR,
        help=f"Archive destination directory (default: {DEFAULT_ARCHIVE_DIR}).",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="Repository root override (defaults to the repo containing this script).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.keep_report_days < 0:
        parser.error("--keep-report-days must be >= 0")
    if args.max_csv_rows < 0:
        parser.error("--max-csv-rows must be >= 0")

    try:
        summary = run_compaction(
            root=args.root,
            archive_dir=args.archive_dir,
            keep_report_days=args.keep_report_days,
            max_csv_rows=args.max_csv_rows,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # pragma: no cover - defensive CLI guard
        print(f"[compact] ERROR: {exc}", file=sys.stderr)
        return 1

    prefix = "[compact][dry-run]" if args.dry_run else "[compact]"
    for action in summary["reports"]:
        print(
            f"{prefix} archive report {action['source']} -> {action['destination']}"
        )
    for result in summary["csv"]:
        print(
            f"{prefix} compact {result['source']}: "
            f"archived={result['archived_rows']} kept={result['kept_rows']}"
        )
        for archive in result["archives"]:
            print(
                f"{prefix}   archive rows {archive['rows']} -> {archive['archive']}"
            )

    total_reports = len(summary["reports"])
    total_csv = len(summary["csv"])
    total_archived_rows = sum(item["archived_rows"] for item in summary["csv"])
    if total_reports == 0 and total_csv == 0:
        print(f"{prefix} nothing to do")
    else:
        verb = "would process" if args.dry_run else "processed"
        print(
            f"{prefix} {verb} {total_reports} report(s) and "
            f"{total_csv} CSV log(s) ({total_archived_rows} archived row(s))"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
