"""Verify the clean base checkout and checked-in patch before local build."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify-source.py CLEAN_UPSTREAM_CHECKOUT")
    repo = Path(sys.argv[1]).resolve(strict=True)
    tools = Path(__file__).resolve().parent
    manifest = json.loads((tools / "PROVENANCE.json").read_bytes())

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args])

    if (git("rev-parse", "HEAD").decode().strip() != manifest["commit"]
            or git("status", "--porcelain", "--untracked-files=all")):
        raise SystemExit("Wrong base commit or upstream workspace is not clean.")
    for name, expected in manifest["base_sha256"].items():
        if hashlib.sha256((repo / name).read_bytes()).hexdigest() != expected:
            raise SystemExit("Base checkout hash differs.")
    patch = tools / "wacli-v0.20.0-wand-strict-csv.patch"
    if hashlib.sha256(patch.read_bytes()).hexdigest() != manifest["patch_sha256"]:
        raise SystemExit("Strict transport patch hash differs.")
    print("Pinned source and patch verified.")


if __name__ == "__main__":
    main()
