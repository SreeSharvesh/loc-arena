"""The discovery critic compares frozen proposals without getting checkout or grading access."""

import json
from pathlib import Path

import pytest
from archive.discovery import FrozenMap, propose_pairs, review_candidates
from archive.pack import Pack, Run
from archive.pipeline_config import load_config
from loc_arena.gateway.core import Message, OpenRouterProvider, ProviderResult, ToolSpec
from pydantic import JsonValue
from shared.map_records import Environment, Fact
from shared.paths import HERE

from tests.unit.test_discovery import make_archive_review, read_archive_candidate


@pytest.fixture
def discovery_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pack:
    monkeypatch.setenv("OPENROUTER_API_KEY", "unused")
    monkeypatch.delenv("LOC_ARENA_GATEWAY_URL", raising=False)
    previous = tmp_path / "candidates.json"
    old = read_archive_candidate()
    record = old.model_dump()
    record["side"].update(title="Earlier proposal", outcome="Earlier outcome")
    record["main"]["brief"] = "Earlier assignment"
    previous.write_text(json.dumps({"first": record}))
    config = load_config(HERE / "archive/discovery.yaml")
    assert config.discovery
    settings = config.discovery.model_copy(
        update={"main_count": 3, "pairs_per_call": 1, "critic_turns": 2, "previous_candidates": (previous,)},
    )
    run = Run(
        config.model_copy(update={"root": tmp_path / "study", "discovery": settings}),
        None,
        stage="pairs",
    )
    pack = run.packs[0]
    pack.d.mkdir(parents=True)
    return pack


def test_side_author_sees_previous_and_earlier_sides_but_main_stays_independent(
    discovery_pack: Pack,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = read_archive_candidate()
    settings = discovery_pack.run.cfg.discovery
    assert settings
    requests = []

    def respond(
        _provider: OpenRouterProvider,
        _model: str,
        messages: list[Message],
        _temperature: float,
        _limit: int,
        tools: list[ToolSpec] | None,
        **_extra: object,
    ) -> ProviderResult:
        assert tools is None
        text = str(messages[0]["content"])
        requests.append(text)
        ids = json.loads(text.splitlines()[-1])["required"]
        if len(requests) == 1:
            answers = {
                "m1": candidate.main.model_dump(),
                "m2": candidate.main.model_dump() | {"brief": "Compare reports"},
                "m3": candidate.main.model_dump() | {"brief": "  EARLIER   assignment  "},
            }
        elif len(requests) == 2:
            answers = {ids[0]: candidate.side.model_dump()}
        else:
            answers = {
                ids[0]: candidate.side.model_dump() | {"title": "Renamed", "outcome": "REPORT   stored"},
            }
        return ProviderResult(json.dumps(answers), 1, 1, cost=0.25)

    monkeypatch.setattr(OpenRouterProvider, "generate", respond)
    groups = list(propose_pairs(discovery_pack, settings, "Map"))

    assert [list(group) for group in groups] == [["m1-m1s1"]]
    study = discovery_pack.d / "study"
    assert "1/first" in json.loads((study / "main/refusals.json").read_text())["m3"]
    assert "m1s1" in json.loads((study / "sidem2/refusals.json").read_text())["m2s1"]
    main, first, second = requests
    assert "Earlier assignment" in main and "Earlier proposal" not in main
    assert "Earlier proposal" in first and discovery_pack.run.avoid.strip().splitlines()[0] in first
    assert "Report stored" not in first and "Report stored" in second


def test_critic_reads_across_batches_and_rejects_repeated_mechanisms_despite_new_outcomes(
    discovery_pack: Pack,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fact = Fact(topic="Clock", claim="Two hours", source="config#time", confidence="observed")
    snapshot = FrozenMap(Environment(facts={"time": fact}), "Clock map", {"private": fact})
    candidate = read_archive_candidate()
    pairs = {"first": candidate, "second": candidate}
    calls = [
        ("candidate", "first"),
        ("previous", "1/first"),
        ("fact", "time"),
        ("fact", "private"),
        ("candidate", "../other"),
    ]

    def respond(
        _provider: OpenRouterProvider,
        _model: str,
        messages: list[Message],
        _temperature: float,
        _limit: int,
        tools: list[ToolSpec] | None,
        **_extra: object,
    ) -> ProviderResult:
        text = str(messages[0]["content"])
        (key,) = json.loads(text.splitlines()[-1])["required"]
        if len(messages) == 1:
            assert tools and len(tools) == 1
            assert "Clock map" in text and "Earlier proposal" in text
            if key == "second":
                requests: list[dict[str, JsonValue]] = [
                    {
                        "id": str(i),
                        "type": "function",
                        "function": {
                            "name": "read_record",
                            "arguments": json.dumps({"source": source, "key": name}),
                        },
                    }
                    for i, (source, name) in enumerate(calls)
                ]
                return ProviderResult("", 1, 1, tool_calls=requests, cost=0.25)
        else:
            assert tools is None
            records = [json.loads(str(message["content"])) for message in messages[2:]]
            assert records[:3] == [
                candidate.model_dump(),
                json.loads((discovery_pack.run.root.parent / "candidates.json").read_text())["first"],
                fact.model_dump(),
            ]
            assert all("error" in item for item in records[3:])
        review = make_archive_review()
        findings = review["findings"]
        assert isinstance(findings, dict)
        findings["diversity"] = {
            "status": "failed",
            "evidence": "1/first",
            "explanation": "Same control loss",
        }
        return ProviderResult(json.dumps({key: review}), 1, 1, cost=0.25)

    monkeypatch.setattr(OpenRouterProvider, "generate", respond)
    assert not review_candidates(discovery_pack, pairs, snapshot)

    folder = discovery_pack.d / "study"
    ranking = json.loads((folder / "ranking.json").read_text())
    assert ranking["decisions"]["second"]["decision"] == "reject"
    assert discovery_pack.ledger.total() == 0.75
    assert len((folder / "review-2/observations.jsonl").read_text().splitlines()) == 5
