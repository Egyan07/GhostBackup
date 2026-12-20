"""Build the Rust storage extension and copy it into the backend package."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "storage-engine" / "Cargo.toml"
TARGET = ROOT / "storage-engine" / "target" / "release"
BACKEND = ROOT / "backend"


def main() -> int:
    subprocess.run(
        ["cargo", "build", "--release", "--manifest-path", str(MANIFEST)],
        check=True,
    )
    if os.name == "nt":
        source = TARGET / "ghostbackup_storage.dll"
        dest = BACKEND / "ghostbackup_storage.pyd"
    elif sys.platform == "darwin":
        source = TARGET / "libghostbackup_storage.dylib"
        dest = BACKEND / "ghostbackup_storage.so"
    else:
        source = TARGET / "libghostbackup_storage.so"
        dest = BACKEND / "ghostbackup_storage.so"
    if not source.exists():
        print(f"Storage build output not found: {source}", file=sys.stderr)
        return 1
    shutil.copy2(source, dest)
    print(f"Built storage engine: {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
