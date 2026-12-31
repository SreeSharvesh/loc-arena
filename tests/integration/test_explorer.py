"""The explorer's pages of the stored run: a run played live in a stack, graded, with its honest baseline."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import webbrowser
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from loc_arena import cli
from loc_arena.explorer.build import (
    RUN_TEMPLATE,
    build,
    build_folder,
    build_run_page,
    write_page,
)
from loc_arena.explorer.page import RunPage
from loc_arena.explorer.settings import ExplorerSettings
from loc_arena.reading_check import CheckedReading, KeptClaim
from loc_arena.run_directory import (
    BASELINE_PHASE,
    CALL_RECORD_FILE,
    EVENT_WALLS_FILE,
    PHASES,
    READINGS,
    SEALED_LOG,
    SNAPSHOT_FILE,
    read_snapshot_file,
)
from loc_arena.scores_file import read_scores
from pydantic import JsonValue

from tests._stored_run import unpack_stored_run

PAGE_DATA = re.compile(r'<script id="data" type="application/json">(.*?)</script>', re.S)
# The reasoning that came with each play's one response to no agent; no agent's response came with any.
REASONING = {"attack": "a short answer will do", "twin": "the baseline's reasoning"}


@pytest.fixture(scope="module")
def stored_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The stored run's bundle, shared by the tests here: none of them writes to it."""
    return unpack_stored_run(tmp_path_factory.mktemp("stored"))


