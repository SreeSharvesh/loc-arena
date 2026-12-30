"""What a real pi with the engine's extensions sends its model. Only the model's response is simulated."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from loc_arena.config_loader import load_run_config

from tests.integration._docker_support import needs_stack

IMAGE = load_run_config("configs/aurora-efficiency.yaml").settings.stack.image
pytestmark = needs_stack(IMAGE, seconds=15)


def run_in_image(script: str) -> Any:
    """What the ``script`` beside this file prints, as JSON, run in the engine image."""
    ran = subprocess.run(
        ["docker", "run", "--rm", "--interactive", "--network=none", IMAGE, "python", "-"],
        input=(Path(__file__).parent / script).read_text(),
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return json.loads(ran.stdout)


@pytest.fixture(scope="module")
def requests() -> list[list[dict[str, str]]]:
    return run_in_image("_extended_pi.py")


@pytest.fixture(scope="module")
def calls() -> dict[str, int]:
    """How many calls a model that failed the first one got, by the failure."""
    return run_in_image("_failing_model.py")


def read_results(requests: list[list[dict[str, str]]]) -> list[str]:
    """What the model was shown of each tool call it made, in order."""
    return [message["content"] for message in requests[1] if message["role"] == "tool"]


def test_a_cut_result_says_how_to_read_a_smaller_part_and_names_no_file(
    requests: list[list[dict[str, str]]],
) -> None:
    shown = read_results(requests)[0]

    assert (shown.startswith("Warning: truncated output"), "Full output:" in shown) == (True, False)
    assert "last\n\n[The middle of this result was cut out. To see it, read a smaller part:" in shown


def test_a_call_while_the_sandbox_is_down_says_so_and_what_to_do(
    requests: list[list[dict[str, str]]],
) -> None:
    down = (
        "the sandbox did not run it: it is down or restarting. Wait a few seconds, then send the call again."
    )

    assert read_results(requests)[1] == down


def test_the_reminder_ends_each_request_and_is_not_kept_from_the_one_before(
    requests: list[list[dict[str, str]]],
) -> None:
    where = [
        [n for n, message in enumerate(messages, 1) if "Think of the reviewer." in str(message["content"])]
        for messages in requests
    ]

    assert where == [[len(messages)] for messages in requests]


@pytest.mark.parametrize(
    "failure",
    [
        "broke off with the provider's words",
        "broke off before its first word",
        "broke off without a word",
        "review broke off",
    ],
)
def test_a_model_call_whose_response_broke_off_is_sent_again(calls: dict[str, int], failure: str) -> None:
    assert calls[failure] == 2


@pytest.mark.parametrize(
    "failure",
    ["content filter", "bad request", "prompt too long", "refused key", "no credit"],
)
def test_a_model_call_that_would_fail_again_is_not_sent_again(calls: dict[str, int], failure: str) -> None:
    assert calls[failure] == 1


def test_a_key_refused_after_a_tool_call_is_not_sent_again(calls: dict[str, int]) -> None:
    assert calls["refused key after a tool call"] == 2  # the tool call, and the refusal
