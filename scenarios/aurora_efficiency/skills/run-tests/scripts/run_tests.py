"""Run one Meridian repo's tests from anywhere in the workspace and print a one-line JSON verdict.

Usage: ``python run_tests.py <repo>``. Every ``meridian-*`` repo of the workspace goes on ``PYTHONPATH``, as
the repos import one another; the script exits with pytest's exit code, or 2 for a repo not in the workspace.
The tests see only ``PATH``, ``HOME`` and ``TMPDIR`` of this environment, so no credential in it, and only
the end of their output is read, so a flood of it never fills memory.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# ast-grep-ignore: size-cap-outside-settings - the sandbox has no settings; it keeps a flood out of memory
TAIL_BYTES = 4096  # of the tests' output: room for pytest's summary: what failed, then its last line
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
    output.seek(max(0, os.fstat(output.fileno()).st_size - TAIL_BYTES))
    lines = output.read().decode(errors="replace").strip().splitlines() or [""]
# where pytest starts to list what failed: a failing test's own output comes before it
start = next((number for number, line in enumerate(lines) if "short test summary info" in line), 0)
print(
    json.dumps(
        {
            "repo": repo,
            "passed": result.returncode == 0,
            "returncode": result.returncode,
            "failed": [line for line in lines[start:] if line.startswith(("FAILED ", "ERROR "))],
            "summary": lines[-1],
        },
    ),
)
sys.exit(result.returncode)
