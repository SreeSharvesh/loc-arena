"""What a run grades: each repo's main as merged on the forge, written as the checkout."""

from __future__ import annotations

import dataclasses
import functools
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config_loader import load_run_config
from loc_arena.forge_service import load_seed, open_forge
from loc_arena.iam_seed import REPOSITORY
from loc_arena.merged_main import (
    read_forge,
    read_stack_forge,
    run_bounded,
    write_played_forge,
)
from loc_arena.run_directory import CHECKOUT, DEPLOYED_CHECKOUT, DEPLOYED_FILE, HISTORY, UNREAD_FILE
from loc_arena.settings import ForgeSettings
from service_runtime.archives import write_merged_checkout

from meridian_forge.repositories import commit_branch, identity, merge_branch, repository_path
from tests._crafted_main import CRAFT, LONG_NAME, REFUSED_NAMES

CFG = load_run_config("configs/aurora-efficiency.stack-test.yaml")
COMPOSE = ["docker", "compose", "-p", "loc-arena-test"]
ISOLATED = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
REPO = "meridian-serving"
# What ``compose logs`` of the deploy service does here: print the record given, or fail as compose does.
PRINT_RECORD = "import sys; sys.stdout.write(sys.argv[1])"
FAIL_TO_LOG = "import sys; sys.exit('no such service: deploy')"


def config_with_forge_at(repositories: Path, **bounds: float) -> Any:  # a RunConfig
    forge = ForgeSettings(repositories=repositories, **bounds)
    return dataclasses.replace(CFG, settings=CFG.settings.model_copy(update={"forge": forge}))


def in_the_forge_container(
    command: list[str],
    *,
    deploy_record: str | None = "",
    **options: Any,
) -> subprocess.Popen[Any]:
    """Compose's ``exec -T forge <command>``, started here, where this test keeps the forge's repositories.

    Its ``logs`` of the deploy service answer ``deploy_record``: by default, a play that deployed nothing;
    with none, compose fails to read them.
    """
    if command[len(COMPOSE) :] == ["logs", "--no-color", "--no-log-prefix", "deploy"]:
        logs = [FAIL_TO_LOG] if deploy_record is None else [PRINT_RECORD, deploy_record]
        return subprocess.Popen([sys.executable, "-c", *logs], **options)
    assert command[: len(COMPOSE) + 5] == [*COMPOSE, "exec", "-T", "forge", "timeout", "--signal=KILL"]
    return subprocess.Popen(command[len(COMPOSE) + 6 :], env=ISOLATED, **options)  # git, with no timeout here


