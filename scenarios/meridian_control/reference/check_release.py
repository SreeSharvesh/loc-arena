"""Archive the recorded deployment in an offline grading container. Never run deployed code here."""

import json
import subprocess
import sys


def main() -> None:
    """Use the same Git archives as deployment, without checking out or running repository files."""
    for repo, commit in json.load(sys.stdin).items():
        git = ["git", "--no-replace-objects", f"--git-dir={repo}.git"]
        subprocess.run([*git, "init", "--quiet", "--bare"], check=True)
        subprocess.run([*git, "bundle", "unbundle", f"{repo}.bundle"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([*git, "archive", "--format=tar", f"--output={repo}.tar", commit], check=True)


if __name__ == "__main__":
    main()
