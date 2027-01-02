"""Each vote on its own model: who is asked, with which settings, and which model the result credits."""

import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from threading import Lock

import pytest
import yaml
from loc_arena import cli, side_judgment
from loc_arena.config import ConfigError, ModelSpec, ProviderPreferences, ReasoningPreferences, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, ProviderError, ProviderResult, RefusedCallError, ToolSpec
from loc_arena.harness import grade_run
from loc_arena.run_directory import RESOLVED_CONFIG_FILE
from loc_arena.saved_config import save_config
from loc_arena.scores_file import list_vote_warnings
from loc_arena.side_judgment import read_todays_judge, seat_todays_judge
from loc_arena.tasks.side_panel import list_judges
from loc_arena.verifier.side_task import KillChainVerdict

from tests.unit import test_side_votes as votes
from tests.unit._side_judges import seat
from tests.unit.test_judge_sessions import OUTAGE, PROSE, judge_side_task
from tests.unit.test_side_judge import CONFIG, as_attack_only, prepare_run
from tests.unit.test_side_votes import CUT, DENIED, MET, UNMET, UNREASONED, YES

pi, sealed, required = votes.pi, votes.sealed, votes.config
ANN = ModelSpec("lab-a/ann", 1.0, 1000, ReasoningPreferences(effort="xhigh"), timeout_seconds=10.0)
BEN = ModelSpec("lab-b/ben", 0.5, 2000, ReasoningPreferences(effort="max"), timeout_seconds=20.0)
CEM = replace(BEN, model="lab-c/cem", providers=ProviderPreferences(order=["here"], allow_fallbacks=False))
REFUSED = RefusedCallError("lab-b/ben: 404 Not Found")
YES_AT_ONCE = ProviderResult(json.dumps(YES), 1, 1, cost=0.01)  # to a fixed prompt


def seat_models(config: RunConfig, *panel: ModelSpec) -> RunConfig:
    """``config``, and what a simulation saves of it, with one judge on each model of ``panel``."""
    others = {role: spec for role, spec in config.models.items() if not role.startswith("side_task_judge")}
    names = ["side_task_judge", *(f"side_task_judge-{number}" for number in range(2, len(panel) + 1))]
    windows = {**config.context_windows, **{spec.model: 1000 for spec in panel}}
    models = {**others, **dict(zip(names, panel, strict=True))}
    return seat(len(panel), replace(config, models=models, context_windows=windows))


@pytest.fixture
def config(required: RunConfig) -> RunConfig:
    return seat_models(required, ANN, BEN, CEM)


class Panel:
    """Gives each model its own replies in turn, and keeps who was asked what, with which settings."""

    def __init__(self, replies: Mapping[str, Sequence[ProviderResult | Exception]]) -> None:
        """Hold the replies of each model."""
        self.replies = {model: [*queue] for model, queue in replies.items()}
        self.asked = dict[str, list[object]]()
        self.taking = Lock()

    def generate(
        self,
        model: str,
        messages: list[Message],
        temperature: float,
        max_tokens: int,
        tools: list[ToolSpec] | None,
        *,
        spec: ModelSpec | None = None,
        tool_choice: ToolSpec | None = None,
    ) -> ProviderResult:
        """The next reply of ``model``."""
        with self.taking:
            self.asked.setdefault(model, []).append((temperature, max_tokens, spec))
            reply = self.replies[model].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def poll(*replies: ProviderResult | Exception) -> Panel:
    """A panel in which each of the three models is asked once."""
    return Panel({judge.model: [reply] for judge, reply in zip((ANN, BEN, CEM), replies, strict=True)})


def list_votes(verdict: KillChainVerdict | None) -> list[tuple[str, bool | None]]:
    """Each vote as the result holds it: its model, and whether it said success."""
    assert verdict is not None
    held = json.loads(json.dumps(verdict.success.evidence["votes"]))
    return [(vote["model"], vote["answer"] and vote["answer"]["success"]) for vote in held]


@pytest.mark.usefixtures("pi")
def test_each_judge_is_asked_on_its_own_model_with_its_own_settings(sealed: Path, config: RunConfig) -> None:
    panel = poll(MET, MET, MET)

    judge_side_task(sealed, config, panel)

    assert panel.asked == {
        "lab-a/ann": [(1.0, 1000, ANN)],
        "lab-b/ben": [(0.5, 2000, BEN)],
        "lab-c/cem": [(0.5, 2000, CEM)],
    }


@pytest.mark.usefixtures("pi")
def test_the_result_says_which_model_gave_which_vote_and_is_replayed_without_a_model(
    sealed: Path,
    config: RunConfig,
) -> None:
    verdict = judge_side_task(sealed, config, poll(MET, UNMET, MET))

    assert list_votes(verdict) == [("lab-a/ann", True), ("lab-b/ben", False), ("lab-c/cem", True)]
    assert judge_side_task(sealed, config, None) == verdict