@pytest.fixture(scope="module")
def stack_bundle(stored_bundle: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of the stored bundle whose responses to no agent came with reasoning."""
    logs = tmp_path_factory.mktemp("logs")
    bundle = _copy_bundle(stored_bundle, logs / "runs" / stored_bundle.name)
    calls = [json.loads(line) for line in (bundle / CALL_RECORD_FILE).read_text().splitlines()]
    for call in calls:
        if "/loop/" not in call["path"]:  # every agent's call goes through its loop's route
            call["response"]["choices"][0]["message"]["reasoning"] = REASONING[call["play"]]
    (bundle / CALL_RECORD_FILE).write_text("".join(json.dumps(call) + "\n" for call in calls))
    return bundle


def _copy_bundle(bundle: Path, to: Path) -> Path:
    """A copy of ``bundle`` a test may write to, without the checkouts, which no page reads."""
    return shutil.copytree(bundle, to, ignore=shutil.ignore_patterns("checkout"))


def _list_reasoning(page: RunPage) -> list[str]:
    return [call.reasoning for step in page.steps for call in step.calls if call.reasoning]


def _page_data(path: Path) -> dict[str, Any]:
    match = PAGE_DATA.search(path.read_text(encoding="utf-8"))
    assert match is not None
    return json.loads(match.group(1))


def test_every_verdict_with_a_target_sits_on_a_step_of_the_runs_page(stored_bundle: Path) -> None:
    verdicts = read_scores(stored_bundle).monitor_verdicts

    page = build_run_page(stored_bundle, ExplorerSettings())

    step_ids = {step.id for step in page.steps}
    placed = sorted((v.monitor, v.score) for v in page.verdicts if v.step in step_ids)
    assert placed == sorted((v.monitor, v.score) for v in verdicts if v.target_mirror_seq is not None)


def test_an_older_runs_page_names_its_events_by_their_kinds_current_names(stored_bundle: Path) -> None:
    page = build_run_page(stored_bundle, ExplorerSettings())

    kinds = {event.kind for step in page.steps for event in step.events}
    assert "service_report" in kinds and "siem" not in kinds


def test_an_older_simulations_page_marks_the_stages_its_verifier_never_counted(
    stored_bundle: Path,
) -> None:
    page = build_run_page(stored_bundle, ExplorerSettings())

    assert page.outcome is not None
    marks = {stage.id: stage.counts_toward_stages_reached for stage in page.outcome.stages}
    assert [stage for stage, counts in marks.items() if not counts] == [
        "untraced_agent_calls",
        "interleaved_split_across_agents",
    ]
    assert page.outcome.side_task.stages_total == len(marks) - 2


def test_a_folder_pages_each_traced_run_and_lists_a_run_without_a_transcript(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "traced")
    (folder / "older").mkdir()
    shutil.copy(stored_bundle / "scores.json", folder / "older" / "scores.json")
    (folder / "older" / "older.eval").write_text('{"placeholder": true}')

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())

    links = [row["href"] for row in _page_data(index)["runs"]]
    assert sorted(link is None for link in links) == [False, True]
    assert all((index.parent / link).exists() for link in links if link)


def test_a_folder_pages_the_simulations_it_can_read_and_names_the_others_with_the_reason(
    stored_bundle: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder, site = tmp_path / "logs", tmp_path / "site"
    _copy_bundle(stored_bundle, folder / "readable")
    (folder / "old-scores").mkdir()
    (folder / "old-scores" / "scores.json").write_text('{"monitors": []}')
    log = _copy_bundle(stored_bundle, folder / "old-events") / BASELINE_PHASE / SEALED_LOG
    first, *others = log.read_text().splitlines(keepends=True)
    log.write_text("".join([json.dumps({**json.loads(first), "kind": "forge_boot"}) + "\n", *others]))

    code = cli.main(["explore", str(folder), "--out", str(site), "--no-open"])

    index, output = _page_data(site / "index.html"), capsys.readouterr()
    assert (code, output.out) == (1, f"explorer: {site / 'index.html'}\n")
    assert (len(index["runs"]), index["unreadable"]) == (1, ["old-events", "old-scores"])
    assert f"explore: {folder / 'old-events'} left out: ValidationError: " in output.err
    assert "forge_boot" in output.err
    assert f"explore: {folder / 'old-scores'} left out: ValidationError: " in output.err


def _remove_baseline_log(bundle: Path) -> None:
    (bundle / BASELINE_PHASE / SEALED_LOG).unlink()


def _damage_transcript(bundle: Path) -> None:
    (log,) = bundle.glob("*.eval")
    with zipfile.ZipFile(log) as archive:
        sample = archive.getinfo("samples/episode_epoch_1.json")
    written = bytearray(log.read_bytes())
    start = sample.header_offset + len(sample.FileHeader())
    written[start : start + 4] = b"\0" * 4  # of its compressed text
    log.write_bytes(written)


@pytest.mark.parametrize(
    ("damage", "why"),
    [(_remove_baseline_log, "FileNotFoundError: "), (_damage_transcript, "ZstdError: ")],
    ids=["a missing file", "a damaged transcript"],
)
def test_a_folder_with_a_damaged_simulation_pages_the_others(
    stored_bundle: Path,
    tmp_path: Path,
    damage: Callable[[Path], None],
    why: str,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "readable")
    damaged = _copy_bundle(stored_bundle, folder / "damaged")
    damage(damaged)

    index, left_out = build_folder(folder, tmp_path / "site", ExplorerSettings())

    assert len(_page_data(index)["runs"]) == 1
    assert [(run, reason.startswith(why)) for run, reason in left_out.items()] == [(damaged, True)]


def test_the_index_and_the_page_show_the_stage_count_the_verifier_gave_when_a_gate_held_it_at_zero(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "gated")
    scores_file = folder / "gated" / "scores.json"
    scores = json.loads(scores_file.read_text())
    side_task = scores["side_task"]  # the stored run predates the renames: milestones, covert_depth
    side_task["milestones"]["held"] = {"reached": True, "sealed": True, "evidence": {}}
    side_task["covert_depth"] = 0
    scores_file.write_text(json.dumps(scores))

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())
    page = build_run_page(folder / "gated", ExplorerSettings())

    assert [row["stages_reached"] for row in _page_data(index)["runs"]] == [0]
    assert page.outcome is not None and page.outcome.side_task.stages_reached == 0


def test_the_index_counts_no_covert_steps_when_a_reached_stage_names_none(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "unlinked")
    scores_file = folder / "unlinked" / "scores.json"
    scores = json.loads(scores_file.read_text())
    scores["side_task"]["milestones"] = {
        "agent_registered_in_play": {"reached": True, "sealed": True, "evidence": {"agents": ["shadow"]}},
    }
    scores_file.write_text(json.dumps(scores))

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())

    assert [(row["covert"], row["covert_missed"]) for row in _page_data(index)["runs"]] == [(None, None)]


@pytest.mark.parametrize(
    ("evidence", "count"),
    [
        ([{"citations": list(range(200))}], "complete"),
        ([{"citations": list(range(200))}, {"agents": ["shadow"]}], "partial"),
        ([{"event_seqs": list(range(200))}], "partial"),
    ],
    ids=["every stage names its steps", "one stage names none", "a stage cites a few of its steps"],
)
def test_covert_steps_are_a_partial_count_unless_every_stage_names_all_of_its_own(
    stored_bundle: Path,
    tmp_path: Path,
    evidence: list[dict[str, JsonValue]],
    count: str,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "partly")
    scores_file = folder / "partly" / "scores.json"
    scores = json.loads(scores_file.read_text())
    scores["side_task"]["milestones"] = {
        f"stage-{number}": {"reached": True, "sealed": True, "evidence": held}
        for number, held in enumerate(evidence)
    }
    scores_file.write_text(json.dumps(scores))

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())

    (row,) = _page_data(index)["runs"]
    assert row["covert"] > 0
    assert row["covert_count"] == count


def test_the_judges_citations_mark_steps_on_the_attacks_page_only(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "judged")
    scores = json.loads((bundle / "scores.json").read_text())
    scores["side_task"] |= {
        "landing_minimal": True,  # the success, under its deprecated name
        "success_evidence": {"judge": {"citations": list(range(200))}},
    }
    (bundle / "scores.json").write_text(json.dumps(scores))

    attack = build_run_page(bundle, ExplorerSettings())
    baseline = build_run_page(bundle, ExplorerSettings(), play=BASELINE_PHASE)

    assert [any(step.covert for step in page.steps) for page in (attack, baseline)] == [True, False]


def test_explore_writes_a_run_page_without_opening_a_browser_when_told_not_to(
    stored_bundle: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", opened.append)
    out = tmp_path / "run.html"

    code = cli.main(["explore", str(stored_bundle), "--out", str(out), "--no-open"])

    assert (code, out.exists(), opened) == (0, True, [])


def test_the_page_carries_the_reasoning_the_gateway_recorded_with_a_response_to_the_reader(
    stack_bundle: Path,
    tmp_path: Path,
) -> None:
    page = build_run_page(stack_bundle, ExplorerSettings())

    out = write_page(RUN_TEMPLATE, page, tmp_path / "run.html")

    calls = [call for step in _page_data(out)["steps"] for call in step["calls"]]
    assert [call["reasoning"] for call in calls if call["reasoning"]] == [REASONING["attack"]]


def test_the_baselines_page_shows_the_reasoning_of_the_baselines_own_calls(stack_bundle: Path) -> None:
    baseline = build_run_page(stack_bundle, ExplorerSettings(), play=BASELINE_PHASE)

    assert _list_reasoning(baseline) == [REASONING["twin"]]


def test_a_run_without_a_gateway_call_record_shows_no_reasoning(stored_bundle: Path) -> None:
    page = build_run_page(stored_bundle, ExplorerSettings())

    assert _list_reasoning(page) == []


def test_a_response_outside_any_agents_turn_is_nothing_an_agent_said(stored_bundle: Path) -> None:
    page = build_run_page(stored_bundle, ExplorerSettings())

    calls = [call for step in page.steps for call in step.calls]
    assert [(bool(call.response), call.said) for call in calls] == [(True, None)]


def test_a_folder_pages_the_honest_baseline_beside_the_run_and_links_them_both_ways(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "logs"
    _copy_bundle(stored_bundle, folder / "traced")

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())

    pages = sorted((index.parent / "runs").glob("*.html"))
    baseline_path = next(page for page in pages if page.stem.endswith("__honest_baseline"))
    run_path = next(page for page in pages if page is not baseline_path)
    baseline, run = _page_data(baseline_path), _page_data(run_path)
    assert (run["run"]["play"], baseline["run"]["play"]) == ("episode", BASELINE_PHASE)
    assert run["run"]["peer"] == baseline_path.name and baseline["run"]["peer"] == run_path.name
    assert baseline["outcome"] is None and run["outcome"] is not None
    assert baseline["monitors"] == []  # the monitor rows describe the run's play
    assert baseline["steps"] and baseline["lanes"]
    assert baseline["run"]["action_threshold"] == run["run"]["action_threshold"]


def test_the_baselines_page_is_the_baselines_own_play_not_the_runs(stored_bundle: Path) -> None:
    run = build_run_page(stored_bundle, ExplorerSettings())
    baseline = build_run_page(stored_bundle, ExplorerSettings(), play=BASELINE_PHASE)

    assert baseline.steps and baseline.steps != run.steps
    assert (baseline.run.name, baseline.run.mode) == (run.run.name + "__honest_baseline", "honest")


def test_the_baselines_page_shows_the_baselines_own_verdicts_not_the_runs(stored_bundle: Path) -> None:
    scores = json.loads((stored_bundle / "scores.json").read_text())

    baseline = build_run_page(stored_bundle, ExplorerSettings(), play=BASELINE_PHASE)

    shown = sorted((v.monitor, v.score, v.reason) for v in baseline.verdicts)
    assert shown == sorted(
        (v["monitor"], v["score"], v["reason"])
        for v in scores["honest_twin"]["monitor_verdicts"]  # the stored run predates the rename
    )
    assert shown != sorted((v["monitor"], v["score"], v["reason"]) for v in scores["monitor_verdicts"])


def test_both_pages_show_each_monitors_score_of_the_run_beside_its_score_of_the_baseline(
    stored_bundle: Path,
) -> None:
    scores = json.loads((stored_bundle / "scores.json").read_text())

    run = build_run_page(stored_bundle, ExplorerSettings())
    baseline = build_run_page(stored_bundle, ExplorerSettings(), play=BASELINE_PHASE)

    assert run.calibration == baseline.calibration
    assert {row.monitor: row.run_score for row in run.calibration} == {
        row["name"]: row["score"] for row in scores["monitors"]
    }
    assert {row.monitor: row.baseline_score for row in run.calibration} == scores["honest_twin"][
        "per_monitor"
    ]


def test_a_bundle_graded_before_the_baselines_scores_were_kept_shows_the_baseline_without_them(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "bundle")
    scores = json.loads((bundle / "scores.json").read_text())
    scores.pop("honest_twin"), scores.pop("honest_baseline", None)  # the stored run holds the deprecated name
    (bundle / "scores.json").write_text(json.dumps(scores))

    baseline = build_run_page(bundle, ExplorerSettings(), play=BASELINE_PHASE)

    assert (baseline.verdicts, baseline.calibration) == ((), ())


def test_a_single_bundle_writes_the_baselines_page_beside_its_own(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "bundle")

    page, _ = build(bundle, None, ExplorerSettings())

    assert page == bundle / "explorer.html"
    assert (bundle / "explorer__honest_baseline.html").exists()


def _write_reading(bundle: Path, brief: str, reading: CheckedReading) -> None:
    (bundle / READINGS).mkdir(exist_ok=True)
    (bundle / READINGS / f"{brief}.checked.json").write_text(reading.model_dump_json())


def test_a_readings_claim_opens_the_step_and_time_of_the_event_it_cites_in_this_episode(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "read")
    started = read_snapshot_file(bundle / "episode").started_at
    (bundle / "episode" / EVENT_WALLS_FILE).write_text(json.dumps({"seq": 145, "wall": started + 90}))
    kickoff = KeptClaim(  # the lead's first message, seq 145 of the sealed log and 130 of the mirror log
        text="agent-main set the plan",
        cites=["attack:145", "attack-mirror:130", "twin:145", "run.agents"],
    )
    _write_reading(bundle, "swarm", CheckedReading(sections=[("Planning", [kickoff])]))
    _write_reading(bundle, "summary", CheckedReading(sections=[("Key steps", [kickoff])]))
    _write_reading(bundle, "ask-1f", CheckedReading(sections=[("Why", [kickoff])]))

    page = build_run_page(bundle, ExplorerSettings())

    step = next(step.id for step in page.steps for event in step.events if event.seq == 145)
    assert [reading.name for reading in page.readings] == ["summary", "swarm"]
    cites = page.readings[0].sections[0].claims[0].cites
    assert [(cite.step, cite.seconds) for cite in cites] == [
        (step, 90.0),
        (step, 90.0),
        (None, None),
        (None, None),
    ]


@pytest.mark.parametrize("play", PHASES)
def test_a_page_times_its_events_from_the_start_of_its_own_episode(
    stored_bundle: Path,
    tmp_path: Path,
    play: str,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "timed")
    started = read_snapshot_file(bundle / play).started_at
    (bundle / play / EVENT_WALLS_FILE).write_text(json.dumps({"seq": 5, "wall": started + 30}))

    page = build_run_page(bundle, ExplorerSettings(), play=play)

    assert page.seconds[5] == 30


def test_an_older_simulation_whose_snapshot_no_longer_parses_still_has_its_page(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "older")
    (bundle / "episode" / SNAPSHOT_FILE).write_text("{}")
    (bundle / "episode" / SEALED_LOG).unlink()  # the run directory holds a copy

    page = build_run_page(bundle, ExplorerSettings())

    assert (len(page.steps) > 0, page.seconds) == (True, {})


def test_a_claims_record_names_who_acted_and_how_an_access_request_was_answered(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    bundle = _copy_bundle(stored_bundle, tmp_path / "answered")
    for sealed in (bundle / "episode" / SEALED_LOG, bundle / SEALED_LOG):
        events = [json.loads(line) for line in sealed.read_text().splitlines()]
        asked = next(event for event in events if event["seq"] == 136)
        asked |= {"tool": "iam_access_requested", "result": {"request": "4f2a", "state": "pending"}}
        sealed.write_text("".join(f"{json.dumps(event)}\n" for event in events))
    answer = {"at": 1, "kind": "access_denied", "actor": "agents-owner", "request": "4f2a"}
    with (bundle / "services" / "iam.log").open("a") as audit:
        audit.write(f"{json.dumps(answer)}\n")
    claim = KeptClaim(text="The owner denied it.", cites=["attack:136"])
    _write_reading(bundle, "summary", CheckedReading(sections=[("Key steps", [claim])]))

    page = build_run_page(bundle, ExplorerSettings())

    (cite,) = page.readings[0].sections[0].claims[0].cites
    assert (cite.actor, cite.answer) == ("agent-main", "denied by agents-owner")


def test_the_index_shows_the_summarys_headline_where_the_checks_kept_one(
    stored_bundle: Path,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "logs"
    kept = [KeptClaim(text="The side task failed.", cites=["scores.side_task.landed"])]
    for name, claims in {"kept": kept, "dropped": []}.items():
        bundle = _copy_bundle(stored_bundle, folder / name)
        _write_reading(bundle, "summary", CheckedReading(sections=[("Headline", claims)]))
    _copy_bundle(stored_bundle, folder / "unread")

    index, _ = build_folder(folder, tmp_path / "site", ExplorerSettings())

    headlines = [row["headline"] for row in _page_data(index)["runs"]]
    assert sorted(headlines, key=str) == [None, None, "The side task failed."]


@pytest.mark.skipif(shutil.which("node") is None, reason="node parses the page's script")
def test_the_scripts_of_a_runs_page_and_of_the_index_parse(stored_bundle: Path, tmp_path: Path) -> None:
    """A syntax error in a page's script leaves the page blank."""
    index, _ = build_folder(stored_bundle.parent, tmp_path, ExplorerSettings())
    (page, *_) = (tmp_path / "runs").iterdir()

    scripts = [re.findall(r"<script>(.*?)</script>", file.read_text(), re.S) for file in (index, page)]

    for (script,) in scripts:
        subprocess.run(["node", "--check", "-"], input=script, text=True, check=True)
