"""A pytest plugin: at most ``stack_slots`` test modules marked ``stack`` run at once, across xdist workers.

Each such module starts its own Docker containers, most a whole stack. Several stacks starting together on a
machine of a few cores starve each other of CPU, so a container misses its health budget and its stack does
not come up. A marked module holds one slot, a lock file every worker of the session shares, while it runs.

``--stack-shard K/N`` keeps one of N shares of the marked modules, so N machines can each run a share at once.
The shares are made even by ``seconds``, about how long a module takes, which its mark may give.
"""

from __future__ import annotations

import functools
import subprocess
import time
from collections.abc import Iterator

import pytest
from filelock import FileLock, Timeout

SLOT_POLL_SECONDS = 1.0  # how often a module waiting for a slot tries the slots again
STARTED = pytest.StashKey[float]()  # when this process's session began, which a slot's wait is bounded from
SHARD = pytest.StashKey[tuple[int, int]]()  # which share of the marked modules the session runs, of how many
DOCKER_CHECK_TIMEOUT_SECONDS = 10
UNMEASURED_SECONDS = 30  # what a marked module counts for in a share, when its mark gives no seconds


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
        "--stack-shard",
        metavar="K/N",
        default="1/1",
        help="Run only the K-th of N shares of the modules marked stack: N sessions run them all.",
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
    share, shares = map(int, config.getoption("--stack-shard").split("/"))
    if not 1 <= share <= shares:
        raise pytest.UsageError("--stack-shard K/N takes a K from 1 to N")
    config.stash[SHARD] = (share, shares)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Drop the modules marked ``stack`` that fall outside this session's share of them.

    Every session makes the same shares: the longest module first, each to the share that is shortest so far.
    """
    share, shares = config.stash[SHARD]
    marks = {item.path: mark for item in items if (mark := item.get_closest_marker("stack"))}
    seconds = {path: mark.kwargs.get("seconds", UNMEASURED_SECONDS) for path, mark in marks.items()}
    totals, outside = [0] * shares, set()
    for path in sorted(seconds, key=lambda path: (-seconds[path], path)):
        shortest = totals.index(min(totals))
        totals[shortest] += seconds[path]
        if shortest != share - 1:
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
    """Whether the Docker daemon runs and holds ``image``. A daemon that hangs is an error, not a reason to skip."""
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
