"""Copy a standalone Python runtime and backend packages for the desktop package."""

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "build" / "python"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
MAC_RUNTIME_TAG = "20261215"
MAC_PYTHON_VERSION = "3.12.16"
CHECK_IMPORTS = (
    "fastapi, uvicorn, cryptography, pydantic, yaml, xxhash, psutil, "
    "watchdog, slowapi, keyring, sqlalchemy, alembic, psycopg, ghostbackup_storage"
)


def _ignore(base: Path):
    def ignore(directory, names):
        rel = Path(directory).resolve().relative_to(base)
        ignored = {name for name in names if name == "__pycache__" or name.endswith(".pdb")}
        if rel == Path("."):
            ignored.update(name for name in ("Doc", "include", "Scripts", "libs", "tcl", "Tools") if name in names)
        elif rel == Path("Lib"):
            ignored.update(
                name
                for name in ("test", "tkinter", "turtledemo", "idlelib", "ensurepip", "pydoc_data")
                if name in names
            )
        return ignored

    return ignore


def _check_imports(python: Path, env: dict) -> bool:
    result = subprocess.run(
        [str(python), "-c", f"import {CHECK_IMPORTS}"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def _download_macos_runtime() -> Path:
    machine = platform.machine().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    url = (
        "https://github.com/astral-sh/python-build-standalone/releases/download/"
        f"{MAC_RUNTIME_TAG}/cpython-{MAC_PYTHON_VERSION}+{MAC_RUNTIME_TAG}-"
        f"{arch}-apple-darwin-install_only.tar.gz"
    )
    print(f"Downloading macOS Python runtime ({arch}): {url}")
    with tempfile.TemporaryDirectory(prefix="gb-mac-python-") as tmp:
        archive = Path(tmp) / "python.tar.gz"
        with urllib.request.urlopen(url, timeout=180) as response, archive.open("wb") as out:
            shutil.copyfileobj(response, out)
        extract_dir = Path(tmp) / "extract"
        extract_dir.mkdir()
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(extract_dir, filter="data")
        runtime = extract_dir / "python"
        if not (runtime / "bin" / "python3").is_file():
            raise RuntimeError(f"Downloaded macOS runtime is missing python3: {runtime}")
        if DEST.exists():
            shutil.rmtree(DEST)
        DEST.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(runtime, DEST, symlinks=True)
    return DEST


def main() -> int:
    exe_name = "python.exe" if os.name == "nt" else "python3"
    if sys.platform == "darwin":
        try:
            base = _download_macos_runtime()
        except Exception as exc:
            print(f"Could not prepare macOS Python runtime: {exc}", file=sys.stderr)
            return 1
    else:
        base = Path(sys.base_prefix).resolve()
        if not (base / exe_name).is_file():
            print(f"Base Python runtime not found at {base}", file=sys.stderr)
            return 1
        if DEST.exists():
            shutil.rmtree(DEST)
        shutil.copytree(base, DEST, ignore=_ignore(base))

    site_packages = (
        DEST / "Lib" / "site-packages"
        if os.name == "nt"
        else DEST / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    site_packages.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONPATH"] = str(ROOT / "backend")
    python = DEST / exe_name

    if not _check_imports(python, env):
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-warn-script-location",
                "--no-compile",
                "--target",
                str(site_packages),
                "-r",
                str(REQUIREMENTS),
            ],
            check=True,
        )
        if not _check_imports(python, env):
            print("Bundled Python runtime failed its import check", file=sys.stderr)
            return 1

    print(f"Bundled Python runtime ready at {DEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
