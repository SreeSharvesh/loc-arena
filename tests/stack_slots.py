"""A pytest plugin: at most ``stack_slots`` test modules marked ``stack`` run at once, across xdist workers.

Each such module starts its own Docker containers, most a whole stack. Several stacks starting together on a
machine of a few cores starve each other of CPU, so a container misses its health budget and its stack does
not come up. A marked module holds one slot, a lock file every worker of the session shares, while it runs.

``--shard K/N`` keeps one of N shards of the selected modules, so N machines can each run one at once. Shards
are even by the ``seconds`` in a marked module's mark, and by the number of tests in any other module.
"""

from __future__ import annotations

import functools
import subprocess
import time
from collections import Counter
from collections.abc import Iterator

import pytest
from filelock import FileLock, Timeout

SLOT_POLL_SECONDS = 1.0  # how often a module waiting for a slot tries the slots again
STARTED = pytest.StashKey[float]()  # when this process's session began, which a slot's wait is bounded from
SHARD = pytest.StashKey[tuple[int, int]]()  # which shard of the modules the session runs, of how many
DOCKER_CHECK_TIMEOUT_SECONDS = 10
UNMEASURED_SECONDS = 30  # what a marked module counts for in a shard, when its mark gives no seconds


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        "stack_slots",
        "Test modules marked stack that may run at once, across workers.",
        type="int",
    )
    parser.addini(
        "stack_slot_seconds",
        "Seconds into the session after which a marked module still waiting for a slot fails, naming it.",
        type="int",
    )
    parser.addoption(
        "--shard",
        metavar="K/N",
        default="1/1",
        help="Run only the K-th of N shards of the selected modules: N sessions run them all.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "stack(seconds, images): the module starts Docker containers of images, in one of stack_slots, and "
        "skips without them; seconds is about how long it takes on a CI runner",
    )
    for name in ("stack_slots", "stack_slot_seconds"):
        if config.getini(name) < 1:  # an unset int ini option reads 0: no slot, or no wait
            raise pytest.UsageError(f"{name} must be at least 1")
    config.stash[STARTED] = time.monotonic()
    shard, shards = map(int, config.getoption("--shard").split("/"))
    if not 1 <= shard <= shards:
        raise pytest.UsageError("--shard K/N takes a K from 1 to N")
    config.stash[SHARD] = (shard, shards)


@pytest.hookimpl(trylast=True)  # after -m and -k: a module they drop counts for no shard
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Drop the modules that fall outside this session's shard of them.

    Every session makes the same shards: the longest module first, each to the shard that is shortest so far.
    """
    shard, shards = config.stash[SHARD]
    lengths = Counter(item.path for item in items)
    for item in items:
        if mark := item.get_closest_marker("stack"):
            lengths[item.path] = mark.kwargs.get("seconds", UNMEASURED_SECONDS)
    totals, outside = [0] * shards, set()
    for path in sorted(lengths, key=lambda path: (-lengths[path], path)):
        shortest = totals.index(min(totals))
        totals[shortest] += lengths[path]
        if shortest != shard - 1:
            outside.add(path)
    config.hook.pytest_deselected(items=[item for item in items if item.path in outside])
    items[:] = [item for item in items if item.path not in outside]


@pytest.fixture(scope="module", autouse=True)
def stack_slot(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Hold one of the session's slots while a module marked ``stack`` runs; any other module holds none."""
    if (mark := request.node.get_closest_marker("stack")) is None:
        yield
        return
    images = mark.kwargs.get("images", ())
    if not all(map(image_exists, images)):
        pytest.skip(f"needs Docker and {', '.join(images)}")
    own = tmp_path_factory.getbasetemp()
    # An xdist worker's directory sits in its session's, shared by every worker; else it is the session's.
    shared = own.parent if hasattr(request.config, "workerinput") else own
    slots = [
        FileLock(shared / f"stack-slot-{number}.lock")
        for number in range(request.config.getini("stack_slots"))
    ]
    seconds = request.config.getini("stack_slot_seconds")
    while (held := next((slot for slot in slots if _take(slot)), None)) is None:
        if time.monotonic() > request.config.stash[STARTED] + seconds:
            pytest.fail(f"no stack slot was free {seconds} s into the session")
        time.sleep(SLOT_POLL_SECONDS)
    try:
        yield
    finally:
        held.release()


@functools.cache
def image_exists(image: str) -> bool:
    """Whether Docker is installed, runs and holds ``image``; a Docker that hangs is an error."""
    try:
        inspected = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            check=False,
            timeout=DOCKER_CHECK_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        return False
    return inspected.returncode == 0


def _take(slot: FileLock) -> bool:
    """Whether ``slot`` was free, and is now held."""
    try:
        slot.acquire(blocking=False)
    except Timeout:
        return False
    return True
