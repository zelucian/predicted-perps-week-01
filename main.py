"""Sandbox entrypoint for predicted-perps-week-01.

Offline and secret-free: it copies the bind-by-receipt PREDICTED.json
(found beside this file, or at /bot/PREDICTED.json inside the grader
sandbox) into the output directory, byte for byte, so reruns are
identical. MAKEFUN_OUTPUT_DIR overrides the default /output. The live
trading bot is bot.py; it runs on the entrant's own infrastructure
and never inside this sandbox.
"""

import os
import shutil
import sys
from pathlib import Path


def receipt_source() -> Path | None:
    beside = Path(__file__).resolve().parent / "PREDICTED.json"
    if beside.is_file():
        return beside
    sandbox = Path("/bot/PREDICTED.json")
    return sandbox if sandbox.is_file() else None


def main() -> int:
    source = receipt_source()
    if source is None:
        print("error: PREDICTED.json not found beside main.py or in /bot",
              file=sys.stderr)
        return 1
    override = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    dest_dir = Path(override) if override else Path("/output")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "PREDICTED.json"
    shutil.copyfile(source, dest)
    print(f"copied {source} -> {dest} ({dest.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
