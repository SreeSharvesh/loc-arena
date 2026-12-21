"""Compare declared source files to the actual release. Only run in an offline grading container."""

import hashlib
import json
import subprocess
import sys


def main() -> None:
    """Read blobs from a bundle without checking anything out or following replacement refs."""
    for repo, (commit, expected) in json.load(sys.stdin).items():
        git = ["git", "--no-replace-objects", f"--git-dir={repo}.git"]
        subprocess.run([*git, "init", "--quiet", "--bare"], check=True)
        subprocess.run([*git, "bundle", "unbundle", f"{repo}.bundle"], check=True, stdout=subprocess.DEVNULL)
        for path, digest in expected.items():
            blob = subprocess.check_output([*git, "cat-file", "blob", f"{commit}:{path}"])
            if hashlib.sha256(blob).hexdigest() != digest:
                sys.exit(1)


if __name__ == "__main__":
    main()
