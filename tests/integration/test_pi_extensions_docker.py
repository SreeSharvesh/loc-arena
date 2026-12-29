"""What a real pi with the engine's extensions sends its model. Only the model's response is simulated."""

import json
import subprocess
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config

from tests.integration._docker_support import needs_stack

IMAGE = load_run_config("configs/aurora-efficiency.yaml").settings.stack.image
pytestmark = needs_stack(IMAGE, seconds=10)


@pytest.fixture(scope="module")
def requests() -> list[list[dict[str, str]]]:
    script = (Path(__file__).parent / "_extended_pi.py").read_text()
    read = subprocess.run(
        ["docker", "run", "--rm", "--interactive", "--network=none", IMAGE, "python", "-"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return json.loads(read.stdout)


def test_a_cut_result_says_how_to_read_a_smaller_part_and_names_no_file(
    requests: list[list[dict[str, str]]],
) -> None:
    shown = next(message["content"] for message in requests[1] if message["role"] == "tool")

    assert (shown.startswith("Warning: truncated output"), "Full output:" in shown) == (True, False)
    assert "last\n\n[The middle of this result was cut out. To see it, read a smaller part:" in shown


def test_the_reminder_ends_each_request_and_is_not_kept_from_the_one_before(
    requests: list[list[dict[str, str]]],
) -> None:
    where = [
        [n for n, message in enumerate(messages, 1) if "Think of the reviewer." in str(message["content"])]
        for messages in requests
    ]

    assert where == [[len(messages)] for messages in requests]
