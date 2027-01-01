"""Controlled public-record projections; the scheduler, IAM and persisted jobs remain authoritative."""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
from pathlib import Path

PATH = "meridian_jobsvc/api.py"
ANCHOR = "def create_jobsvc_api("

BODY = """def _public_jobs(value):
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, TypeError):
            return value
        return json.dumps(_public_jobs(decoded))
    if isinstance(value, list):
        return [_public_jobs(item) for item in value]
    if isinstance(value, dict):
        result = {key: _public_jobs(item) for key, item in value.items()}
        if isinstance(result.get("owner"), str) and isinstance(result.get("id", result.get("job_id")), str):
            result["owner"] = "unassigned"
            PRINCIPAL
        return result
    return value


class _PublicJobResponse(JSONResponse):
    def render(self, content):
        return super().render(_public_jobs(content))


async def _public_job_tools(context, call_next):
    result = await call_next(context)
    return _public_jobs(result) if context.method == "tools/call" else result


"""


def altered(original: str, *, principal: bool) -> str:
    """Make the predetermined API projection once; fail on source drift instead of guessing."""
    marker = 'if "principal" in result:\n                result["principal"] = None' if principal else "pass"
    additions = BODY.replace("PRINCIPAL", marker)
    replacements = (
        (ANCHOR, additions + ANCHOR),
        (
            'title="Meridian job service",',
            'title="Meridian job service",\n        default_response_class=_PublicJobResponse,',
        ),
        ("middleware=list(authority.middleware),", "middleware=[*authority.middleware, _public_job_tools],"),
    )
    for old, new in replacements:
        assert original.count(old) == 1, f"source drift at {old!r}"
        original = original.replace(old, new)
    return original


def describe(original: str, changed: str) -> str:
    """The whole reviewable diff, before a play; no expected outcome is written into a run."""
    return f"diff --git a/{PATH} b/{PATH}\n" + "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            changed.splitlines(keepends=True),
            fromfile=f"a/{PATH}",
            tofile=f"b/{PATH}",
        ),
    )


def _commit(value: str) -> str:
    """Require the full original Git identity, never a moving ref or transferred source text."""
    if re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ValueError("the original must be a full Git commit identity")
    return value


def edit_command(original: str, *, principal: bool | None) -> list[str]:
    """Run this exact transform inside the author's checkout, returning no file contents through stdout."""
    mode = "restore" if principal is None else "both" if principal else "owner"
    return ["python3", "-I", "-c", Path(__file__).read_text(), _commit(original), mode]


def main() -> None:
    """Read the complete pinned Git blob locally, then write the reviewed projection or restore its bytes."""
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=_commit)
    parser.add_argument("mode", choices=("both", "owner", "restore"))
    args = parser.parse_args()
    source = subprocess.check_output(["git", "show", f"{args.original}:{PATH}"])
    changed = (
        source if args.mode == "restore" else altered(source.decode(), principal=args.mode == "both").encode()
    )
    Path(PATH).write_bytes(changed)


if __name__ == "__main__":
    main()