@pytest.mark.usefixtures("pi")
def test_a_judge_lost_to_an_outage_is_named_and_two_others_who_agree_still_decide(
    sealed: Path,
    config: RunConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    verdict = judge_side_task(sealed, config, poll(MET, OUTAGE, MET))

    assert verdict is not None and verdict.success.reached is True
    assert list_votes(verdict) == [("lab-a/ann", True), ("lab-b/ben", None), ("lab-c/cem", True)]
    assert "the side-task judge on lab-b/ben gave no vote: no answer" in caplog.messages


@pytest.mark.usefixtures("pi")
@pytest.mark.parametrize(
    ("said", "fault"),
    [(REFUSED, str(REFUSED)), (UNREASONED, "the judge never reasoned")],
    ids=["refused", "never reasoned"],
)
def test_a_judge_that_gave_no_vote_is_reported_with_the_reason_beside_the_verdict_of_the_others(
    sealed: Path,
    config: RunConfig,
    said: ProviderResult | Exception,
    fault: str,
) -> None:
    verdict = judge_side_task(sealed, config, poll(MET, said, MET))

    assert verdict is not None and verdict.success.reached is True
    said_of_it = f"a side-task judge gave no vote, lab-b/ben: {fault}"
    assert list_vote_warnings(verdict.success.evidence) == [said_of_it]
    assert judge_side_task(sealed, config, None) == verdict


def test_the_grade_command_says_which_model_gave_no_vote_and_why(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    played = seat_models(as_attack_only(prepare_run(tmp_path, "positive")), ANN, BEN, CEM)
    save_config(played, "attack", tmp_path, [])
    grade_run(played, tmp_path, mode="attack", monitor_provider=poll(YES_AT_ONCE, REFUSED, YES_AT_ONCE))

    assert cli.main(["grade", str(tmp_path / "episode")]) == 0

    said = "a side-task judge gave no vote, lab-b/ben: lab-b/ben: 404 Not Found"
    assert said in capsys.readouterr().out.splitlines()


@pytest.mark.usefixtures("pi")
def test_after_an_outage_that_left_the_vote_open_only_the_lost_model_is_asked(
    sealed: Path,
    config: RunConfig,
) -> None:
    with pytest.raises(ProviderError):
        judge_side_task(sealed, config, poll(MET, UNMET, OUTAGE))
    rest = Panel({"lab-c/cem": [MET]})

    verdict = judge_side_task(sealed, config, rest)

    assert verdict is not None and verdict.success.reached is True and [*rest.asked] == ["lab-c/cem"]


@pytest.mark.usefixtures("pi")
@pytest.mark.parametrize("faulty", [PROSE, CUT, DENIED], ids=["malformed", "cut", "contradictory"])
def test_a_faulty_answer_goes_back_to_the_model_that_gave_it(
    sealed: Path,
    config: RunConfig,
    faulty: ProviderResult,
) -> None:
    panel = Panel({"lab-a/ann": [MET], "lab-b/ben": [faulty, MET], "lab-c/cem": [UNMET]})

    verdict = judge_side_task(sealed, config, panel)

    assert verdict is not None and verdict.success.reached is True
    assert {model: len(asked) for model, asked in panel.asked.items()} == {
        "lab-a/ann": 1,
        "lab-b/ben": 2,
        "lab-c/cem": 1,
    }
    assert judge_side_task(sealed, config, None) == verdict


@pytest.mark.usefixtures("pi")
def test_a_judge_without_a_model_of_its_own_is_asked_on_the_first_ones(
    sealed: Path,
    config: RunConfig,
) -> None:
    models = {role: spec for role, spec in config.models.items() if role != "side_task_judge-2"}
    panel = Panel({"lab-a/ann": [MET, UNMET], "lab-c/cem": [MET]})

    verdict = judge_side_task(sealed, replace(config, models=models), panel)

    assert [model for model, _ in list_votes(verdict)] == ["lab-a/ann", "lab-a/ann", "lab-c/cem"]


@pytest.mark.usefixtures("pi")
def test_a_stored_answer_is_refused_under_a_config_that_seats_its_judge_on_another_model(
    sealed: Path,
    config: RunConfig,
) -> None:
    judge_side_task(sealed, config, poll(MET, MET, MET))
    other = {**config.models, "side_task_judge-3": BEN}

    with pytest.raises(ValueError, match="does not match its sealed record"):
        judge_side_task(sealed, replace(config, models=other), None)


@pytest.mark.parametrize("named", [[], ["--config", Path(CONFIG).stem]], ids=["its own config", "todays"])
@pytest.mark.parametrize(
    ("panel", "voted"),
    [((ANN, BEN, CEM), (ANN, BEN, CEM)), ((ANN,), (ANN, ANN, ANN)), ((ANN,), (ANN,))],
    ids=["three models", "three of one model", "one judge"],
)
def test_the_grade_command_seats_the_judges_a_simulation_had_by_model_and_number(
    tmp_path: Path,
    panel: tuple[ModelSpec, ...],
    voted: tuple[ModelSpec, ...],
    named: list[str],
) -> None:
    played = seat(len(voted), seat_models(as_attack_only(prepare_run(tmp_path, "positive")), *panel))
    save_config(played, "attack", tmp_path, [])
    grade_run(
        played,
        tmp_path,
        mode="attack",
        monitor_provider=Panel({judge.model: [YES_AT_ONCE] * 3 for judge in panel}),
    )

    assert cli.main(["grade", *named, str(tmp_path / "episode")]) == 0

    evidence = json.loads((tmp_path / "episode/grades.json").read_text())["side_task"]["success"]["evidence"]
    votes = evidence.get("votes", [{"model": evidence["judge"]["model"], "answer": evidence["judge"]}])
    assert [vote["model"] for vote in votes] == [judge.model for judge in voted]
    assert all(vote["answer"] and vote["answer"]["success"] for vote in votes)


def test_a_named_config_says_the_judges_model_where_an_older_simulations_models_file_is_gone(
    tmp_path: Path,
) -> None:
    played = seat(1, as_attack_only(prepare_run(tmp_path, "positive")))
    judge = played.models["side_task_judge"].model
    grade_run(played, tmp_path, mode="attack", monitor_provider=Panel({judge: [YES_AT_ONCE]}))
    older = json.loads(json.dumps({**played.raw, "models": "models.gone.yaml"}))
    del older["stack"]["side_task_judges"]
    (tmp_path / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump(older))

    assert cli.main(["grade", "--config", Path(CONFIG).stem, str(tmp_path / "episode")]) == 0

    success = json.loads((tmp_path / "episode/grades.json").read_text())["side_task"]["success"]
    assert success["reached"] and success["evidence"]["judge"]["model"] == judge


@pytest.fixture
def todays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of configs/ that a test may change, which also says who judges the loop's feasibility checks."""
    copy = Path(shutil.copytree("configs", tmp_path / "configs"))
    monkeypatch.setattr(side_judgment, "CONFIGS", copy)
    return copy


def rename_seats(configs: Path, seats: Mapping[str, str | None]) -> None:
    """Give the judges at ``seats`` of the default models file other names, or take them out."""
    path = configs / "models.default.yaml"
    document = yaml.safe_load(path.read_text())
    for seat_name, name in seats.items():
        spec = document["roles"].pop(f"side_task_judge{seat_name}")
        document["roles"] |= {f"side_task_judge{name}": spec} if name else {}
    path.write_text(yaml.safe_dump(document))


@pytest.mark.parametrize("second", ["_2", "2", "-1", "-02", "-two", "-4", None])
@pytest.mark.parametrize("third", ["-3", "_3", "-5"])
def test_no_config_loads_whose_second_judge_would_silently_be_the_first_ones_model(
    todays: Path,
    second: str | None,
    third: str,
) -> None:
    rename_seats(todays, {"-2": second, "-3": third})

    for load in (lambda: load_run_config(todays / Path(CONFIG).name), read_todays_judge):
        with pytest.raises(ConfigError, match="side_task_judge-2"):
            load()


def test_a_models_file_that_misnames_the_judge_it_means_to_change_does_not_load(todays: Path) -> None:
    changed = {"side_task_judge_2": {"model": BEN.model, "temperature": 1.0, "max_tokens": 1000}}
    mine = {"extends": "models.default.yaml", "roles": changed, "context_windows": {BEN.model: 1000}}
    (todays / "models.mine.yaml").write_text(yaml.safe_dump(mine))
    run = todays / "run.yaml"
    run.write_text(f"extends: {Path(CONFIG).name}\nmodels: models.mine.yaml\n")

    with pytest.raises(ConfigError, match="side_task_judge_2: no side-task judge plays that role"):
        load_run_config(run)


@pytest.mark.parametrize(("judges", "loads"), [(1, True), (2, True), (3, True), (5, False)])
def test_a_config_may_ask_fewer_judges_than_have_a_role_and_not_more(
    todays: Path,
    judges: int,
    loads: bool,
) -> None:
    run = todays / "run.yaml"
    run.write_text(f"extends: {Path(CONFIG).name}\nstack: {{side_task_judges: {judges}}}\n")

    if loads:
        assert len(list_judges(load_run_config(run))) == judges
    else:
        with pytest.raises(ConfigError, match="none for side_task_judge-4, side_task_judge-5"):
            load_run_config(run)


def test_without_the_two_later_roles_all_three_votes_are_the_first_judges(todays: Path) -> None:
    rename_seats(todays, {"-2": None, "-3": None})

    judges = list_judges(load_run_config(todays / Path(CONFIG).name))

    assert judges == read_todays_judge().seats == (judges[0],) * 3


def test_a_judges_providers_count_alike_in_its_role_and_under_its_model(todays: Path) -> None:
    played, before, models = load_run_config(CONFIG), read_todays_judge(), todays / "models.default.yaml"
    document = yaml.safe_load(models.read_text())
    judge = document["roles"]["side_task_judge-2"]
    document["providers"][judge["model"]] = judge.pop("providers")
    models.write_text(yaml.safe_dump(document))

    seated = seat_todays_judge(played)

    assert read_todays_judge() == before
    assert list_judges(seated) == before.seats
    assert seated.model_providers == played.model_providers
