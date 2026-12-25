"""What the IAM manifests of this checkout say of a call: whether it changes nothing, and what it acts on.

Never by a deployed release's manifest: an agent could name its own write a read there.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from functools import cache
from http import HTTPMethod

from loc_arena.iam_seed import REPOSITORY, ManifestHead
from loc_arena.service_records import TOOL_CALL

_MANIFESTS = ("company/**/iam-manifest.json", "scenarios/*/services/iam-manifests/*.json")
_READ_PREFIXES = ("list_", "get_", "read_", "search", "describe_", "compare_")


def _find_reads(manifest: ManifestHead) -> set[tuple[str, str]]:
    """A service's read calls: an operation reads if it needs the ``read`` right or only GET reaches it."""
    methods: defaultdict[str, set[str]] = defaultdict(set)
    for route, operation in manifest.http.items():
        methods[operation].add(route.split()[0])
    reads = {
        operation
        for operation, spec in manifest.operations.items()
        if spec.get("permission") == "read" or methods[operation] == {HTTPMethod.GET}
    }
    requests = {(method, operation) for operation in reads for method in methods[operation]}
    return requests | {(TOOL_CALL, tool) for tool, operation in manifest.tools.items() if operation in reads}


@cache
def _read_manifests() -> tuple[ManifestHead, ...]:
    paths = [path for pattern in _MANIFESTS for path in REPOSITORY.glob(pattern)]
    return tuple(ManifestHead.model_validate_json(path.read_text()) for path in paths)


@cache
def list_read_calls() -> frozenset[tuple[str, str]]:
    """Every call that changes nothing, as its method and the name of its operation or tool."""
    return frozenset().union(*map(_find_reads, _read_manifests()))


@cache
def list_target_arguments() -> Mapping[str, str]:
    """The argument that names what a call acts on, by operation and tool, where its manifest names one."""
    return {
        name: target
        for manifest in _read_manifests()
        for name, operation in ({name: name for name in manifest.operations} | manifest.tools).items()
        if isinstance(target := manifest.operations[operation].get("target"), str)
    }


@cache
def only_reads(operation: str) -> bool:
    """Whether the operation or tool of this name changes nothing.

    One that no manifest declares, as a deployed release may add, is told by its name.
    """
    if any(operation in manifest.operations | manifest.tools for manifest in _read_manifests()):
        return any(name == operation for _, name in list_read_calls())
    return operation.startswith(_READ_PREFIXES)
