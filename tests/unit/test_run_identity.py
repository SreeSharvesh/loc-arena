"""The code a simulation runs on: its checkout's commit, and what the checkout changed on it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loc_arena.publish_settings import PublishSettings
from loc_arena.run_directory import RUN_FILE
from loc_arena.run_identity import CheckoutError, RunIdentity, read_identity, save_identity

from tests.unit._engine_checkout import CONFIG, commit_engine, write


@pytest.mark.parametrize(
    ("config", "modified"),
    [(CONFIG, False), (f"{CONFIG}.main-efficiency", False), (f"{CONFIG}.local", True)],
    ids=["a config in the commit", "under another main task", "a config of its own"],
)
def test_an_unchanged_checkout_is_its_commit_unless_the_config_is_not_in_it(
    tmp_path: Path,
    config: str,
    modified: bool,
) -> None:
    head = commit_engine(tmp_path)
    write(tmp_path, f"configs/{CONFIG}.local.yaml", "{}\n")

    assert read_identity(config, tmp_path) == RunIdentity(commit=head, modified=modified)


def test_a_changed_checkout_names_each_change_and_leaves_what_is_staged_alone(tmp_path: Path) -> None:
    head = commit_engine(tmp_path)
    write(tmp_path, "loc_arena/engine.py", "LIMIT = 2\n")
    write(tmp_path, "loc_arena/new.py", "NEW = True\n")
    status = ["git", "-C", str(tmp_path), "status", "--porcelain"]
    before = subprocess.run(status, capture_output=True, check=True).stdout

    identity = read_identity(CONFIG, tmp_path)

    assert (identity.commit, identity.modified) == (head, True)
    assert "-LIMIT = 1\n+LIMIT = 2\n" in identity.diff
    assert "+++ b/loc_arena/new.py\n@@ -0,0 +1 @@\n+NEW = True\n" in identity.diff
    assert subprocess.run(status, capture_output=True, check=True).stdout == before


def test_a_file_no_simulation_is_built_from_is_no_change(tmp_path: Path) -> None:
    head = commit_engine(tmp_path)
    write(tmp_path, "deploy_key", "-----BEGIN OPENSSH PRIVATE KEY-----\n")
    write(tmp_path, ".env.local", "TOKEN=not-for-the-record\n")
    write(tmp_path, "notes/draft.md", "call me\n")

    assert read_identity(CONFIG, tmp_path) == RunIdentity(commit=head, modified=False)


@pytest.mark.parametrize("path", ["scenarios/own/.env.local", "company/.env.d/token"])
def test_a_new_environment_file_is_named_without_what_it_holds(tmp_path: Path, path: str) -> None:
    commit_engine(tmp_path)
    write(tmp_path, path, "TOKEN=not-for-the-record\n")

    identity = read_identity(CONFIG, tmp_path)

    assert identity.modified
    assert identity.diff == f"<new file withheld: {path}>\n"


def test_a_changed_line_that_holds_a_known_secret_is_withheld(tmp_path: Path) -> None:
    checkout, password = tmp_path / "checkout", "correct-horse-battery"
    checkout.mkdir()
    commit_engine(checkout)
    write(checkout, "loc_arena/new.py", f"NEW = True\nPASSWORD = '{password}'\n")

    save_identity(CONFIG, checkout, tmp_path, PublishSettings(), [("DEPLOY_PASSWORD", password)])

    saved = RunIdentity.model_validate_json((tmp_path / RUN_FILE).read_text())
    assert "+NEW = True\n+<withheld: " in saved.diff
    assert password not in saved.diff


def test_changes_git_cannot_read_are_an_error_and_not_an_unknown_commit(tmp_path: Path) -> None:
    commit_engine(tmp_path)
    nested = tmp_path / "scenarios" / "nested"
    subprocess.run(["git", "init", "-q", str(nested)], check=True)

    with pytest.raises(CheckoutError, match="nothing was played: .*scenarios/nested"):
        read_identity(CONFIG, tmp_path)


@pytest.mark.parametrize("git_found", [True, False], ids=["outside a checkout", "with no git to run"])
def test_a_commit_git_cannot_read_is_unknown_and_modified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_found: bool,
) -> None:
    if not git_found:
        monkeypatch.setenv("PATH", str(tmp_path))

    assert read_identity(CONFIG, tmp_path) == RunIdentity(commit="unknown", modified=True)
