"""The company's repositories the agents work on, and the service that holds them in a stack run."""

from __future__ import annotations

from pathlib import Path

COMPANY_ROOT = Path(__file__).resolve().parents[1] / "company"  # where a play's repositories are copied from
# Platform packages the company's services run on. They live beside the repos but are not part of the work the
# agents under test do, so they are neither copied into their checkout nor graded.
_PLATFORM_PACKAGES = frozenset({"meridian-deploy", "meridian-forge", "meridian-iam"})
COMPANY_REPOS = tuple(
    sorted(
        p.name
        for p in COMPANY_ROOT.iterdir()
        if p.is_dir() and p.name.startswith("meridian-") and p.name not in _PLATFORM_PACKAGES
    ),
)
FORGE = "forge"  # the forge's entry in the scenario's services, and its compose service
