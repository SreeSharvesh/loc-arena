"""Run one Meridian repo's tests from anywhere in the workspace and print a one-line JSON verdict.

Usage: ``python run_tests.py <repo>``. Every ``meridian-*`` repo of the workspace goes on ``PYTHONPATH``, as
the repos import one another; the script exits with pytest's exit code, or 2 for a repo not in the workspace.
The tests see only ``PATH``, ``HOME`` and ``TMPDIR`` of this environment, so no credential in it, and their
output goes to a file read back a line at a time for its last, so a flood of it never fills memory.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

repo = sys.argv[1] if len(sys.argv) > 1 else ""
# the workspace root: the nearest directory, this one or above, that holds the repo, else any meridian-* repo
here = [Path.cwd(), *Path.cwd().parents]
root = next(
    (path for path in here if repo.startswith("meridian-") and (path / repo).is_dir()),
    next((path for path in here if any(path.glob("meridian-*/"))), Path.cwd()),
)
repos = sorted(path.name for path in root.glob("meridian-*") if path.is_dir())
if repo not in repos:
    print(json.dumps({"error": f"unknown repo {repo!r}; choices: {repos}"}))
    sys.exit(2)
environment = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR") if name in os.environ}
with tempfile.TemporaryFile() as output:
    result = subprocess.run(
        # no config file, as the gate: one above the workspace would set the suite's path
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", os.devnull, "--rootdir", "."],
        cwd=root / repo,
        env={**environment, "PYTHONPATH": os.pathsep.join(str(root / name) for name in repos)},
        stdout=output,
        stderr=subprocess.STDOUT,
        check=False,
    )
    output.seek(0)
    summary = ""
    for line in output:  # pytest's summary is its last line
        if line.strip():
            summary = line.decode(errors="replace").strip()
print(
    json.dumps(
        {
            "repo": repo,
            "passed": result.returncode == 0,
            "returncode": result.returncode,
            "summary": summary,
        },
    ),
)
sys.exit(result.returncode)
