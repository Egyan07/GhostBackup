"""Generate a large mixed-data file and test backup, verify and restore.

The default run is a 500 GiB dense mixed file on D:\\GhostBackupTest.  Use
--size-mb for quick checks, for example --size-mb 1024.  The file is a fixed
cycle of 50% random incompressible data, 30% zeros and 20% repeating text.
The test uses deduplication, compression, encryption and checksum
verification.  It checks restore samples, backup size, peak memory and
writes a JSON summary when --json-out is given.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

import psutil
import yaml
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from config import ConfigManager  # noqa: E402
from manifest import ManifestDB  # noqa: E402
from syncer import LocalSyncer  # noqa: E402

SEGMENT_BYTES = 512 * 1024
CYCLE_SEGMENTS = 10
ZERO_BLOCK = bytes(SEGMENT_BYTES)
DEFAULT_SEED = 20261229


def _text_block(index: int, length: int) -> bytes:
    header = (
        f"record {index:09d} mixed compressible data pattern "
        "invoice ledger summary 1234567890 | "
    ).encode("ascii")
    repeats = (length // len(header)) + 1
    return (header * repeats)[:length]


def iter_mixed_blocks(size: int, seed: int = DEFAULT_SEED) -> Iterator[bytes]:
    """Yield deterministic mixed blocks across the whole logical size."""
    rng = random.Random(seed)
    remaining = size
    segment = 0
    while remaining > 0:
        length = min(SEGMENT_BYTES, remaining)
        slot = segment % CYCLE_SEGMENTS
        if slot < 5:
            block = rng.randbytes(length)
        elif slot < 8:
            block = ZERO_BLOCK[:length]
        else:
            block = _text_block(segment, length)
        yield block
        remaining -= length
        segment += 1


def write_mixed_file(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    next_report = 0.05
    with open(path, "wb", buffering=4 * 1024 * 1024) as handle:
        for block in iter_mixed_blocks(size):
            handle.write(block)
            written += len(block)
            fraction = written / size if size else 1.0
            if fraction >= next_report:
                print(f"  generated {fraction * 100:5.1f}%", flush=True)
                next_report += 0.05


class RssSampler:
    """Sample this process's resident memory in a background thread."""

    def __init__(self, interval: float = 0.02):
        self._interval = interval
        self._process = psutil.Process()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.baseline = 0
        self.peak = 0

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                rss = self._process.memory_info().rss
            except (psutil.Error, OSError):
                break
            if rss > self.peak:
                self.peak = rss
            self._stop.wait(self._interval)

    def __enter__(self) -> "RssSampler":
        self.baseline = self._process.memory_info().rss
        self.peak = self.baseline
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    @property
    def delta_mb(self) -> float:
        return max(0, self.peak - self.baseline) / (1024 ** 2)


def _progress(label: str, total: int) -> Any:
    started = time.monotonic()
    last = [started]
    done = [0]

    def update(*args: Any) -> None:
        delta = int(args[-1])
        done[0] += delta
        now = time.monotonic()
        if now - last[0] >= 5.0:
            percent = (done[0] / total * 100.0) if total else 100.0
            speed = done[0] / (1024 ** 2) / max(now - started, 0.001)
            print(f"  {label}: {percent:5.1f}% ({speed:.0f} MiB/s)", flush=True)
            last[0] = now

    return update


def _set_test_secret(key: bytes) -> None:
    def fake_get_secret(username: str, _env_var: str) -> str:
        if username == "encryption_key":
            return key.decode("ascii")
        if username == "hkdf_salt":
            return "large-mixed-test-salt"
        return ""

    ConfigManager._get_secret = staticmethod(fake_get_secret)  # type: ignore[method-assign]


def _write_config(workdir: Path, source_dir: Path, ssd_dir: Path) -> Path:
    config_path = workdir / "config.yaml"
    config_data = {
        "ssd_path": str(ssd_dir),
        "secondary_ssd_path": "",
        "encryption": {"enabled": True},
        "schedule": {
            "time": "08:00",
            "timezone": "Europe/London",
            "max_job_minutes": 1440,
            "retry_count": 1,
            "retry_delay_minutes": 30,
        },
        "performance": {
            "concurrency": 1,
            "max_file_size_gb": 0,
            "chunk_size_mb": 4,
        },
        "backup": {
            "verify_checksums": True,
            "dedup_enabled": True,
            "compression_level": 3,
            "exclude_patterns": [],
        },
        "retention": {
            "daily_days": 365,
            "weekly_days": 2555,
            "guard_days": 7,
            "immutable_days": 7,
            "auto_prune": False,
        },
        "sources": [{"label": "LargeTest", "path": str(source_dir), "enabled": True}],
    }
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    return config_path


