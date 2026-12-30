import pytest

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Working-tree state files that tests must never leave modified.
PROTECTED_FILES = (
    ROOT / "data" / "publish-ledger.jsonl",
    ROOT / "data" / "ideas-backlog.json",
    ROOT / "data" / "schedule.json",
    ROOT / "memory" / "lessons-learned.md",
)


def _snapshot(path: Path):
    if not path.exists():
        return None
    return path.read_bytes()


@pytest.fixture(autouse=True)
def isolate_publish_ledger(tmp_path, monkeypatch):
    """Redirect PUBLISH_LEDGER_FILE to a per-test tmp file so pytest never writes
    synthetic rows into data/publish-ledger.jsonl."""
    monkeypatch.setenv("PUBLISH_LEDGER_FILE", str(tmp_path / "publish-ledger.jsonl"))


@pytest.fixture(autouse=True)
def restore_protected_files():
    """Snapshot/restore the protected state files so pytest never mutates them
    in the working tree (tests may still touch them inside a test)."""
    saved = [(path, _snapshot(path)) for path in PROTECTED_FILES]
    yield
    for path, data in saved:
        if data is None:
            if path.exists():
                path.unlink()
        else:
            path.write_bytes(data)
