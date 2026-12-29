import pytest

from pathlib import Path


@pytest.fixture(autouse=True)
def isolate_publish_ledger(tmp_path):
    """Redirect PUBLISH_LEDGER_FILE to a per-test tmp file so pytest never writes
    synthetic rows into data/publish-ledger.jsonl."""
    import os
    os.environ["PUBLISH_LEDGER_FILE"] = str(tmp_path / "publish-ledger.jsonl")
    yield
    # Cleanup: remove the temp file after the test
    ledger = Path(os.getenv("PUBLISH_LEDGER_FILE", ""))
    if ledger.exists():
        ledger.unlink()

