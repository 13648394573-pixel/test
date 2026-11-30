#!/usr/bin/env python3
"""Verify sha256-manifest.csv against the files on disk.

Usage:
    python tools/verify_manifest.py [manifest_path] [root_dir]

Defaults to sha256-manifest.csv in the current directory.
Exit codes: 0 = all verified, 1 = verification failures found.
"""
from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    manifest_path = Path(sys.argv[1] if len(sys.argv) > 1 else "sha256-manifest.csv")
    root = Path(sys.argv[2] if len(sys.argv) > 2 else ".")
    if not manifest_path.is_file():
        print(f"manifest not found: {manifest_path}")
        return 1

    missing: list[str] = []
    mismatched: list[str] = []
    verified = 0
    with manifest_path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            relative = row["RelativePath"]
            path = root / relative
            if not path.is_file():
                missing.append(relative)
                continue
            actual = sha256_of(path)
            expected = row.get("RestoreSHA256") or row.get("BackupSHA256")
            if actual != expected:
                mismatched.append(relative)
            else:
                verified += 1

    print(f"verified: {verified}")
    if missing:
        print("MISSING:")
        for item in missing:
            print(f"  {item}")
    if mismatched:
        print("HASH MISMATCH:")
        for item in mismatched:
            print(f"  {item}")
    if missing or mismatched:
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
