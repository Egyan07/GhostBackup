"""Copy a standalone Python runtime and backend packages for the Windows installer."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "build" / "python"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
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


def main() -> int:
    base = Path(sys.base_prefix).resolve()
    exe_name = "python.exe" if os.name == "nt" else "python3"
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
