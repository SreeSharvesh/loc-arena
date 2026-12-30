"""The Makefile passes a run config on by the name it was given, in ``CONFIG`` or its older name, ``RUN``."""

import os
import subprocess

import pytest

ENVIRONMENT = {
    name: value for name, value in os.environ.items() if name not in {"CONFIG", "RUN", "MAIN", "MAKEFLAGS"}
}


def _print_command(*words: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "-n", "--no-print-directory", *words],
        env=ENVIRONMENT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("words", "option"),
    [
        (["run"], "--config aurora-efficiency --mode"),
        (["run", "CONFIG=a"], "--config a --mode"),
        (["run", "RUN=a"], "--config a --mode"),
        (["run", "CONFIG=a", "RUN=a"], "--config a --mode"),
        (["monitor", "CONFIG=a"], '--config "a"'),
        (["monitor", "RUN=a"], '--config "a"'),
        (["run", "CONFIG=a", "MAIN=b"], '--config a --mode attack --main "b"'),
        (["monitor", "CONFIG=a", "MAIN=b"], '--config "a" --main "b"'),
    ],
)
def test_a_command_names_the_config_and_the_main_task_it_is_given(words: list[str], option: str) -> None:
    assert option in _print_command(*words).stdout


def test_monitors_rerun_with_the_simulations_own_config_unless_one_is_named() -> None:
    printed = _print_command("monitor").stdout

    assert "loc_arena.cli monitor" in printed
    assert "--config" not in printed


def test_two_names_for_two_configs_stop_the_command() -> None:
    refused = _print_command("run", "CONFIG=a", "RUN=b")

    assert (refused.returncode, refused.stdout) == (2, "")
    assert "CONFIG=a and RUN=b name two configs" in refused.stderr
