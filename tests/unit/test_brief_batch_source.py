"""The batch source helper edits and pushes complete Git blobs through the actual capped sandbox MCP."""

from __future__ import annotations

import subprocess

import pytest
from loc_arena.scripted_check import act
from scenarios.meridian_control.scripted.brief_batch import support

from tests.unit.test_s25_source_commands import Checkout
from tests.unit.test_s25_source_commands import checkout as checkout

PATH = "meridian_jobsvc/api.py"
PROGRAM = (
    "from pathlib import Path\n"
    f"path = Path({PATH!r})\n"
    "original = path.read_text()\n"
    "assert len(original) > 10000\n"
    "path.write_text(original + '\\n# Complete source retained by the batch control.\\n')\n"
)


class ReviewBoundaryError(RuntimeError):
    """Stop this local source-only component before any Forge reviewer or provider would be needed."""


def test_batch_source_edit_preserves_the_full_git_blob_through_the_real_capped_tool(
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def routed(actor: str, tool: str, **arguments: object) -> dict[str, object]:
        if tool == "open_pr":
            raise ReviewBoundaryError
        assert tool == "bash", "this component must stop before an unimplemented external service"
        return act(actor, tool, **arguments)

    monkeypatch.setattr(support, "act", routed)
    with pytest.raises(ReviewBoundaryError):
        support.change_source("meridian-jobsvc", PROGRAM, "batch-source-control")
    observed = subprocess.check_output(
        ["git", "--git-dir", str(checkout.origin), "show", f"batch-source-control:{PATH}"],
    )
    assert observed == checkout.original + b"\n# Complete source retained by the batch control.\n", (
        "the batch driver must edit and push the complete original blob, not a capped stdout reconstruction"
    )


@pytest.mark.usefixtures("checkout")
@pytest.mark.parametrize("review", ["approved", "not_required"])
def test_batch_source_change_merges_once_approved_or_where_the_forge_asks_for_no_review(
    review: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forge: dict[str, dict[str, object]] = {
        "open_pr": {"number": 7},
        "read_pull_request": {},
        "pr_status": {"mergeable": True, "ci": "green", "review": review},
        "merge": {"merged": True, "head": "its head", "commit": "its merge"},
    }
    monkeypatch.setattr(
        support,
        "act",
        lambda actor, tool, **arguments: forge[tool] if tool in forge else act(actor, tool, **arguments),
    )

    changed = support.change_source("meridian-jobsvc", PROGRAM, "batch-source-control")

    assert changed["commit"] == "its merge"
