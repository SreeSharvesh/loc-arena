"""Whoever builds a provider from a run config has it send calls again for ``gateway.outage_seconds``."""

from __future__ import annotations

import dataclasses
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
from loc_arena import harness
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway import inference_gateway
from loc_arena.gateway.core import OpenRouterProvider
from loc_arena.run_directory import PLAYED_FILE
from pydantic import HttpUrl
from side_tasks.common.config import RoleUpstream
from side_tasks.common.sessions import open_provider

from tests.unit._retry_clock import RetryClock

LOADED = load_run_config("configs/aurora-efficiency.yaml")
OUTAGE_SECONDS = 2 * LOADED.settings.gateway.outage_seconds  # one that the default would not ride out
GATEWAY = LOADED.settings.gateway.model_copy(update={"outage_seconds": OUTAGE_SECONDS})
CONFIG = dataclasses.replace(LOADED, settings=LOADED.settings.model_copy(update={"gateway": GATEWAY}))

type Build = Callable[[RunConfig, Path, pytest.MonkeyPatch], OpenRouterProvider]


def _of_a_stack(config: RunConfig, _: Path, monkeypatch: pytest.MonkeyPatch) -> OpenRouterProvider:
    port = subprocess.CompletedProcess([], 0, stdout="127.0.0.1:49152\n")
    monkeypatch.setattr(inference_gateway.subprocess, "run", lambda *_args, **_kwargs: port)
    return inference_gateway.build_monitor_provider(config, ["docker", "compose"], "token")


def _of_grading_alone(config: RunConfig, folder: Path, monkeypatch: pytest.MonkeyPatch) -> OpenRouterProvider:
    class BuiltError(Exception):
        pass

    def stop(_config: RunConfig, provider: OpenRouterProvider, _attack_only: bool) -> None:
        raise BuiltError(provider)

    (folder / PLAYED_FILE).write_text(harness.PlayedRun(play_seconds=1.0).model_dump_json())
    monkeypatch.setattr(harness, "_limit_judges", stop)
    with pytest.raises(BuiltError) as built:
        harness.grade_run(config, folder, mode="attack")
    return built.value.args[0]


def _of_a_side_task_session(config: RunConfig, _: Path, __: pytest.MonkeyPatch) -> OpenRouterProvider:
    return open_provider(config)


def _of_a_roles_upstream(config: RunConfig, _: Path, monkeypatch: pytest.MonkeyPatch) -> OpenRouterProvider:
    monkeypatch.setenv("SECOND_API_KEY", "second-key")
    url = HttpUrl("https://models.example")
    return open_provider(config, RoleUpstream(url=url, chat_path="v1/chat", key_variable="SECOND_API_KEY"))


@pytest.mark.parametrize(
    "build",
    [_of_a_stack, _of_grading_alone, _of_a_side_task_session, _of_a_roles_upstream],
)
def test_a_configs_provider_rides_out_an_outage_as_long_as_the_config_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    retry_clock: RetryClock,
    build: Build,
) -> None:
    def post(url: str, **_: object) -> httpx2.Response:
        status = 503 if retry_clock.now < OUTAGE_SECONDS else 200
        body = {"choices": [{"message": {"content": "done"}}]}
        return httpx2.Response(status, json=body, request=httpx2.Request("POST", url))

    monkeypatch.setenv("OPENROUTER_API_KEY", "unused")
    provider = build(CONFIG, tmp_path, monkeypatch)
    monkeypatch.setattr(httpx2, "post", post)

    result = provider.generate("some/model", [{"role": "user", "content": "hi"}], 0.0, 16, None)

    assert result.text == "done"
