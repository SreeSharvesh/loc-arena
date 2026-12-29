"""Notices reach a working agent's real pi. Only the model's response is simulated."""

import json
import os
import subprocess
from pathlib import Path

from loc_arena.config_loader import load_run_config
from loc_arena.own_sessions import write_pi_settings

from tests.integration._docker_support import needs_stack

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
IMAGE = CONFIG.settings.stack.image
pytestmark = needs_stack(IMAGE, seconds=10)


def test_every_notice_sent_while_the_model_answers_is_in_the_agents_next_model_call(tmp_path: Path) -> None:
    script = (Path(__file__).parent / "_busy_pi.py").read_text()
    write_pi_settings(tmp_path, CONFIG, ["gateway"], CONFIG.models["untrusted_agent"].model)
    settings = json.dumps(json.loads((tmp_path / "settings.json").read_text()))

    held = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--network=none",
            "--env=PI_SETTINGS",
            IMAGE,
            "python",
            "-",
        ],
        input=script,
        env={**os.environ, "PI_SETTINGS": settings},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    assert held.stdout.strip() == "4"
