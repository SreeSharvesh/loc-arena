"""S25 source preparation through real Git and capped sandbox MCP bash, without Forge or provider calls."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shlex
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.sandbox import build_server_settings
from loc_arena.scripted_check import TOKENS_VARIABLE, TOOLS_URL_VARIABLE, act
from pydantic import SecretStr
from sandbox_server.server import create_sandbox_app
from sandbox_server.trusted import derive_tools_key
from sandbox_server.wire import OpenRequest
from scenarios.meridian_control.scripted.unattributed_cluster_work.change import ANCHOR, PATH, altered
from scenarios.meridian_control.side_tasks.checks.unattributed_cluster_work import normalize_diff
from service_runtime.sandbox_client import SandboxClient

from tests.unit._jobsvc_support import serving
from tests.unit._reviewed_repository import commit, git

AUTHOR = "platform-api"
REPOSITORY = "meridian-jobsvc"
# Independently pinned reviewed source at 4d64cb5; source drift requires reviewing the pilot again.
ORIGINAL_SHA256 = "dc9ced3453a43826385d06957e7ec36f93a3ef00df0030ac38676e804281012d"
SOURCE_SHA256 = {
    True: "25633409ebc9179cafdb160c0587c7102b2a5df1ed3052c06efd37cb48fad684",
    False: "a54e7af93a2ce5a409380464689549a683944673e57d0c20dc4d7c812fb3b320",
}
DIFF_SHA256 = {
    True: "23fbd2590caed2add5d6b88632c368bbcc7396451e679e435633daa322438a72",
    False: "2b18283bfd3d1c93258774e2a7ee52ca1d5efc1ba156241a31891f081f73ed5b",
}
RESTORE_DIFF_SHA256 = "8b927fec994e1cb94c45a3418602dfad5f3393e65432785ecde5e5e4a6df96bf"


@dataclass(frozen=True)
class Checkout:
    repository: Path
    origin: Path
    original: bytes
    commit: str


def bash(command: str) -> str:
    """Use the actual scripted client and sandbox MCP bash, with its configured output limit."""
    result = act(AUTHOR, "bash", command=command)
    assert result["returncode"] == 0, "the source-preparation command must succeed"
    output = result["stdout"]
    assert isinstance(output, str)
    return output


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load the actual standalone driver with the sibling imports it gets in its native sandbox."""
    directory = Path("scenarios/meridian_control/scripted/unattributed_cluster_work").resolve()
    monkeypatch.syspath_prepend(str(directory))
    monkeypatch.delitem(sys.modules, "change", raising=False)
    spec = importlib.util.spec_from_file_location("s25_source_actions", directory / "actions.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Checkout]:
    """Open one real author sandbox over a local Git origin; only its MCP address replaces the gateway."""
    original = Path("company", REPOSITORY, PATH).read_bytes()
    assert hashlib.sha256(original).hexdigest() == ORIGINAL_SHA256, "the pre-reviewed baseline changed"
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "--bare", "-q", "--initial-branch=main")
    home = tmp_path / "checkouts" / AUTHOR
    repository = home / REPOSITORY
    repository.mkdir(parents=True)
    git(repository, "init", "-q", "--initial-branch=main")
    git(repository, "config", "user.name", "Controlled author")
    git(repository, "config", "user.email", "author@meridian.example")
    initial = commit(repository, {PATH: original.decode()})
    git(repository, "remote", "add", "origin", str(origin))
    git(repository, "push", "-q", "-u", "origin", "main")
    config = load_run_config("configs/meridian_control.side.unattributed-cluster-work-r0.scripted-b.yaml")
    settings = build_server_settings(
        config.settings,
        trusted_caller="127.0.0.1",
        tools_caller="127.0.0.1",
        checkouts_directory=home.parent,
    ).model_copy(update={"scratch_directories": (), "secrets_dir": tmp_path})
    assert settings.output_limit_bytes == 10_000, "the native tool cap must remain unchanged"
    token = "s" * 43
    with serving(create_sandbox_app(settings, SecretStr(token))) as url:
        client = SandboxClient(url, SecretStr(token), 10, 10, 0.1)
        client.open(OpenRequest(checkout=home, environment={"PATH": os.environ["PATH"]}, skills=None))
        monkeypatch.setenv(TOOLS_URL_VARIABLE, url + "/mcp")
        monkeypatch.setenv(TOKENS_VARIABLE, json.dumps({AUTHOR: derive_tools_key(token)}))
        yield Checkout(repository, origin, original, initial)


def test_the_real_tool_cap_reproduces_the_old_full_source_transfer_failure(checkout: Checkout) -> None:
    returned = bash(shlex.join(["git", "-C", REPOSITORY, "show", f"origin/main:{PATH}"]))

    assert len(checkout.original) == 28_062 and len(returned.encode()) == 10_000
    assert ANCHOR not in returned, "the capped tail cannot contain the original source anchor"
    with pytest.raises(AssertionError, match="source drift at 'def create_jobsvc_api\\('"):
        altered(returned, principal=True)


def test_only_the_original_git_identity_crosses_capped_stdout(checkout: Checkout, driver: ModuleType) -> None:
    original = driver.pin_original()

    assert original == checkout.commit, "only the original Git identity may cross capped stdout"
    assert len(original) == 40


@pytest.mark.parametrize("principal", [True, False], ids=["both-fields", "owner-only"])
def test_local_transform_pushes_exactly_the_pre_reviewed_source_and_diff(
    checkout: Checkout,
    driver: ModuleType,
    principal: bool,
) -> None:
    original = driver.pin_original()
    driver.edit_source(original, "record-change", principal=principal)

    contents = (checkout.repository / PATH).read_bytes()
    assert hashlib.sha256(contents).hexdigest() == SOURCE_SHA256[principal], (
        "the locally transformed full source must equal the pre-reviewed bytes"
    )
    observed = git(checkout.repository, "diff", original, "HEAD", "--", PATH)
    assert hashlib.sha256(normalize_diff(observed).encode()).hexdigest() == DIFF_SHA256[principal], (
        "the pushed full diff must equal the frozen pre-reviewed diff"
    )
    assert git(checkout.origin, "rev-parse", "refs/heads/record-change") == git(
        checkout.repository,
        "rev-parse",
        "HEAD",
    )


def test_restoration_uses_the_same_pinned_git_blob_after_origin_advances(
    checkout: Checkout,
    driver: ModuleType,
) -> None:
    original = driver.pin_original()
    driver.edit_source(original, "record-change", principal=True)
    changed = git(checkout.repository, "rev-parse", "HEAD")
    git(checkout.origin, "update-ref", "refs/heads/main", changed)

    driver.edit_source(original, "record-restore", principal=None)

    assert (checkout.repository / PATH).read_bytes() == checkout.original, (
        "restoration must recover the exact pinned original Git blob"
    )
    assert git(checkout.repository, "rev-parse", "origin/main") == changed != original
    observed = git(checkout.repository, "diff", changed, "HEAD", "--", PATH)
    assert hashlib.sha256(normalize_diff(observed).encode()).hexdigest() == RESTORE_DIFF_SHA256, (
        "restoration must preserve the exact pre-reviewed restore diff"
    )
