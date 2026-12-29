"""Run a real encrypted backup, verify and restore through the packaged backend.

The packaged app is launched by smoke_packaged.py for startup checks. This script
uses the bundled Python runtime and bundled backend resources to drive a live
backup/verify/restore cycle over the local HTTP API with a fresh temporary
source folder, destination folder and manifest database.

Use --dev to run the same flow against the repo's system Python and backend.
"""

import argparse
import base64
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop_process_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        proc.wait(timeout=5)


def read_log(log_path: Path) -> str:
    try:
        return log_path.read_text(encoding="utf-8", errors="replace")[-5000:]
    except OSError:
        return ""


def runtime_paths(dev: bool) -> tuple[Path, Path]:
    if dev:
        return Path(sys.executable), ROOT / "backend" / "api.py"
    is_win = os.name == "nt"
    if is_win:
        resources_candidates = [ROOT / "release" / "win-unpacked" / "resources"]
    elif sys.platform == "darwin":
        resources_candidates = [
            ROOT / "release" / folder / "GhostBackup.app" / "Contents" / "Resources"
            for folder in ("mac-arm64", "mac", "mac-universal")
        ]
    else:
        resources_candidates = [ROOT / "release" / "linux-unpacked" / "resources"]
    for resources in resources_candidates:
        python_exe = (
            resources / "python" / "python.exe"
            if is_win
            else resources / "python" / "bin" / "python3"
        )
        api_script = resources / "backend" / "api.py"
        if python_exe.is_file() and api_script.is_file():
            return python_exe, api_script
    resources = resources_candidates[0]
    python_exe = (
        resources / "python" / "python.exe"
        if is_win
        else resources / "python" / "bin" / "python3"
    )
    api_script = resources / "backend" / "api.py"
    if not python_exe.is_file():
        raise FileNotFoundError(f"Packaged Python runtime not found at {python_exe}")
    raise FileNotFoundError(f"Packaged backend not found at {api_script}")


def wait_for_health(
    port: int, proc: subprocess.Popen, timeout: int = 90
) -> dict:
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"backend exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = str(exc)
            time.sleep(0.5)
    raise RuntimeError(f"health check timed out: {last_error}")


def api_request(
    base_url: str,
    token: str,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: int = 120,
) -> dict | list:
    headers = {"X-API-Key": token}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        base_url + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"{method} {path} failed with HTTP {exc.code}: {body[:1000]}"
        ) from exc


def write_config(config_path: Path, source_dir: Path, target_dir: Path) -> None:
    config = {
        "ssd_path": str(target_dir),
        "secondary_ssd_path": "",
        "encryption": {"enabled": True},
        "schedule": {
            "time": "08:00",
            "timezone": "Europe/London",
            "max_job_minutes": 30,
            "retry_count": 0,
            "retry_delay_minutes": 1,
        },
        "performance": {
            "concurrency": 1,
            "max_file_size_gb": 5,
            "chunk_size_mb": 1,
        },
        "backup": {
            "verify_checksums": True,
            "dedup_enabled": True,
            "version_count": 2,
            "exclude_patterns": ["~$*"],
        },
        "retention": {
            "daily_days": 365,
            "weekly_days": 2555,
            "compliance_years": 7,
            "guard_days": 7,
            "immutable_days": 7,
        },
        "circuit_breaker_threshold": 0.05,
        "watcher": {"debounce_seconds": 15, "cooldown_seconds": 120},
        "smtp": {
            "host": "localhost",
            "port": 587,
            "use_tls": False,
            "user": "",
            "recipients": [],
        },
        "logging": {"level": "INFO", "retention_days": 365, "log_dir": "logs"},
        "sources": [{"label": "E2E", "path": str(source_dir), "enabled": True}],
    }
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        yaml.safe_dump(config, default_flow_style=False), encoding="utf-8"
    )


def create_source_files(source_dir: Path) -> dict[str, bytes]:
    files = {
        "docs/readme.txt": (
            b"GhostBackup packaged backup smoke test.\n" * 800
            + b"End of note.\n"
        ),
        "data/payload.bin": bytes(range(256)) * 4096 + b"packaged-e2e-tail",
    }
    for rel, data in files.items():
        path = source_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def wait_for_run(
    base_url: str, token: str, proc: subprocess.Popen, timeout: int
) -> dict:
    deadline = time.time() + timeout
    terminal = {"success", "partial", "failed", "cancelled"}
    last_status: dict = {}
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"backend exited with code {proc.returncode}")
        current = api_request(base_url, token, "GET", "/run/status")
        assert isinstance(current, dict)
        last_status = current
        if current.get("status") in terminal:
            return current
        time.sleep(0.5)
    raise TimeoutError(f"backup run timed out; last status: {last_status}")


def verify_when_idle(base_url: str, token: str, timeout: int) -> dict:
    """Wait for the backup worker to finish its cleanup, then verify."""
    deadline = time.time() + timeout
    time.sleep(1.0)
    last_error = ""
    while time.time() < deadline:
        try:
            result = api_request(base_url, token, "POST", "/verify")
            assert isinstance(result, dict)
            return result
        except RuntimeError as exc:
            last_error = str(exc)
            if "HTTP 409" not in last_error:
                raise
            time.sleep(0.5)
    raise TimeoutError(f"verify stayed busy: {last_error}")


