"""Real local SMB share integration test (Windows, administrator only)."""

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from chunk_store import storage_available
from config import ConfigManager
from manifest import ManifestDB
from network_target import probe_target_writable
from syncer import LocalSyncer, get_ssd_status

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not storage_available(),
    reason="Windows with the Rust storage engine is required for the real SMB test",
)


def _run_powershell(command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture()
def local_share(tmp_path):
    target = tmp_path / "share_root"
    target.mkdir()
    share_name = f"GhostBackupTest{os.getpid()}"
    escaped = str(target).replace("'", "''")
    created = _run_powershell(
        f"New-SmbShare -Name '{share_name}' -Path '{escaped}' -FullAccess $env:USERNAME"
    )
    if created.returncode != 0:
        message = (
            "Could not create a local SMB share (administrator permission needed): "
            f"{created.stderr.strip()[:200]}"
        )
        if os.getenv("GHOSTBACKUP_REQUIRE_SMB_CI") == "1":
            pytest.fail(message)
        pytest.skip(message)
    unc = f"\\\\localhost\\{share_name}"
    try:
        yield unc, target
    finally:
        _run_powershell(f"Remove-SmbShare -Name '{share_name}' -Force -Confirm:$false")


def _fake_secret_factory(monkeypatch):
    key = Fernet.generate_key()

    def fake_get(username: str, _env_var: str) -> str:
        if username == "encryption_key":
            return key.decode("ascii")
        if username == "hkdf_salt":
            return "smb-integration-test-salt"
        return ""

    monkeypatch.setattr(ConfigManager, "_get_secret", staticmethod(fake_get))


@pytest.mark.parametrize("dedup", [True, False])
def test_backup_restore_to_primary_and_secondary_smb_shares(
    local_share, tmp_path, monkeypatch, dedup
):
    unc, _share_root = local_share
    secondary = unc + "\\secondary"
    _fake_secret_factory(monkeypatch)

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    data = (b"mixed-smb-share-data-" * 4000) + bytes(range(256)) * 40
    (source_dir / "smb-file.bin").write_bytes(data)

    cfg = ConfigManager(config_path=tmp_path / "config.yaml")
    cfg.update({
        "ssd_path": unc,
        "secondary_ssd_path": secondary,
        "dedup_enabled": dedup,
        "max_file_size_gb": 0,
        "sources": [{"label": "Docs", "path": str(source_dir), "enabled": True}],
    })
    manifest = ManifestDB(tmp_path / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)

    probe_target_writable(unc)
    status = get_ssd_status(unc)
    assert status["status"] == "ok", status
    assert status.get("network") is True
    assert status.get("fs_type") == "smb"

    try:
        changed, _skipped = syncer.scan_source(
            {"label": "Docs", "path": str(source_dir)}, force_full=True
        )
        assert len(changed) == 1
        run_id = manifest.create_run(full_backup=True)
        assert run_id is not None
        backup_path = syncer.copy_file(changed[0], run_id)
        manifest.record_file(
            run_id, changed[0], backup_path, key_fingerprint=syncer.key_fingerprint
        )
        manifest.flush()
        run = manifest.get_run(run_id)
        manifest.finalize_run(run_id, {
            "started_at": str(run["started_at"]),
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "status": "success",
            "files_transferred": 1,
            "files_skipped": 0,
            "files_failed": 0,
            "bytes_transferred": len(data),
        })
        rows = manifest.get_files(run_id)
        assert rows[0]["storage_format"] == ("chunked" if dedup else "file")
        assert rows[0].get("secondary_path")
        assert Path(rows[0]["backup_path"]).exists()
        assert Path(rows[0]["secondary_path"]).exists()
        if dedup:
            assert (Path(unc) / ".ghostbackup" / "chunks").exists()
            assert (Path(secondary) / ".ghostbackup" / "chunks").exists()

        verify = syncer.verify_files(rows)
        assert verify["verified"] == 2
        assert verify["failed"] == 0 and verify["missing"] == 0

        restore_dir = tmp_path / "restore"
        result = syncer.restore_files(rows, str(restore_dir))
        assert result["restored"] == 1 and result["failed"] == 0
        assert (restore_dir / "smb-file.bin").read_bytes() == data
    finally:
        manifest.close()
