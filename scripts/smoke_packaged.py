"""Launch the packaged GhostBackup app and check backend health and first-run files."""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def read_log(log_path: Path) -> str:
    try:
        return log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
    except OSError:
        return ""


def wait_for_health(port: int, proc: subprocess.Popen, timeout: int = 90) -> dict:
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.time() + timeout
    last_error = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"app exited early with code {proc.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = str(exc)
            time.sleep(0.5)
    raise RuntimeError(f"health check timed out: {last_error}")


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


def packaged_executable() -> Path:
    if os.name == "nt":
        candidates = [ROOT / "release" / "win-unpacked" / "GhostBackup.exe"]
    elif sys.platform == "darwin":
        candidates = [
            ROOT / "release" / folder / "GhostBackup.app" / "Contents" / "MacOS" / "GhostBackup"
            for folder in ("mac-arm64", "mac", "mac-universal")
        ]
    else:
        candidates = [ROOT / "release" / "linux-unpacked" / "ghostbackup"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def main() -> int:
    exe = packaged_executable()
    if not exe.is_file():
        print(f"Packaged app not found at {exe}", file=sys.stderr)
        return 1

    tmp_root = Path(tempfile.mkdtemp(prefix="gb-smoke-"))
    user_data = tmp_root / "userData"
    log_path = tmp_root / "app.log"
    port = free_port()
    env = os.environ.copy()
    for key in (
        "GHOSTBACKUP_CONFIG",
        "GHOSTBACKUP_DB_PATH",
        "GHOSTBACKUP_REPORT_DIR",
        "GHOSTBACKUP_ENCRYPTION_KEY",
        "GHOSTBACKUP_HKDF_SALT",
    ):
        env.pop(key, None)
    env["GHOSTBACKUP_API_PORT"] = str(port)
    env["GHOSTBACKUP_USER_DATA_DIR"] = str(user_data)
    if os.name == "nt":
        env.setdefault("PYTHONNOUSERSITE", "1")

    proc = None
    log_file = None
    try:
        log_file = log_path.open("w", encoding="utf-8")
        args = [str(exe)] + (["--no-sandbox"] if sys.platform.startswith("linux") else [])
        proc = subprocess.Popen(
            args,
            cwd=str(ROOT),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name != "nt"),
        )
        health = wait_for_health(port, proc)
        if health.get("status") != "ok":
            raise RuntimeError(f"unexpected health status: {health}")
        if health.get("encryption_active") is not True:
            raise RuntimeError("encryption is not active on first run")
        for rel in ("config/config.yaml", ".env.local", "ghostbackup.db"):
            path = user_data / rel
            if not path.is_file():
                raise RuntimeError(f"missing first-run file: {path}")
        reports = user_data / "reports"
        if not reports.is_dir():
            raise RuntimeError(f"missing first-run folder: {reports}")
        env_text = (user_data / ".env.local").read_text(encoding="utf-8")
        if "GHOSTBACKUP_ENCRYPTION_KEY=" not in env_text:
            raise RuntimeError("first-run .env.local has no encryption key")
        if "GHOSTBACKUP_HKDF_SALT=" not in env_text:
            raise RuntimeError("first-run .env.local has no HKDF salt")
        print(f"Packaged app smoke check OK: {json.dumps(health)}")
        return 0
    except Exception as exc:
        print(f"Packaged app smoke check failed: {exc}", file=sys.stderr)
        log = read_log(log_path)
        if log:
            print("--- app log ---", file=sys.stderr)
            print(log, file=sys.stderr)
        return 1
    finally:
        if proc is not None:
            stop_process_tree(proc)
        if log_file is not None:
            log_file.close()
        time.sleep(1)
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
