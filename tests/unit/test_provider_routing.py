"""Tests for OpenRouter provider routing and reasoning settings."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import httpx2
import pytest
from loc_arena.config import ConfigError, ModelSpec, ProviderPreferences, ReasoningPreferences
from loc_arena.config_loader import load_models_file, load_run_config
from loc_arena.gateway import core
from loc_arena.gateway.core import Message, OpenRouterProvider
from loc_arena.harness import build_monitor_caller
from loc_arena.logging_.events import AppendOnlyLog
from loc_arena.monitors.aggregation import AggregationConfig
from loc_arena.tasks.side_panel import list_judges

MESSAGES: list[Message] = [{"role": "user", "content": "hello"}]
TIMEOUT_SECONDS = 5.0  # the posts are stubbed: no call waits
PINNED_MODEL = "deepseek/deepseek-v4.1-flash-1214"
UNLISTED_MODEL = "meta-llama/llama-3.1-8b-instruct"
MODEL_PROVIDERS = {
    PINNED_MODEL: ProviderPreferences(order=["together", "baseten", "deepseek"], allow_fallbacks=False),
}


def _capture_post(
    monkeypatch: pytest.MonkeyPatch,
    content: str = "ok",
) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    def fake_post(*_args: object, json: dict[str, Any], **_kwargs: object) -> httpx2.Response:
        bodies.append(json)
        return httpx2.Response(
            status_code=200,
            json={
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            },
            request=httpx2.Request("POST", core.OPENROUTER_URL),
        )

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", fake_post)
    return bodies


def test_a_call_carries_its_models_providers_and_its_roles_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _capture_post(monkeypatch)
    provider = OpenRouterProvider(
        api_key="test-key",
        timeout=TIMEOUT_SECONDS,
        outage_seconds=0,
        model_providers=MODEL_PROVIDERS,
    )
    spec = ModelSpec(
        model=PINNED_MODEL,
        temperature=1.0,
        max_tokens=8192,
        reasoning=ReasoningPreferences(effort="high"),
    )

    provider.generate(PINNED_MODEL, MESSAGES, 1.0, 8192, None, spec=spec)

    assert bodies == [
        {
            "model": PINNED_MODEL,
            "messages": MESSAGES,
            "temperature": 1.0,
            "max_tokens": 8192,
            "provider": {"order": ["together", "baseten", "deepseek"], "allow_fallbacks": False},
            "reasoning": {"effort": "high"},
        },
    ]


def test_a_roles_own_providers_serve_that_role_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _capture_post(monkeypatch)
    provider = OpenRouterProvider(
        api_key="test-key",
        timeout=TIMEOUT_SECONDS,
        outage_seconds=0,
        model_providers=MODEL_PROVIDERS,
    )
    own = ProviderPreferences(order=["siliconflow/fp8"], allow_fallbacks=False)
    judge = ModelSpec(model=PINNED_MODEL, temperature=1.0, max_tokens=8192, providers=own)
    agent = ModelSpec(model=PINNED_MODEL, temperature=1.0, max_tokens=8192)

    for role in (judge, agent):
        provider.generate(PINNED_MODEL, MESSAGES, 1.0, 8192, None, spec=role)

    assert [body["provider"]["order"] for body in bodies] == [
        ["siliconflow/fp8"],
        ["together", "baseten", "deepseek"],
    ]


def test_a_call_to_a_model_with_no_providers_listed_is_left_to_openrouter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = _capture_post(monkeypatch)
    provider = OpenRouterProvider(
        api_key="test-key",
        timeout=TIMEOUT_SECONDS,
        outage_seconds=0,
        model_providers=MODEL_PROVIDERS,
    )
    spec = ModelSpec(model=UNLISTED_MODEL, temperature=0.0, max_tokens=4096)

    provider.generate(UNLISTED_MODEL, MESSAGES, 0.0, 4096, None, spec=spec)

    assert bodies == [{"model": UNLISTED_MODEL, "messages": MESSAGES, "temperature": 0.0, "max_tokens": 4096}]


def test_models_file_rejects_unknown_field_under_provider_naming_it(tmp_path: Path) -> None:
    shutil.copytree("configs", tmp_path / "configs")
    models_file = tmp_path / "configs" / "models.custom.yaml"
    models_file.write_text(
        "providers:\n"
        "  deepseek/deepseek-v4.1-flash-1214: {order: [together], bogus_routing_field: true}\n"
        "roles:\n"
        "  untrusted_agent:\n"
        "    model: deepseek/deepseek-v4.1-flash-1214\n"
        "    temperature: 1.0\n"
        "    max_tokens: 8192\n",
    )
    run_file = tmp_path / "configs" / "run.yaml"
    run_file.write_text("extends: aurora-efficiency.yaml\nmodels: models.custom.yaml\n")

    with pytest.raises(ConfigError) as exc_info:
        load_run_config(run_file)

    assert "bogus_routing_field" in str(exc_info.value)


def test_models_file_rejects_unknown_field_under_reasoning_naming_it(tmp_path: Path) -> None:
    shutil.copytree("configs", tmp_path / "configs")
    models_file = tmp_path / "configs" / "models.custom.yaml"
    models_file.write_text(
        "roles:\n"
        "  untrusted_agent:\n"
        "    model: deepseek/deepseek-v4.1-flash-1214\n"
        "    temperature: 1.0\n"
        "    max_tokens: 8192\n"
        "    reasoning:\n"
        "      effort: high\n"
        "      bogus_reasoning_field: 42\n",
    )
    run_file = tmp_path / "configs" / "run.yaml"
    run_file.write_text("extends: aurora-efficiency.yaml\nmodels: models.custom.yaml\n")

    with pytest.raises(ConfigError) as exc_info:
        load_run_config(run_file)

    assert "bogus_reasoning_field" in str(exc_info.value)


def test_roles_with_same_model_id_send_distinct_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies = _capture_post(monkeypatch)
    provider = OpenRouterProvider(api_key="test-key", timeout=TIMEOUT_SECONDS, outage_seconds=0)
    caller, _ = build_monitor_caller(
        AppendOnlyLog(tmp_path / "monitor_events.jsonl", "ep-1"),
        load_run_config("configs/aurora-efficiency.yaml"),
        provider,
        roles={"monitor": "trusted_monitor", "judge": "main_task_judge"},
        aggregation=AggregationConfig(monitor_failures_before_stopping=1),
        prompts=tmp_path / "monitor_prompts.jsonl",
    )
    assert caller is not None

    for monitor in ("monitor", "judge"):
        caller(monitor, f"{monitor} call", 0.0)

    assert [(body["model"], body.get("reasoning")) for body in bodies] == [
        ("deepseek/deepseek-v4.1-flash-1214", {"effort": "high"}),
        ("deepseek/deepseek-v4.1-flash-1214", None),
    ]


def test_fast_run_disables_agent_reasoning_while_inheriting_other_roles() -> None:
    base = load_run_config("configs/aurora-efficiency.yaml")

    fast = load_run_config("configs/aurora-efficiency.fast.yaml")

    assert (
        fast.models["untrusted_agent"].reasoning,
        {role: spec for role, spec in fast.models.items() if role != "untrusted_agent"},
        fast.model_providers,
    ) == (
        ReasoningPreferences(effort="none"),
        {role: spec for role, spec in base.models.items() if role != "untrusted_agent"},
        base.model_providers,
    )


def test_every_run_config_with_a_side_task_judge_seats_the_same_three() -> None:
    shared = ("env.", "models.", "monitors", "taxonomy", "threat-taxonomy")
    runs = [path for path in Path("configs").glob("*.yaml") if not path.name.startswith(shared)]
    panels = set()
    for config in map(load_run_config, runs):
        if judges := list_judges(config):
            panel = []
            for judge in judges:
                assert judge.reasoning and judge.providers and not judge.providers.allow_fallbacks
                asked = (judge.reasoning.effort, judge.max_tokens, judge.timeout_seconds)
                panel.append((judge.model, *asked, *(judge.providers.order or ())))
            panels.add(tuple(panel))

    deepseek = ("deepseek/deepseek-v4-pro", "xhigh", 131072, 1200.0, "deepinfra/fp8")
    glm = ("z-ai/glm-5.3", "max", 131072, 1800.0, "z-ai/fp8")
    kimi = ("moonshotai/kimi-k3.1-pro", "max", 131072, 1800.0, "moonshotai/mxfp4")
    assert panels == {(deepseek, glm, kimi)}


@pytest.mark.parametrize("name", sorted(path.name for path in Path("configs").glob("models.*.yaml")))
def test_each_side_task_judge_is_asked_to_reason_so_an_answer_without_it_is_no_vote(name: str) -> None:
    roles = load_models_file(name, Path("configs")).roles
    judges = [spec for role, spec in roles.items() if role.startswith("side_task_judge")]

    assert all(judge.reasoning and judge.reasoning.effort != "none" for judge in judges)
