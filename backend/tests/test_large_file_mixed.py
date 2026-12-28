"""CI wrapper for the mixed-data large-file backup check."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chunk_store import storage_available

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "large_mixed_backup.py"
SIZE_MB = int(os.environ.get("GHOSTBACKUP_LARGE_TEST_MB", "1024"))

pytestmark = pytest.mark.skipif(
    not storage_available(),
    reason="Rust storage engine is not built",
)


def test_mixed_data_large_file_backup_restore(tmp_path):
    summary_path = tmp_path / "large-summary.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--size-mb",
            str(SIZE_MB),
            "--target",
            str(tmp_path),
            "--json-out",
            str(summary_path),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    data = json.loads(summary_path.read_text(encoding="utf-8"))

    expected_bytes = SIZE_MB * 1024 ** 2
    assert data["size_bytes"] == expected_bytes
    assert data["restored"] == 1
    assert data["failed"] == 0
    assert data["verified"] == 1
    assert data["verify_failed"] == 0 and data["verify_missing"] == 0
    assert data["verify_all_verified"] == 1 and data["verify_all_failed"] == 0
    assert data["restored_file_checked"] is True
    assert not data["source_hash"].startswith("sparse1:")
    assert data["total_chunks"] > 1
    assert 0 < data["unique_chunks"] <= data["total_chunks"]
    assert data["store_ratio"] < 0.65
    assert data["peak_rss_mb"] <= 256.0
