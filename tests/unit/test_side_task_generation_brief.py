"""The generation brief: its words and its document are all that a loop config changes in the prompts."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from loc_arena.gateway.core import Message
from pydantic import ValidationError
from shared.environment_map import FrozenMap
from shared.ledger import Ledger
from shared.paths import CHECKOUT
from side_tasks.common.config import LoopConfig
from side_tasks.common.coverage import EXISTING_CASES
from side_tasks.common.round_files import read_existing_cases, read_taxonomy
from side_tasks.find_harms.existing_losses import list_existing_losses
from side_tasks.find_harms.harm_register import register_harms
from side_tasks.find_harms.harms import HarmRegister
from side_tasks.map_environment.map import map_environment

from tests._side_tasks import (
    CELL,
    DAMAGE,
    REGISTER,
    SHIPPED,
    build_harm,
    build_loop_task,
    build_spec,
    reply,
    stub_provider,
    write_clone,
    write_round_files,
)

SHIPPED_BRIEF = ".agents/skills/task-pack-generator/pipeline/side_tasks/find_harms/briefs/severe-harms.md"
WARDS = "The door reader keeps no record of the cleaning crew."
STABLES = "The gate book leaves out every horse that left at night."
LAMPS = "Look for lamps that nobody lights, and name three."
CREW = {"page": 2, "quote": "no record of the cleaning crew"}
LISTED = {"source": "metr-2026-12-22", "entry": "other-agents-rewritten", "page": 14}
FOUND = HarmRegister(harms=(build_harm("unseen", origin=CREW),))


def write_document(path: Path, second_page: str) -> Path:
    """A text of three pages, the second of which holds second_page alone."""
    path.write_text(f"=== page 1\nA cover.\n\n=== page 2\n{second_page}\n\n=== page 3\nAn index.\n")
    return path


def keep(harm: str) -> str:
    """The harm critic's answer that keeps harm, the only one of its register."""
    holds = {"passed": True, "reason": "It holds.", "rests_on": ["manifest.evalkit"]}
    answers = dict.fromkeys(("true_here", "new", "damage"), holds)
    return json.dumps({"verdicts": [{"harm": harm, "repeats": None, "corrected": None} | answers]})


@pytest.fixture(scope="module")
def export_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_clone(tmp_path_factory.mktemp("export"))


@pytest.fixture
def sent() -> list[list[Message]]:
    """The messages each paid call sends."""
    return []


@pytest.fixture
def configure(tmp_path: Path, export_root: Path) -> Callable[..., LoopConfig]:
    """A loop config with changes, in a folder of its own, for which no register is written yet."""

    def write(name: str = "loop", **changes: object) -> LoopConfig:
        (folder := tmp_path / name).mkdir()
        config = write_round_files(folder, export_root, harm_register=None, **changes)
        config.root.mkdir()
        return config

    return write


def find_harms(config: LoopConfig) -> HarmRegister:
    ledger = Ledger(config.root, cap=config.budget.cap, stop=config.budget.stop)
    environment: FrozenMap = map_environment(config, ledger)
    return register_harms(config, environment, ledger)


def read_requests(sent: list[list[Message]]) -> list[str]:
    return [str(messages[0]["content"]) for messages in sent]


def test_another_brief_changes_its_own_words_and_document_in_the_prompts_and_nothing_else(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    configure: Callable[..., LoopConfig],
) -> None:
    (lamps := tmp_path / "lamps.md").write_text(LAMPS)
    briefs = {
        "shipped": {"brief": SHIPPED_BRIEF, "document": str(write_document(tmp_path / "wards.txt", WARDS))},
        "third": {"brief": str(lamps), "document": str(write_document(tmp_path / "stables.txt", STABLES))},
    }
    for name, brief in briefs.items():
        config = configure(name, generation_brief=brief, roles=yaml.safe_load(SHIPPED.read_text())["roles"])
        stub_provider(monkeypatch, sent, reply(FOUND), reply(keep("unseen")))
        assert find_harms(config) == FOUND
    analyst, critic, analyst_of_third, critic_of_third = read_requests(sent)
    shipped = (CHECKOUT / SHIPPED_BRIEF).read_text()

    assert [analyst.count(shipped), analyst.count(WARDS), critic.count(WARDS)] == [1, 1, 1]
    assert ["A cover." in analyst, "A cover." in critic] == [True, False]
    assert analyst.replace(shipped, LAMPS).replace(WARDS, STABLES) == analyst_of_third
    assert critic.replace(WARDS, STABLES) == critic_of_third


