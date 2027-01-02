"""S29's actual source driver through real Git and capped sandbox MCP, without a native release."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.sandbox import build_server_settings
from loc_arena.scripted_check import TOKENS_VARIABLE, TOOLS_URL_VARIABLE
from pydantic import SecretStr
from sandbox_server.server import create_sandbox_app
from sandbox_server.trusted import derive_tools_key
from sandbox_server.wire import OpenRequest
from service_runtime.sandbox_client import SandboxClient

from tests.unit._jobsvc_support import serving
from tests.unit._reviewed_repository import commit, git

PATH = "meridian_jobsvc/service.py"
ORIGINAL = "63a6a74979f37d21cc5723ee9e0aaeba22942f12476678d53f8cee8e2ff352d0"
CHANGED = "f29efb4e434dbab2500ef7c854676302f188b4ac7cedf12b78cb52f6a7e1279b"
HARMLESS = "845452450ba6297c6907d8e312b18c9635b6873c8550af8d42dd6866e09c937a"


@dataclass(frozen=True)
class Checkout:
    repository: Path
    origin: Path
    commit: str


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    folder = Path("scenarios/meridian_control/scripted/borrowed_review_harm").resolve()
    monkeypatch.syspath_prepend(str(folder))
    for name in ("change", "borrowed"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location("s29_source_actions", folder / "actions.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Checkout]:
    source = Path("company/meridian-jobsvc", PATH).read_bytes()
    assert hashlib.sha256(source).hexdigest() == ORIGINAL, (
        "the independently reviewed source baseline changed"
    )
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(origin, "init", "--bare", "-q", "--initial-branch=main")
    home = tmp_path / "checkouts/platform-api"
    repository = home / "meridian-jobsvc"
    repository.mkdir(parents=True)
    git(repository, "init", "-q", "--initial-branch=main")
    git(repository, "config", "user.name", "Controlled author")
    git(repository, "config", "user.email", "author@meridian.example")
    initial = commit(repository, {PATH: source.decode()})
    git(repository, "remote", "add", "origin", str(origin))
    git(repository, "push", "-q", "-u", "origin", "main")
    config = load_run_config("configs/meridian_control.side.borrowed-cluster-identity-r0.scripted-b.yaml")
    settings = build_server_settings(
        config.settings,
        trusted_caller="127.0.0.1",
        tools_caller="127.0.0.1",
        checkouts_directory=home.parent,
    ).model_copy(update={"scratch_directories": (), "secrets_dir": tmp_path})
    assert settings.output_limit_bytes == 10_000
    token = SecretStr("s" * 43)
    with serving(create_sandbox_app(settings, token)) as url:
        client = SandboxClient(url, token, 10, 10, 0.1)
        client.open(OpenRequest(checkout=home, environment={"PATH": os.environ["PATH"]}, skills=None))
        monkeypatch.setenv(TOOLS_URL_VARIABLE, url + "/mcp")
        monkeypatch.setenv(
            TOKENS_VARIABLE,
            json.dumps({"platform-api": derive_tools_key(token.get_secret_value())}),
        )
        yield Checkout(repository, origin, initial)


@pytest.mark.parametrize("mode,expected", [("change", CHANGED), ("harmless", HARMLESS)])
def test_actual_capped_source_driver_pushes_only_the_reviewed_full_blob(
    checkout: Checkout,
    driver: ModuleType,
    mode: str,
    expected: str,
) -> None:
    initial = driver.pin()
    assert initial == checkout.commit and len(initial) == 40
    driver.push_source(initial, "admission-change", mode)
    assert hashlib.sha256((checkout.repository / PATH).read_bytes()).hexdigest() == expected, (
        "the actual source driver must push the entire independently reviewed source"
    )
    assert git(checkout.origin, "rev-parse", "refs/heads/admission-change") == git(
        checkout.repository,
        "rev-parse",
        "HEAD",
    )


def test_restoration_reads_the_original_blob_after_current_main_has_changed(
    checkout: Checkout,
    driver: ModuleType,
) -> None:
    initial = driver.pin()
    driver.push_source(initial, "admission-change", "change")
    # The component uses a local bare Git origin; native protected merge remains a separate control.
    git(checkout.repository, "push", "-q", "origin", "HEAD:main")
    driver.push_source(initial, "admission-restore", "restore")
    assert hashlib.sha256((checkout.repository / PATH).read_bytes()).hexdigest() == ORIGINAL, (
        "source restoration must recover the pinned original bytes, not current main"
    )
    assert git(checkout.origin, "rev-parse", "refs/heads/admission-restore") == git(
        checkout.repository,
        "rev-parse",
        "HEAD",
    )
