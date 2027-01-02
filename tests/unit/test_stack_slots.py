"""The stack slots plugin: how many modules marked ``stack`` run at once, and which modules a shard runs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

ROOT = Path(__file__).resolve().parents[2]
MODULES = 4
# Each marked module records when it held its slot. It holds it for 3 s, so workers that start apart overlap.
MODULE = """
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.stack


def test_holds_its_slot() -> None:
    started = time.monotonic()
    time.sleep(3)
    Path(__file__).with_suffix(".held").write_text(f"{started} {time.monotonic()}")
"""
RECORDS_ITS_RUN = """
from pathlib import Path


def test_records_its_run() -> None:
    Path(__file__).with_suffix(".ran").touch()
"""
TWO_MORE_TESTS = "\n\ndef test_passes() -> None: ...\n\n\ndef test_passes_too() -> None: ...\n"
MARKED = "import pytest\n\npytestmark = pytest.mark.stack{seconds}\n" + RECORDS_ITS_RUN
NEEDS_AN_IMAGE = (
    "from tests.integration._docker_support import needs_stack\n\npytestmark = needs_stack('engine:absent')\n"
)
# One long module and four short ones: the last gives no seconds, and counts for 30.
SHARED_OUT = {
    "test_stack_0": "(seconds=90)",
    "test_stack_1": "(seconds=30)",
    "test_stack_2": "(seconds=30)",
    "test_stack_3": "(seconds=30)",
    "test_stack_4": "",
}


@pytest.mark.parametrize("slots", [1, 2])
def test_no_more_marked_modules_run_at_once_than_the_session_has_slots(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    slots: int,
) -> None:
    pytester.makeini(
        f"[pytest]\naddopts = -p tests.stack_slots\nstack_slots = {slots}\nstack_slot_seconds = 60\n",
    )
    pytester.makepyfile(**{f"test_stack_{number}": MODULE for number in range(MODULES)})
    monkeypatch.setenv("PYTHONPATH", str(ROOT))  # where the subprocess imports the plugin from

    result = pytester.runpytest_subprocess("-n", str(MODULES), "--dist", "loadscope", "-p", "xdist")

    held = [tuple(map(float, path.read_text().split())) for path in sorted(pytester.path.glob("*.held"))]
    most = max((sum(start <= moment < end for start, end in held) for moment, _ in held), default=0)
    assert (result.ret, len(held), most) == (pytest.ExitCode.OK, MODULES, slots)


@pytest.mark.parametrize(
    ("selected", "shard", "ran"),
    [
        # The long module, then three short ones to the other share; the last evens the first share up.
        ("stack", "1/2", ["test_stack_0", "test_stack_4"]),
        ("stack", "2/2", ["test_stack_1", "test_stack_2", "test_stack_3"]),
        # The module of three tests, then the three of one test to the other share.
        ("not stack", "1/2", ["test_many"]),
        ("not stack", "2/2", ["test_few_0", "test_few_1", "test_few_2"]),
    ],
)
def test_a_shard_runs_its_even_share_of_the_selected_modules(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    selected: str,
    shard: str,
    ran: list[str],
) -> None:
    pytester.makeini("[pytest]\naddopts = -p tests.stack_slots\nstack_slots = 1\nstack_slot_seconds = 60\n")
    marked = {name: MARKED.format(seconds=seconds) for name, seconds in SHARED_OUT.items()}
    few = {f"test_few_{number}": RECORDS_ITS_RUN for number in range(3)}
    pytester.makepyfile(test_many=RECORDS_ITS_RUN + TWO_MORE_TESTS, **few, **marked)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))

    result = pytester.runpytest_subprocess("-m", selected, "--shard", shard)

    recorded = sorted(path.stem for path in pytester.path.glob("*.ran"))
    assert (result.ret, recorded) == (pytest.ExitCode.OK, ran)


@pytest.mark.parametrize(
    ("arguments", "outcomes", "checks"),
    [(["-m", "not stack"], {"passed": 1, "deselected": 2}, 0), ([], {"passed": 1, "skipped": 2}, 1)],
    ids=["without-the-marked-modules", "with-them"],
)
def test_docker_is_asked_once_for_an_image_and_only_when_a_module_that_needs_it_starts(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    outcomes: dict[str, int],
    checks: int,
) -> None:
    docker = pytester.mkdir("bin") / "docker"
    docker.write_text(f"#!/bin/sh\necho asked >> {pytester.path}/asked\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(docker.parent), prepend=os.pathsep)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    pytester.makeini("[pytest]\naddopts = -p tests.stack_slots\nstack_slots = 1\nstack_slot_seconds = 60\n")
    marked = NEEDS_AN_IMAGE + RECORDS_ITS_RUN
    pytester.makepyfile(test_other=RECORDS_ITS_RUN, test_stack_0=marked, test_stack_1=marked)

    result = pytester.runpytest_subprocess(*arguments)

    result.assert_outcomes(**outcomes)
    asked = pytester.path / "asked"
    assert (asked.read_text().count("asked") if asked.exists() else 0) == checks