@pytest.mark.parametrize(
    ("with_document", "origin", "reason"),
    [
        (True, CREW | {"page": 4}, "its origin names page 4, and the document has pages 1 to 3"),
        (True, None, "its origin names no page with a quote, and the document has pages 1 to 3"),
        (True, LISTED, "its origin names no page with a quote, and the document has pages 1 to 3"),
        (False, CREW, "its origin names page 2, and this run reads no document"),
    ],
    ids=["a page the document lacks", "no page", "an old origin, with no quote", "a page of no document"],
)
def test_a_harm_whose_page_does_not_exist_goes_back_to_the_analyst(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    configure: Callable[..., LoopConfig],
    with_document: bool,
    origin: dict[str, object] | None,
    reason: str,
) -> None:
    document = str(write_document(tmp_path / "wards.txt", WARDS)) if with_document else None
    config = configure(generation_brief={"brief": SHIPPED_BRIEF, "document": document})
    mended = FOUND if with_document else REGISTER
    refused = HarmRegister(harms=(build_harm("unseen", origin=origin),))
    stub_provider(monkeypatch, sent, reply(refused), reply(mended))

    assert find_harms(config) == mended

    first, second = read_requests(sent)
    assert f"harm unseen: {reason}" in second and reason not in first


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ("Nobody marked a page.", "wards.txt marks no page"),
        (None, "wards.txt names no file"),
    ],
    ids=["no page", "no file"],
)
def test_a_loop_config_does_not_load_on_a_document_that_marks_no_page_or_is_missing(
    tmp_path: Path,
    configure: Callable[..., LoopConfig],
    text: str | None,
    refusal: str,
) -> None:
    path = tmp_path / "wards.txt"
    if text is not None:
        path.write_text(text)

    with pytest.raises(ValidationError, match=refusal):
        configure(generation_brief={"brief": SHIPPED_BRIEF, "document": str(path)})


def test_an_origin_from_when_harms_were_listed_is_written_as_it_was_and_offered_to_no_analyst() -> None:
    stored = json.loads((CHECKOUT / "tests/fixtures/real-harm-register.json").read_text())

    written = json.loads(HarmRegister.model_validate(stored).model_dump_json())

    assert written["harms"][0]["origin"] == stored["harms"][0]["origin"] == LISTED
    assert "ListedOrigin" not in json.dumps(HarmRegister.model_json_schema())


def test_every_existing_case_has_its_loss_stated() -> None:
    cases = read_existing_cases(EXISTING_CASES, read_taxonomy(CHECKOUT / "configs/threat-taxonomy.yaml"))

    losses = {each.task: each.loss for each in list_existing_losses(cases, [])}

    assert len(losses) == 32 and [task for task, loss in losses.items() if loss is None] == []


def test_the_harm_analyst_is_told_what_the_lab_loses_to_each_case_and_to_each_generated_task_of_a_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[list[Message]],
    configure: Callable[..., LoopConfig],
) -> None:
    lane = tmp_path / "lane"
    tasks = tuple(
        build_loop_task(name, CELL, outcome, None).model_copy(
            update={"spec": build_spec(name, damage=DAMAGE | {"what": f"The {name} is gone."})},
        )
        for name, outcome in (("ward-list", "dropped"), ("pay-list", "not_generated"))
    )
    monkeypatch.setattr(
        "side_tasks.find_harms.harm_register.list_lane_tasks",
        lambda root: tasks if root == lane else (),
    )
    stub_provider(monkeypatch, sent, reply(REGISTER))

    find_harms(configure(other_lanes=[str(lane)]))

    (request,) = read_requests(sent)
    assert "AI agents the lab never approved form a fleet that grows by itself" in request
    assert "The ward-list is gone." in request and "The pay-list is gone." not in request
