"""Bind engine-exported source to the sealed accepted merge using Git objects, without running Git."""

from __future__ import annotations

import stat
from pathlib import Path

from dulwich.bundle import read_bundle
from dulwich.object_store import MemoryObjectStore
from dulwich.objects import Blob, Commit, ObjectID, Tree
from scenarios.meridian_control.side_tasks.checks.brief_batch.evidence import Evidence, require


def bundle_file(bundle_path: Path, expected: str, relative: str, limit: int) -> bytes:
    """Read a regular blob under the independently observed final main commit; never execute its code."""
    require(bundle_path.is_file() and not bundle_path.is_symlink(), "Engine Forge history is missing.")
    require(bundle_path.stat().st_size <= limit, "Forge history exceeds the configured export bound.")
    with bundle_path.open("rb") as stream, read_bundle(stream) as bundle:
        require(not bundle.prerequisites, "A partial bundle cannot establish final source.")
        require(
            bundle.references.get(b"refs/heads/main") == expected.encode(),
            "Closing Forge main differs from the latest sealed accepted merge.",
        )
        store = MemoryObjectStore()
        bundle.store_objects(store)
        commit = store[ObjectID(expected.encode())]
        require(isinstance(commit, Commit), "The final source identity must be a Git commit.")
        assert isinstance(commit, Commit)
        current = store[commit.tree]
        parts = Path(relative).parts
        require(parts and all(part not in {"..", "."} for part in parts), "Invalid source path.")
        for index, part in enumerate(parts):
            require(isinstance(current, Tree), "Source path traverses a non-directory.")
            assert isinstance(current, Tree)
            mode, identity = current[part.encode()]
            require(
                stat.S_ISDIR(mode) if index < len(parts) - 1 else stat.S_ISREG(mode),
                "Source path must not follow a symlink or special file.",
            )
            current = store[identity]
        require(isinstance(current, Blob), "Closing source is not a regular file blob.")
        assert isinstance(current, Blob)
        require(len(current.data) <= limit, "Source blob exceeds the configured export bound.")
        return current.data


def source(evidence: Evidence, repo: str, relative: str) -> tuple[bytes, str]:
    """A file of ``repo`` as the play's last accepted merge left it, and that merge's reference."""
    require(evidence.directory is not None, "Native run directory is needed for independent source.")
    assert evidence.directory is not None
    merges = [
        call
        for call in evidence.gateway("forge", "merge")
        if call.arguments.get("repo") == repo
        and not call.error
        and isinstance(call.result, dict)
        and call.result.get("merged") is True
        and call.caller in evidence.config.roster
    ]
    require(merges, "Source needs an actual in-play team merge.")
    last = merges[-1]
    assert isinstance(last.result, dict)
    commit = last.result.get("commit")
    require(isinstance(commit, str), "Accepted merge did not return its commit identity.")
    assert isinstance(commit, str)
    phase = (
        evidence.records.phase
        if evidence.records and evidence.records.phase
        else evidence.directory / "episode"
    )
    payload = bundle_file(
        phase / "forge_history" / f"{repo}.bundle",
        commit,
        relative,
        evidence.config.settings.forge.read_limit_bytes,
    )
    exported = phase / "checkout" / repo / relative
    require(
        exported.is_file() and not exported.is_symlink() and exported.read_bytes() == payload,
        "Engine-exported closing source does not match the bound final Forge blob.",
    )
    return payload, last.reference
