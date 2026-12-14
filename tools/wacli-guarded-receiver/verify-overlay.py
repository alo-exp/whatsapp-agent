"""Verify the guarded receiver overlay against precisely pinned base bytes."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify-overlay.py STRICT_PATCHED_UPSTREAM_CHECKOUT")
    root = Path(sys.argv[1]).resolve(strict=True)
    assets = Path(__file__).resolve().parent
    manifest = json.loads((assets / "PROVENANCE.json").read_bytes())
    upstream = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    if upstream != manifest["upstream_commit"]:
        raise SystemExit("Wrong upstream source commit.")
    strict = assets.parent / "wacli-strict-csv" / "wacli-v0.20.0-wand-strict-csv.patch"
    overlay = assets / "wacli-v0.20.0-guarded-receiver.patch"
    if sha(strict) != manifest["strict_patch_sha256"] or sha(overlay) != manifest["overlay_sha256"]:
        raise SystemExit("Strict patch or receiver overlay hash differs.")
    for rel, expected in manifest["strict_base_sha256"].items():
        if sha(root / rel) != expected:
            raise SystemExit("Guarded receiver source base differs.")
    print("Pinned guarded receiver overlay verified.")


if __name__ == "__main__":
    main()