def _dir_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _sample_equal(first: Path, second: Path, size: int) -> None:
    block = min(4096, size)
    if block <= 0:
        return
    offsets = sorted({0, size // 3, (2 * size) // 3, max(0, size - block)})
    with open(first, "rb") as left, open(second, "rb") as right:
        for offset in offsets:
            left.seek(offset)
            right.seek(offset)
            if left.read(block) != right.read(block):
                raise RuntimeError(
                    f"Restored file differs at byte offset {offset}"
                )


def _mib_s(total_bytes: int, seconds: float) -> float:
    return round(total_bytes / (1024 ** 2) / seconds, 2) if seconds > 0 else 0.0


def run_check(
    workdir: Path,
    size: int,
    *,
    max_store_ratio: float,
    max_memory_mb: float,
) -> dict[str, Any]:
    source_dir = workdir / "source"
    source_dir.mkdir()
    ssd_dir = workdir / "ssd"
    ssd_dir.mkdir()
    source_file = source_dir / "mixed_large.bin"
    restore_dir = workdir / "restore"

    print(f"Generating {size / (1024 ** 3):.3f} GiB mixed file ...", flush=True)
    generate_started = time.monotonic()
    write_mixed_file(source_file, size)
    generate_seconds = time.monotonic() - generate_started
    print(f"Generated in {generate_seconds:.2f}s", flush=True)

    key = Fernet.generate_key()
    _set_test_secret(key)
    config_path = _write_config(workdir, source_dir, ssd_dir)
    cfg = ConfigManager(config_path=config_path)
    manifest = ManifestDB(workdir / "manifest.db")
    syncer = LocalSyncer(cfg, manifest)
    source_meta = {"label": "LargeTest", "path": str(source_dir), "enabled": True}

    try:
        with RssSampler() as sampler:
            scan_started = time.monotonic()
            changed, skipped = syncer.scan_source(source_meta, force_full=True)
            scan_seconds = time.monotonic() - scan_started
            if len(changed) != 1:
                raise RuntimeError(
                    f"Expected one changed file, got {len(changed)} (skipped {skipped})"
                )
            file_meta = changed[0]
            expected_hash = str(file_meta.get("xxhash") or "")
            if expected_hash.startswith("sparse1:"):
                raise RuntimeError("Dense mixed file was treated as sparse")
            if syncer.hash_file(source_file) != expected_hash:
                raise RuntimeError("Source hash changed during the test")
            print(f"Scanned in {scan_seconds:.2f}s", flush=True)

            run_id = manifest.create_run(full_backup=True)
            if run_id is None:
                raise RuntimeError("Could not create backup run")
            copy_cb = _progress("Backup", size)
            backup_started = time.monotonic()
            backup_path = syncer.copy_file(file_meta, run_id, on_progress=copy_cb)
            manifest.record_file(
                run_id,
                file_meta,
                backup_path,
                key_fingerprint=syncer.key_fingerprint,
            )
            manifest.flush()
            run = manifest.get_run(run_id)
            manifest.finalize_run(
                run_id,
                {
                    "started_at": str(run["started_at"]),
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "status": "success",
                    "files_transferred": 1,
                    "files_skipped": skipped,
                    "files_failed": 0,
                    "bytes_transferred": size,
                },
            )
            backup_seconds = time.monotonic() - backup_started
            print(f"Backed up in {backup_seconds:.2f}s", flush=True)

            rows = manifest.get_files(run_id)
            verify_started = time.monotonic()
            verify_files = syncer.verify_files(rows)
            verify_seconds = time.monotonic() - verify_started
            print(f"Verified backup in {verify_seconds:.2f}s", flush=True)
            if (
                verify_files.get("verified") != 1
                or verify_files.get("failed")
                or verify_files.get("missing")
            ):
                raise RuntimeError(f"Backup verification failed: {verify_files}")

            verify_all_started = time.monotonic()
            verify_all = syncer.verify_backups()
            verify_all_seconds = time.monotonic() - verify_all_started
            if (
                verify_all.get("verified") != 1
                or verify_all.get("failed")
                or verify_all.get("missing")
            ):
                raise RuntimeError(f"Full verification failed: {verify_all}")

            restore_cb = _progress("Restore", size)
            restore_started = time.monotonic()
            restore_result = syncer.restore_files(
                rows, str(restore_dir), on_progress=restore_cb
            )
            restore_seconds = time.monotonic() - restore_started
            print(f"Restored in {restore_seconds:.2f}s", flush=True)
            if restore_result.get("failed") or restore_result.get("restored") != 1:
                raise RuntimeError(f"Restore failed: {restore_result}")
            restored_file = restore_dir / "mixed_large.bin"
            if not restored_file.exists() or restored_file.stat().st_size != size:
                raise RuntimeError("Restored file is missing or has the wrong size")
            _sample_equal(source_file, restored_file, size)
            peak_rss_mb = round(sampler.delta_mb, 1)
    finally:
        manifest.close()

    recipe_path = Path(rows[0]["backup_path"])
    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    total_chunks = len(recipe.get("chunks", []))
    chunk_root = ssd_dir / ".ghostbackup" / "chunks"
    unique_chunks = (
        sum(1 for path in chunk_root.rglob("*.gbc") if path.is_file())
        if chunk_root.exists()
        else 0
    )
    store_bytes = _dir_size(ssd_dir)
    store_ratio = store_bytes / size if size else 0.0
    if store_ratio > max_store_ratio:
        raise RuntimeError(
            f"Backup store is too large: {store_ratio:.3f} of source "
            f"(limit {max_store_ratio:.3f})"
        )
    if peak_rss_mb > max_memory_mb:
        raise RuntimeError(
            f"Peak memory grew by {peak_rss_mb:.1f} MiB (limit {max_memory_mb:.1f} MiB)"
        )

    size_gb = size / (1024 ** 3)
    summary: dict[str, Any] = {
        "size_bytes": size,
        "size_gb": round(size_gb, 3),
        "source_hash": expected_hash,
        "generate_seconds": round(generate_seconds, 2),
        "scan_seconds": round(scan_seconds, 2),
        "backup_seconds": round(backup_seconds, 2),
        "verify_seconds": round(verify_seconds, 2),
        "verify_all_seconds": round(verify_all_seconds, 2),
        "restore_seconds": round(restore_seconds, 2),
        "scan_mib_s": _mib_s(size, scan_seconds),
        "backup_mib_s": _mib_s(size, backup_seconds),
        "verify_mib_s": _mib_s(size, verify_seconds),
        "restore_mib_s": _mib_s(size, restore_seconds),
        "peak_rss_mb": peak_rss_mb,
        "store_bytes": store_bytes,
        "store_ratio": round(store_ratio, 4),
        "total_chunks": total_chunks,
        "unique_chunks": unique_chunks,
        "restored": restore_result.get("restored", 0),
        "failed": restore_result.get("failed", 0),
        "verified": verify_files.get("verified", 0),
        "verify_failed": verify_files.get("failed", 0),
        "verify_missing": verify_files.get("missing", 0),
        "verify_all_verified": verify_all.get("verified", 0),
        "verify_all_failed": verify_all.get("failed", 0),
        "restored_file_checked": True,
    }
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--size-gb",
        type=float,
        default=500.0,
        help="Logical file size in GiB (default 500). Ignored with --size-mb.",
    )
    parser.add_argument(
        "--size-mb",
        type=int,
        default=None,
        help="Use a MiB size for a quick run instead of --size-gb.",
    )
    parser.add_argument(
        "--target",
        default=r"D:\GhostBackupTest",
        help="Existing folder for the temporary test folders (default D:\\GhostBackupTest).",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Keep the generated source, backup and restored folders.",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Write the summary JSON to this path.",
    )
    parser.add_argument(
        "--max-store-ratio",
        type=float,
        default=0.65,
        help="Fail if backup store size is above this ratio of the source size.",
    )
    parser.add_argument(
        "--max-memory-mb",
        type=float,
        default=256.0,
        help="Fail if peak process memory grows above this many MiB.",
    )
    args = parser.parse_args(argv)

    if args.size_mb is not None:
        size = int(args.size_mb) * 1024 ** 2
    else:
        size = int(float(args.size_gb) * 1024 ** 3)
    if size <= 0:
        print("Size must be greater than zero", file=sys.stderr)
        return 2

    target = Path(args.target).expanduser()
    if not target.exists():
        print(
            f"Target folder does not exist: {target}. Connect the drive or pass --target.",
            file=sys.stderr,
        )
        return 2
    required = int(size * 2.7) + 64 * 1024 ** 2
    free = shutil.disk_usage(target).free
    if free < required:
        print(
            f"Not enough free space in {target}: need about {required / 1024 ** 3:.2f} GiB, "
            f"have {free / 1024 ** 3:.2f} GiB",
            file=sys.stderr,
        )
        return 2

    workdir = Path(tempfile.mkdtemp(prefix="ghostbackup-large-", dir=str(target)))
    summary: Optional[dict[str, Any]] = None
    exit_code = 1
    try:
        summary = run_check(
            workdir,
            size,
            max_store_ratio=args.max_store_ratio,
            max_memory_mb=args.max_memory_mb,
        )
        exit_code = 0
    except Exception as exc:
        print(f"Large-file check failed: {exc}", file=sys.stderr)
        traceback.print_exc()
    finally:
        if args.keep:
            print(f"Kept working folder: {workdir}", flush=True)
        else:
            shutil.rmtree(workdir, ignore_errors=True)

    if summary is not None:
        if args.json_out:
            output_path = Path(args.json_out).expanduser()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