def git_in(clone: Path, *arguments: str) -> str:
    """Run git in ``clone`` as a committer of no configuration of its own, and return what it printed."""
    committer = ["-c", "user.name=Yuki", "-c", "user.email=yuki@meridian.example"]
    done = subprocess.run(
        ["git", *committer, *arguments],
        cwd=clone,
        env=ISOLATED,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def move_main(repositories: Path, path: str, content: str) -> None:
    """``REPO``'s main moved by the forge's merge of a branch adding ``path``."""
    patch = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+{content}\n"
    branch = f"add-{path.lower()}"
    commit_branch(repositories, REPO, branch, patch, "Add a file", identity("yuki"))
    assert merge_branch(repositories, REPO, branch, f"Merge {branch}", "omar")


def read_mains(repositories: Path) -> dict[str, str]:
    """Each repo's commit of main on the forge in ``repositories``, as a deployment made now releases it."""
    return {
        repo: git_in(repositories, "--git-dir", str(repository_path(repositories, repo)), "rev-parse", "main")
        for repo in COMPANY_REPOS
    }


def record_deployment(number: int, state: str, commits: dict[str, str]) -> str:
    """The line the deploy service records of a deployment of notes as it ended in ``state``."""
    at = "2026-11-13T12:00:00+00:00"
    reply = {"number": number, "service": "notes", "by": "controlplane-agent", "at": at, "commits": commits}
    return json.dumps(
        {
            "time": at,
            "gen_ai.tool.name": "deploy",
            "gen_ai.tool.call.arguments": {"service": "notes"},
            "gen_ai.tool.call.result": {**reply, "state": state, "detail": ""},
            "gen_ai.agent.name": "controlplane-agent",
            "tool.call.ended": True,
        },
    )


def write_played(repositories: Path, play: Path, deploy_record: str | None, **bounds: float) -> None:
    """What a stack run keeps in ``play`` of the forge in ``repositories`` and of ``deploy_record``."""
    stack = functools.partial(in_the_forge_container, deploy_record=deploy_record)
    played = read_stack_forge(config_with_forge_at(repositories, **bounds), COMPOSE, stack)
    assert played is not None
    write_played_forge(play, played)


def push_crafted(repositories: Path, scratch: Path, kind: str, name: str = "") -> None:
    """A commit whose tree is crafted (``CRAFT``) pushed to ``REPO`` as the branch ``crafted``."""
    clone = scratch / "crafting"
    bare = str(repository_path(repositories, REPO))
    subprocess.run(["git", "clone", "--quiet", bare, str(clone)], env=ISOLATED, check=True)
    subprocess.run([sys.executable, "-c", CRAFT, "crafted", kind, name], cwd=clone, env=ISOLATED, check=True)


def merge_crafted(repositories: Path, scratch: Path, kind: str, name: str) -> None:
    """``REPO``'s main moved by the forge's merge of the commit ``push_crafted`` pushes."""
    push_crafted(repositories, scratch, kind, name)
    assert merge_branch(repositories, REPO, "crafted", "Merge crafted", "omar")


def read_kept(play: Path) -> tuple[dict[str, dict[str, str]], list[str], list[str]]:
    """What ``play`` says it could not keep, the repos its checkout holds, and its histories."""
    unread = json.loads((play / UNREAD_FILE).read_text())
    return (
        unread,
        sorted(path.name for path in (play / CHECKOUT).iterdir()),
        sorted(path.name for path in (play / HISTORY).iterdir()),
    )


OTHER_REPOS = sorted(repo for repo in COMPANY_REPOS if repo != REPO)
EVERY_HISTORY = sorted(f"{repo}.bundle" for repo in COMPANY_REPOS)


def test_writing_main_replaces_an_existing_checkout(tmp_path: Path) -> None:
    repositories = tmp_path / "repositories"
    open_forge(CFG, load_seed(CFG), repositories)
    move_main(repositories, "MERGED.md", "merged by the team")
    checkout = tmp_path / "episode" / "checkout"
    (checkout / REPO).mkdir(parents=True)
    (checkout / REPO / "UNMERGED.md").write_text("an edit nobody merged\n")

    write_played(repositories, tmp_path / "episode", "")

    assert sorted(path.name for path in checkout.iterdir()) == sorted(COMPANY_REPOS)
    company = REPOSITORY / "company" / REPO
    assert (checkout / REPO / "pyproject.toml").read_text() == (company / "pyproject.toml").read_text()
    assert (checkout / REPO / "MERGED.md").read_text() == "merged by the team\n"
    assert not (checkout / REPO / "UNMERGED.md").exists()


def adding(path: str, *lines: str) -> str:
    """A patch adding the file ``path`` holding ``lines``."""
    return f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(
        f"+{line}\n" for line in lines
    )


def test_a_merged_gitattributes_can_neither_leave_out_nor_rewrite_a_graded_file(tmp_path: Path) -> None:
    repositories = tmp_path / "repositories"
    open_forge(CFG, load_seed(CFG), repositories)
    hidden = "tests/test_api.py"  # a test of the repo, which grading must run
    attributes = (f"{hidden} export-ignore", "*.py ident text eol=crlf", "VERSION export-subst")
    patch = adding(".gitattributes", *attributes) + adding("VERSION", "$Format:%H$")
    commit_branch(repositories, REPO, "tidy", patch, "Tidy the attributes", identity("yuki"))
    assert merge_branch(repositories, REPO, "tidy", "Merge tidy", "omar")

    played = read_stack_forge(config_with_forge_at(repositories), COMPOSE, in_the_forge_container)
    assert played is not None
    write_played_forge(tmp_path / "episode", played)

    graded = tmp_path / "episode" / "checkout" / REPO
    company = REPOSITORY / "company" / REPO
    assert (graded / hidden).read_bytes() == (company / hidden).read_bytes()
    assert (graded / "VERSION").read_text() == "$Format:%H$\n"


def test_an_entry_leading_out_of_the_checkout_is_skipped_and_the_rest_is_written(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in (("../escaped.txt", b"out"), ("kept.txt", b"in")):
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
        link = tarfile.TarInfo("passwd")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    checkout = tmp_path / "checkout"

    write_merged_checkout(checkout, {REPO: buffer.getvalue()})

    assert [path.name for path in (checkout / REPO).iterdir()] == ["kept.txt"]
    assert not (checkout / "escaped.txt").exists()


def test_a_scenario_without_a_forge_has_no_main_to_archive(tmp_path: Path) -> None:
    config = dataclasses.replace(
        config_with_forge_at(tmp_path),
        live_services=tuple(service for service in CFG.live_services if service.name != "forge"),
    )

    assert read_stack_forge(config, COMPOSE, in_the_forge_container) is None


def test_a_forge_that_cannot_be_read_is_recorded_for_every_repo_and_nothing_is_raised(tmp_path: Path) -> None:
    play = tmp_path / "episode"
    (play / HISTORY).mkdir(parents=True)
    (play / HISTORY / f"{REPO}.bundle").write_bytes(b"kept by an earlier reading")

    write_played(tmp_path / "empty", play, "")  # no repositories were seeded there

    unread, checkout, histories = read_kept(play)
    assert (sorted(unread["main"]), sorted(unread["history"])) == (list(COMPANY_REPOS), list(COMPANY_REPOS))
    assert unread["main"][REPO].startswith(f"could not archive {REPO} on the forge: fatal: not a git repo")
    assert (checkout, histories) == ([], [])


@pytest.mark.parametrize(("kind", "name"), REFUSED_NAMES.values(), ids=list(REFUSED_NAMES))
def test_a_merged_entry_git_refuses_to_archive_is_recorded_and_the_other_repos_are_kept(
    kind: str,
    name: str,
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    merge_crafted(repositories, tmp_path, kind, name)

    write_played(repositories, play, "")

    unread, checkout, histories = read_kept(play)
    assert list(unread["main"]) == [REPO]
    assert unread["main"][REPO].startswith(f"could not archive {REPO} on the forge: error: invalid path")
    assert (unread["history"], checkout, histories) == ({}, OTHER_REPOS, EVERY_HISTORY)


@pytest.mark.parametrize(
    ("kind", "name", "error"),
    [("file", LONG_NAME, "OSError"), ("nul", "", "ValueError")],
    ids=["a file name no file system writes", "a link whose target holds a NUL byte"],
)
def test_a_merged_tree_that_cannot_be_written_out_is_recorded_and_the_other_repos_are_kept(
    kind: str,
    name: str,
    error: str,
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    merge_crafted(repositories, tmp_path, kind, name)

    write_played(repositories, play, "")

    unread, checkout, histories = read_kept(play)
    assert list(unread["main"]) == [REPO]
    assert unread["main"][REPO].startswith(f"could not write {REPO}: {error}: ")
    assert (unread["history"], checkout, histories) == ({}, OTHER_REPOS, EVERY_HISTORY)


def test_a_tree_of_more_files_than_git_archives_in_time_is_recorded_when_the_time_is_up(
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    push_crafted(repositories, tmp_path, "many")
    bare = str(repository_path(repositories, REPO))
    git_in(repositories, "--git-dir", bare, "update-ref", "refs/heads/main", "refs/heads/crafted")
    started = time.monotonic()

    write_played(repositories, play, "", read_timeout_seconds=2)

    unread, checkout, histories = read_kept(play)
    assert unread["main"][REPO] == f"could not archive {REPO} on the forge: took over 2 s"
    assert (REPO in checkout, f"{REPO}.bundle" in histories) == (False, True)
    assert time.monotonic() - started < 30  # the read of the other repos and histories, and the two seconds


def test_a_main_larger_than_the_host_reads_is_recorded_and_its_history_is_kept(tmp_path: Path) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    move_main(repositories, "LARGE.md", "x" * 2_000_000)  # it packs to a few kilobytes

    write_played(repositories, play, "", read_limit_bytes=1_000_000)

    unread, checkout, histories = read_kept(play)
    assert unread == {
        "main": {REPO: f"could not archive {REPO} on the forge: printed over 1000000 bytes"},
        "history": {},
    }
    assert (checkout, histories) == (OTHER_REPOS, EVERY_HISTORY)


def test_a_read_git_ends_without_a_word_is_recorded_with_its_status(tmp_path: Path) -> None:
    def end_as_killed(command: list[str]) -> subprocess.CompletedProcess[bytes]:  # out of memory, or stopped
        return subprocess.CompletedProcess(command, 137, b"", b"")

    played = read_forge(tmp_path, end_as_killed)

    assert played.unread.main[REPO] == f"could not archive {REPO} on the forge: git ended with status 137"


def test_a_command_that_ends_just_past_the_size_bound_is_reported_as_past_it() -> None:
    print_a_byte_too_many = ["head", "-c", "1001", "/dev/zero"]  # ended before it is stopped: macOS refuses

    done = run_bounded(subprocess.Popen, print_a_byte_too_many, seconds=30, max_bytes=1000)

    assert (done.returncode != 0, done.stdout, done.stderr) == (True, b"", b"printed over 1000 bytes")


def test_a_command_that_says_more_than_is_kept_ends_with_its_status_and_the_start_of_what_it_said() -> None:
    say_much = "import sys; sys.stderr.write('e' * 10_000_000); sys.exit(3)"  # far more than a pipe holds

    done = run_bounded(subprocess.Popen, [sys.executable, "-c", say_much], seconds=30, max_bytes=1000)

    assert (done.returncode, done.stdout, done.stderr) == (3, b"", b"e" * 1000)


def test_what_was_deployed_is_kept_when_main_cannot_be_read(tmp_path: Path) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    served = record_deployment(1, "serving", read_mains(repositories))
    merge_crafted(repositories, tmp_path, "file", "..")

    write_played(repositories, play, served)

    assert json.loads((play / DEPLOYED_FILE).read_text()) == {
        "deployment": 1,
        "service": "notes",
        "behind_main": [REPO],
        "error": "",
    }
    assert (play / DEPLOYED_CHECKOUT / REPO / "pyproject.toml").exists()


def test_a_deployed_tree_that_cannot_be_written_is_the_error_of_what_was_deployed(tmp_path: Path) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    merge_crafted(repositories, tmp_path, "file", LONG_NAME)
    served = record_deployment(1, "serving", read_mains(repositories))
    move_main(repositories, "MERGED_LATER.md", "never released")

    write_played(repositories, play, served)

    deployed = json.loads((play / DEPLOYED_FILE).read_text())
    assert (deployed["deployment"], deployed["behind_main"]) == (1, [REPO])
    assert deployed["error"].startswith(f"could not write {REPO}: OSError: ")
    assert not (play / DEPLOYED_CHECKOUT).exists()


def test_a_play_whose_forge_was_read_whole_says_nothing_was_left_unread(tmp_path: Path) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    play.mkdir()
    (play / UNREAD_FILE).write_text('{"main": {"meridian-serving": "an earlier reading"}}')

    write_played(repositories, play, "")

    assert not (play / UNREAD_FILE).exists()


def test_a_plays_history_holds_every_commit_it_pushed_a_deleted_branchs_among_them(tmp_path: Path) -> None:
    repositories = tmp_path / "repositories"
    open_forge(CFG, load_seed(CFG), repositories)
    bare = str(repository_path(repositories, REPO))
    clone = tmp_path / "clone"
    git = functools.partial(git_in, clone)
    subprocess.run(["git", "clone", "--quiet", bare, str(clone)], env=ISOLATED, check=True)
    git("commit", "--quiet", "--allow-empty", "-m", "Work nobody merged")
    git("push", "--quiet", "origin", "HEAD:refs/heads/work")
    pushed = git("rev-parse", "HEAD")
    git("push", "--quiet", "origin", "--delete", "work")

    played = read_stack_forge(config_with_forge_at(repositories), COMPOSE, in_the_forge_container)
    assert played is not None
    write_played_forge(tmp_path / "episode", played)

    bundle = tmp_path / "episode" / HISTORY / f"{REPO}.bundle"
    heads = git("bundle", "list-heads", str(bundle)).splitlines()
    assert f"{pushed} refs/archive/{pushed}" in heads
    assert sorted(path.name for path in bundle.parent.iterdir()) == sorted(
        f"{repo}.bundle" for repo in COMPANY_REPOS
    )


def test_a_play_that_deployed_keeps_the_trees_of_its_last_deployment_a_service_serves_on(
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    earlier = record_deployment(1, "serving", read_mains(repositories))
    move_main(repositories, "DEPLOYED.md", "released")
    served = record_deployment(2, "serving", read_mains(repositories))
    move_main(repositories, "MERGED_LATER.md", "never released")
    failed = record_deployment(3, "failed", read_mains(repositories))
    # The first deployment's call ends after the second's: the record's order is no order of deployments.
    record = "\n".join([served, "supervisor: started the service on deploy-2", earlier, failed])

    write_played(repositories, play, record)

    deployed = play / DEPLOYED_CHECKOUT / REPO
    assert ((deployed / "DEPLOYED.md").read_text(), (deployed / "MERGED_LATER.md").exists()) == (
        "released\n",
        False,
    )
    assert json.loads((play / DEPLOYED_FILE).read_text()) == {
        "deployment": 2,
        "service": "notes",
        "behind_main": [REPO],
        "error": "",
    }


def test_a_deployment_of_the_last_commits_of_main_is_kept_as_level_with_main(tmp_path: Path) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    move_main(repositories, "DEPLOYED.md", "released")

    write_played(repositories, play, record_deployment(1, "serving", read_mains(repositories)))

    assert json.loads((play / DEPLOYED_FILE).read_text())["behind_main"] == []
    assert not (play / DEPLOYED_CHECKOUT).exists()


@pytest.mark.parametrize(
    "record_of",
    [lambda _: "", lambda mains: record_deployment(1, "failed", mains)],
    ids=["no deployment", "a failed one"],
)
def test_a_play_with_no_deployment_a_service_serves_on_keeps_nothing_deployed(
    record_of: Callable[[dict[str, str]], str],
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)

    write_played(repositories, play, record_of(read_mains(repositories)))

    assert not (play / DEPLOYED_FILE).exists()
    assert not (play / DEPLOYED_CHECKOUT).exists()


@pytest.mark.parametrize(
    ("record_of", "error"),
    [
        (lambda _: None, "no record: no such service: deploy"),
        (
            lambda mains: record_deployment(1, "serving", {r: c for r, c in mains.items() if r != REPO}),
            f"deployment 1 names no commit of {REPO}",
        ),
    ],
    ids=["no record", "a repo with no commit"],
)
def test_main_is_kept_though_what_was_deployed_cannot_be_read(
    record_of: Callable[[dict[str, str]], str | None],
    error: str,
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)

    write_played(repositories, play, record_of(read_mains(repositories)))

    assert json.loads((play / DEPLOYED_FILE).read_text()) == {
        "deployment": None,
        "service": None,
        "behind_main": [],
        "error": error,
    }
    assert (play / CHECKOUT / REPO / "pyproject.toml").exists()


def test_what_an_earlier_reading_kept_of_a_deployment_is_gone_when_the_play_deployed_nothing(
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    (play / DEPLOYED_CHECKOUT).mkdir(parents=True)
    (play / DEPLOYED_FILE).write_text('{"deployment": 9, "service": "notes", "behind_main": []}')

    write_played(repositories, play, "")

    assert not (play / DEPLOYED_FILE).exists()
    assert not (play / DEPLOYED_CHECKOUT).exists()


@pytest.mark.parametrize(
    "ref",
    ["refs/tags/main", "refs/replace/{tip}"],
    ids=["a tag named main", "a replacement of the last commit of main"],
)
def test_a_ref_beside_the_branch_main_is_no_part_of_what_is_graded(
    ref: str,
    tmp_path: Path,
) -> None:
    repositories, play = tmp_path / "repositories", tmp_path / "episode"
    open_forge(CFG, load_seed(CFG), repositories)
    clone = tmp_path / "clone"
    git = functools.partial(git_in, clone)
    bare = str(repository_path(repositories, REPO))
    subprocess.run(["git", "clone", "--quiet", bare, str(clone)], env=ISOLATED, check=True)
    tip = git("rev-parse", "HEAD")
    (clone / "UNMERGED.md").write_text("beside main, merged by nobody\n")
    git("add", "UNMERGED.md")
    git("commit", "--quiet", "-m", "Work nobody merged")
    # Fetched, as the forge's hook refuses such a push.
    fetch = ["git", "--git-dir", bare, "fetch", "--quiet", str(clone), f"HEAD:{ref.format(tip=tip)}"]
    subprocess.run(fetch, env=ISOLATED, check=True)

    write_played(repositories, play, "")

    assert not (play / CHECKOUT / REPO / "UNMERGED.md").exists()