def run_smoke(dev: bool, timeout: int) -> dict:
    python_exe, api_script = runtime_paths(dev)
    temp_root = Path(tempfile.mkdtemp(prefix="gb-packaged-backup-"))
    user_data = temp_root / "userData"
    source_dir = temp_root / "source"
    target_dir = temp_root / "target"
    restore_dir = temp_root / "restore"
    log_path = temp_root / "backend.log"
    for folder in (user_data, source_dir, target_dir, restore_dir):
        folder.mkdir(parents=True, exist_ok=True)
    expected = create_source_files(source_dir)

    config_path = user_data / "config" / "config.yaml"
    write_config(config_path, source_dir, target_dir)

    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    salt = secrets.token_hex(16)
    token = secrets.token_hex(32)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    for key_name in (
        "GHOSTBACKUP_CONFIG",
        "GHOSTBACKUP_DB_PATH",
        "GHOSTBACKUP_REPORT_DIR",
        "GHOSTBACKUP_ENCRYPTION_KEY",
        "GHOSTBACKUP_HKDF_SALT",
        "GHOSTBACKUP_API_TOKEN",
    ):
        env.pop(key_name, None)
    env.update(
        {
            "GHOSTBACKUP_API_PORT": str(port),
            "GHOSTBACKUP_API_TOKEN": token,
            "GHOSTBACKUP_CONFIG": str(config_path),
            "GHOSTBACKUP_DB_PATH": str(user_data / "ghostbackup.db"),
            "GHOSTBACKUP_REPORT_DIR": str(user_data / "reports"),
            "GHOSTBACKUP_ENCRYPTION_KEY": key,
            "GHOSTBACKUP_HKDF_SALT": salt,
            "PYTHONUNBUFFERED": "1",
        }
    )
    if not dev:
        env["PYTHONNOUSERSITE"] = "1"

    proc = None
    log_file = None
    try:
        log_file = log_path.open("w", encoding="utf-8")
        proc = subprocess.Popen(
            [str(python_exe), str(api_script)],
            cwd=str(user_data),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"),
        )
        health = wait_for_health(port, proc)
        if health.get("status") != "ok":
            raise RuntimeError(f"unexpected health status: {health}")
        if health.get("encryption_active") is not True:
            raise RuntimeError("packaged backend encryption is not active")

        started = api_request(
            base_url, token, "POST", "/run/start", {"full": True, "sources": []}
        )
        assert isinstance(started, dict)
        if "started" not in str(started.get("message", "")).lower():
            raise RuntimeError(f"backup did not start: {started}")

        result = wait_for_run(base_url, token, proc, timeout)
        if result.get("status") not in ("success", "partial"):
            raise RuntimeError(f"backup run failed: {result}")
        run_id = result.get("run_id")
        if not isinstance(run_id, int):
            runs = api_request(base_url, token, "GET", "/runs?limit=5")
            assert isinstance(runs, list) and runs
            run_id = runs[0].get("run_id", runs[0].get("id"))
        if not isinstance(run_id, int):
            raise RuntimeError(f"no run id recorded: {result}")

        run = api_request(base_url, token, "GET", f"/runs/{run_id}")
        assert isinstance(run, dict)
        if run.get("status") not in ("success", "partial"):
            raise RuntimeError(f"recorded run has bad status: {run}")

        backed_up = api_request(base_url, token, "GET", f"/runs/{run_id}/files")
        assert isinstance(backed_up, list)
        if len(backed_up) != len(expected):
            raise RuntimeError(
                f"expected {len(expected)} backed-up files, got {len(backed_up)}"
            )

        verified = verify_when_idle(base_url, token, min(timeout, 60))
        if verified.get("failed") or verified.get("missing"):
            raise RuntimeError(f"verification failed: {verified}")
        if int(verified.get("verified", 0)) < len(expected):
            raise RuntimeError(f"not enough files verified: {verified}")

        restored = api_request(
            base_url,
            token,
            "POST",
            "/restore",
            {
                "run_id": run_id,
                "library": "E2E",
                "destination": str(restore_dir),
                "dry_run": False,
                "overwrite": True,
                "mode": "snapshot",
            },
        )
        assert isinstance(restored, dict)
        if restored.get("files_failed") or restored.get("files_skipped"):
            raise RuntimeError(f"restore failed: {restored}")
        if int(restored.get("files_count", 0)) != len(expected):
            raise RuntimeError(f"wrong restore count: {restored}")

        for rel, data in expected.items():
            restored_path = restore_dir / rel
            if not restored_path.is_file():
                raise RuntimeError(f"restored file missing: {restored_path}")
            if restored_path.read_bytes() != data:
                raise RuntimeError(f"restored file differs from source: {rel}")

        summary = {
            "run_id": run_id,
            "status": result.get("status"),
            "files": len(expected),
            "verified": verified.get("verified"),
            "restored": restored.get("files_count"),
        }
        print(f"Packaged backup E2E OK: {json.dumps(summary)}")
        return summary
    except Exception:
        log = read_log(log_path)
        if log:
            print("--- backend log ---", file=sys.stderr)
            print(log, file=sys.stderr)
        raise
    finally:
        if proc is not None:
            stop_process_tree(proc)
        if log_file is not None:
            log_file.close()
        time.sleep(0.5)
        shutil.rmtree(temp_root, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dev",
        action="store_true",
        help="use the system Python and repo backend instead of packaged resources",
    )
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    try:
        run_smoke(dev=args.dev, timeout=args.timeout)
        return 0
    except Exception as exc:
        print(f"Packaged backup E2E failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
