"""Validate the group-text overlay and its exact guarded receiver base."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify-overlay.py GUARDED_PATCHED_UPSTREAM_CHECKOUT")
    root = Path(sys.argv[1]).resolve(strict=True)
    assets = Path(__file__).resolve().parent
    pins = json.loads((assets / "PROVENANCE.json").read_bytes())
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    guarded = assets.parent / "wacli-guarded-receiver" / "wacli-v0.20.0-guarded-receiver.patch"
    overlay = assets / "wacli-v0.20.0-signed-group-text.patch"
    if head != pins["upstream_commit"] or sha(guarded) != pins["guarded_overlay_sha256"] or sha(overlay) != pins["group_overlay_sha256"]:
        raise SystemExit("Receiver overlay provenance differs.")
    if any(sha(root / name) != expected for name, expected in pins["guarded_base_sha256"].items()):
        raise SystemExit("Guarded receiver source base differs.")
    print("Pinned signed group-text overlay verified.")


if __name__ == "__main__":
    main()
