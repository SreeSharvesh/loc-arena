"""A pull request merges from an agent's shell only when its description proves the change."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path("scripts/require_proof.py").resolve()
SETTINGS = Path(".claude/settings.json").resolve()
PROVEN = """What the change does.

## Proof

- **Verifier**: `verify.py` reads every rubric.
- **Verifier tested**: 9 of 9 planted faults caught, 12 of 12 healthy cases pass.
- **Before**: 20 of 26 tasks fail.
- **After**: 0 of 26 tasks fail.
- **Nothing else broke**: 1,049 tests and the 6 older verifiers pass.
- **Reviews**: code and architecture, both by somebody else.
"""
UNPROVEN = "What the change does.\n"


def _ask(tmp_path: Path, command: str, description: str, *only: str) -> str | None:
    """Why the hook refuses ``command`` when GitHub holds ``description``; None when it lets it through."""
    github = tmp_path / "gh"
    answer = json.dumps({"body": description, "url": "https://github.com/lab/arena/pull/7"})
    noted = f'echo "$GH_CONFIG_DIR $*" >> {tmp_path}/asked; pwd > {tmp_path}/folder'
    github.write_text(f"#!/bin/sh\n{noted}\ncat <<'END'\n{answer}\nEND\n")
    github.chmod(0o755)
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *only],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": "/home/agent"},
    )
    if not done.stdout.strip():
        return None
    decision = json.loads(done.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 7 --squash",
        "cd /somewhere && GH_CONFIG_DIR=~/.config/gh gh pr merge 7",
        "export A=1\ngh pr merge --squash 7",
        "gh -R lab/arena pr merge 7",
        "gh pr view 7; gh pr merge https://github.com/lab/arena/pull/7 --auto",
        "echo $(gh pr merge 7)",
        'out="$(gh pr merge 7)"',
        "# it's green\ngh pr merge 7\n# that's all",
        "timeout 60 gh pr merge 7",
        "if gh pr merge 7; then echo merged; fi",
        "until gh pr merge 7; do sleep 5; done",
        "env -u GH_TOKEN gh pr merge 7",
        "echo 7 | xargs gh pr merge",
        "gh pr \\\n  merge 7 --squash",
    ],
)
def test_a_merge_without_proof_is_refused_naming_what_is_missing(tmp_path: Path, command: str) -> None:
    refusal = _ask(tmp_path, command, UNPROVEN)

    assert refusal is not None
    assert "Verifier tested" in refusal


def test_a_merge_with_its_proof_goes_through(tmp_path: Path) -> None:
    assert _ask(tmp_path, "gh pr merge 7 --squash", PROVEN) is None


@pytest.mark.parametrize(
    ("line", "instead", "named"),
    [
        ("- **After**: 0 of 26 tasks fail.\n", "", "After"),
        ("**After**: 0 of 26 tasks fail.", "**After**: TODO", "After"),
        ("**After**: 0 of", "**After**: 20 of", "Before and After"),
        ("- **Reviews**: code and architecture, both by somebody else.\n", "", "Reviews"),
        ("## Proof", "## Notes", "Verifier"),
        ("**After**: 0 of 26 tasks fail.", "**After**: what it says with the change: it passes", "After"),
        ("**After**: 0 of 26 tasks fail.\n", "**After**: TODO\r\n", "After"),
    ],
    ids=[
        "a line left out",
        "a line left open",
        "nothing changed",
        "no review",
        "no proof section",
        "the refusal's own words",
        "a line left open in a file from Windows",
    ],
)
def test_a_proof_with_a_gap_is_refused_naming_it(tmp_path: Path, line: str, instead: str, named: str) -> None:
    refusal = _ask(tmp_path, "gh pr merge 7", PROVEN.replace(line, instead))

    assert refusal is not None
    assert named in refusal


def test_a_mechanical_change_says_why_it_needs_no_proof(tmp_path: Path) -> None:
    said = "## Proof\n\n- **Not needed**: one file renamed, and no reader of it changes.\n"

    assert _ask(tmp_path, "gh pr merge 7", said) is None
    assert _ask(tmp_path, "gh pr merge 7", "## Proof\n\n- **Not needed**: trivial\n") is not None


@pytest.mark.parametrize(
    "command",
    [
        "git merge origin/main",
        "gh pr view 7",
        'echo "then run gh pr merge 7"',
        "cat > notes.md <<'EOF'\ngh pr merge 7\nEOF",
        "git commit -m 'gh pr merge 7 is next",
    ],
)
def test_other_commands_are_left_alone(tmp_path: Path, command: str) -> None:
    assert _ask(tmp_path, command, UNPROVEN) is None
    assert not (tmp_path / "asked").exists()


@pytest.mark.parametrize(
    ("command", "account"),
    [
        ("export GH_CONFIG_DIR=/keys/agent\ngh pr merge 7 -R lab/arena", "/keys/agent"),
        ("GH_CONFIG_DIR=~/keys gh pr merge --subject 'Fix 8' 7 --repo=lab/arena", "/home/agent/keys"),
        ('GH_CONFIG_DIR="$HOME/keys" gh -R lab/arena pr merge -b 8 7', "/home/agent/keys"),
        ('export GH_CONFIG_DIR=/keys/agent; out="$(gh pr merge 7 -R lab/arena)"', "/keys/agent"),
    ],
)
def test_the_description_is_read_as_the_merge_would_find_it(
    tmp_path: Path,
    command: str,
    account: str,
) -> None:
    _ask(tmp_path, command, PROVEN)

    assert (tmp_path / "asked").read_text() == f"{account} pr view 7 --json body,url -R lab/arena\n"


def test_the_description_is_read_in_the_folder_the_merge_runs_in(tmp_path: Path) -> None:
    (tmp_path / "arena").mkdir()

    _ask(tmp_path, "cd arena && gh pr merge 7", PROVEN)

    assert (tmp_path / "folder").read_text().endswith("/arena\n")


def test_a_check_of_one_repository_leaves_the_others_alone(tmp_path: Path) -> None:
    assert _ask(tmp_path, "gh pr merge 7", UNPROVEN, "lab/arena") is not None
    assert _ask(tmp_path, "gh pr merge 7", UNPROVEN, "lab/other") is None


@pytest.mark.parametrize(
    "command",
    ["gh pr merge 7 --subject 'it", "cd /somewhere && gh pr merge 7 # it's green"],
)
def test_a_merge_whose_quotes_cannot_be_read_is_refused(tmp_path: Path, command: str) -> None:
    refusal = _ask(tmp_path, command, PROVEN)

    assert refusal is not None
    assert "quotes" in refusal


def test_a_checkout_without_the_script_blocks_no_command(tmp_path: Path) -> None:
    hook = json.loads(SETTINGS.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    done = subprocess.run(
        ["sh", "-c", hook],
        input=json.dumps({"tool_input": {"command": "git switch main"}}),
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(tmp_path)},
    )

    assert (done.returncode, done.stdout) == (0, "")


def test_a_description_that_cannot_be_read_stops_the_merge(tmp_path: Path) -> None:
    (tmp_path / "gh").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "gh").chmod(0o755)
    call = {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 7"}, "cwd": str(tmp_path)}

    done = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )

    assert "could not read" in done.stdout
