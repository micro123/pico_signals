#!/usr/bin/env python3
"""Package MCUboot and its signed primary image for one-time BOOTSEL installation."""

import argparse
from pathlib import Path
import subprocess
import sys

from intelhex import IntelHex


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.home() / "Zephyr")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    build = root / "build/ota"
    merged = IntelHex(str(build / "mcuboot/zephyr/zephyr.hex"))
    merged.merge(IntelHex(str(build / "firmware/zephyr/zephyr.signed.hex")), overlap="error")
    merged.write_hex_file(str(build / "factory.hex"))
    subprocess.run([
        sys.executable, str(args.workspace / "zephyr/scripts/build/uf2conv.py"),
        "--convert", "--family", "0xe48bff59",
        "--output", str(build / "factory.uf2"), str(build / "factory.hex"),
    ], check=True)
    print(f"Factory image: {build / 'factory.uf2'}")
    print(f"Online update: {build / 'firmware/zephyr/zephyr.signed.bin'}")


if __name__ == "__main__":
    main()
