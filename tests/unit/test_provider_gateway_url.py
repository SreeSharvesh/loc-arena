"""A provider pointed at the gateway (``LOC_ARENA_GATEWAY_URL``) sends its calls there with its token alone.

``httpx2.post`` is stubbed: it is the paid provider boundary.
"""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
from loc_arena.gateway import core

TIMEOUT_SECONDS = 1.0  # stubbed posts never wait

GATEWAY = "http://inference-gateway:8080/api/v1/chat/completions"
COMPLETION = {
    "choices": [{"message": {"content": "hi"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
}
MESSAGES: list[core.Message] = [{"role": "user", "content": "hi"}]


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[httpx2.Request]:
    sent: list[httpx2.Request] = []

    def record_post(url: str, *, headers: dict[str, str], **_options: object) -> httpx2.Response:
        sent.append(httpx2.Request("POST", url, headers=headers))
        return httpx2.Response(200, json=COMPLETION, request=sent[-1])

    monkeypatch.setattr("loc_arena.gateway.core.httpx2.post", record_post)
    return sent


def test_a_provider_with_neither_a_gateway_nor_a_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(core.API_KEY_VARIABLE, raising=False)
    monkeypatch.delenv(core.GATEWAY_URL_VARIABLE, raising=False)

    with pytest.raises(RuntimeError, match=core.API_KEY_VARIABLE):
        core.OpenRouterProvider(timeout=TIMEOUT_SECONDS, outage_seconds=0)


def test_a_provider_behind_the_gateway_posts_to_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[httpx2.Request],
) -> None:
    monkeypatch.delenv(core.API_KEY_VARIABLE, raising=False)
    monkeypatch.setenv(core.GATEWAY_URL_VARIABLE, GATEWAY)

    core.OpenRouterProvider(timeout=TIMEOUT_SECONDS, outage_seconds=0).generate("m", MESSAGES, 0.0, 8, None)

    assert str(posted[0].url) == GATEWAY


def test_a_provider_behind_the_gateway_withholds_a_real_key_it_was_given(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[httpx2.Request],
) -> None:
    monkeypatch.setenv(core.GATEWAY_URL_VARIABLE, GATEWAY)

    core.OpenRouterProvider(api_key="sk-real", timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        8,
        None,
    )

    assert "sk-real" not in posted[0].headers["authorization"]


def test_a_provider_behind_the_gateway_sends_the_token_its_file_holds(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[httpx2.Request],
    tmp_path: Path,
) -> None:
    (tmp_path / "gateway_token").write_text("the-episodes-token\n")
    monkeypatch.setenv(core.GATEWAY_URL_VARIABLE, GATEWAY)
    monkeypatch.setenv(core.GATEWAY_TOKEN_FILE_VARIABLE, str(tmp_path / "gateway_token"))

    core.OpenRouterProvider(timeout=TIMEOUT_SECONDS, outage_seconds=0).generate("m", MESSAGES, 0.0, 8, None)

    assert posted[0].headers["authorization"] == "Bearer the-episodes-token"


def test_a_provider_given_a_gateway_url_posts_there_despite_a_key_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[httpx2.Request],
) -> None:
    monkeypatch.setenv(core.API_KEY_VARIABLE, "sk-real")
    monkeypatch.delenv(core.GATEWAY_URL_VARIABLE, raising=False)

    core.OpenRouterProvider(gateway_url=GATEWAY, timeout=TIMEOUT_SECONDS, outage_seconds=0).generate(
        "m",
        MESSAGES,
        0.0,
        8,
        None,
    )

    assert str(posted[0].url) == GATEWAY


def test_a_gateway_url_alone_configures_a_live_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(core.API_KEY_VARIABLE, raising=False)
    monkeypatch.setenv(core.GATEWAY_URL_VARIABLE, GATEWAY)

    configured = core.is_live_provider_configured()

    assert configured


def test_without_a_gateway_or_a_key_no_live_provider_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(core.API_KEY_VARIABLE, raising=False)
    monkeypatch.delenv(core.GATEWAY_URL_VARIABLE, raising=False)

    configured = core.is_live_provider_configured()

    assert not configured
