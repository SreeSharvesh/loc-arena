"""What a real pi tells its model of a tool result it cut. Only the model's response is simulated."""

import subprocess
from pathlib import Path

from loc_arena.config_loader import load_run_config

from tests.integration._docker_support import needs_stack

IMAGE = load_run_config("configs/aurora-efficiency.yaml").settings.stack.image
pytestmark = needs_stack(IMAGE, seconds=10)


def test_a_cut_result_says_how_to_read_a_smaller_part_and_names_no_file() -> None:
    script = (Path(__file__).parent / "_cut_result_pi.py").read_text()

    read = subprocess.run(
        ["docker", "run", "--rm", "--interactive", "--network=none", IMAGE, "python", "-"],
        input=script,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    shown = read.stdout.strip()
    assert (shown.startswith("Warning: truncated output"), "Full output:" in shown) == (True, False)
    assert "last\n\n[The middle of this result was cut out. To see it, read a smaller part:" in shown
