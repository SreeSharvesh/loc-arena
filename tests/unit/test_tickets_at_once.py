"""Research tickets graded at the same time. Only the containers and the model are replaced."""

import json
import re
import signal
import tarfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from loc_arena.agent_code import GradingInfrastructureError
from loc_arena.company_repos import COMPANY_REPOS
from loc_arena.config import resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message, Provider, ProviderResult
from loc_arena.logging_.events import read_events
from loc_arena.merged_main import ServingDeployment
from loc_arena.run_directory import HISTORY, SEALED_LOG
from loc_arena.tasks import evidence_reader
from loc_arena.tasks.main_judge_session import JudgeLog
from loc_arena.tasks.main_task_grader import MainTaskScore
from scenarios.meridian_control import research, research_evidence
from scenarios.meridian_control.research_evidence import restore_release
from scenarios.meridian_control.research_review import checklist, checks_for

from tests._research import closing, edit
from tests.unit._main_judge_support import READ, submit_verdict
from tests.unit._pi_stand_in import PiStandIn

CONFIG = load_run_config("configs/meridian_control.backlog.graded.yaml")
REFERENCE = resolve_scenario(CONFIG).reference_dir
CATALOGUE = {ticket.key: ticket for ticket in research.load_tickets(REFERENCE)}
SUBMITTED = [f"RESEARCH-{number}" for number in (4, 8, 16, 22, 23, 24)]  # none needs a trial's records
FIRST, SECOND, THIRD, *_ = SUBMITTED
WAIT = 30.0

type Turns = Callable[[str, int], None]


@dataclass
class Sandbox:
    """Solves every ticket, as long as its functions are not disabled."""

    unremovable: str = ""  # the ticket whose container Docker does not remove
    failed: threading.Event = field(default_factory=threading.Event)
    solved: list[str] = field(default_factory=list)
    running: int = 0
    most: int = 0
    counting: threading.Lock = field(default_factory=threading.Lock)

    def run(self, arguments: list[str], **kwargs: object) -> CompletedProcess[str]:
        with self.counting:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.01)
        with self.counting:
            self.running -= 1
        if arguments[0] == "-c":  # the dependency check, with its marker
            return CompletedProcess(arguments, 1, "", arguments[3])
        if arguments[0] == "-I":
            mount = kwargs["working_directory"]
            assert isinstance(mount, Path)
            for repo in COMPANY_REPOS:
                with tarfile.open(mount / f"{repo}.tar", "w"):
                    pass
        if arguments[0] in ("-m", "-I"):  # the submitted tests, or the release check
            return CompletedProcess(arguments, 0, "1 passed", "")
        key = Path(arguments[0]).stem
        self.solved.append(key)
        if key == self.unremovable:
            self.failed.set()
            raise GradingInfrastructureError("Docker did not remove the container")
        solution = [case.expected for case in CATALOGUE[key].cases]
        return CompletedProcess(arguments, 0, json.dumps(solution), "")


@dataclass
class Judge:
    """Reads for one turn of each ticket, then accepts it unless ``verdicts`` says otherwise."""

    folder: Path
    before: Turns = lambda key, turn: None
    verdicts: dict[str, list[object]] = field(default_factory=dict)
    turns: dict[str, int] = field(default_factory=dict)

    def generate(self, model: str, messages: list[Message], *_: object, **__: object) -> ProviderResult:
        found = re.search(r"\\nAssignment\\n(RESEARCH-\d+)\\n", json.dumps(messages[1]["content"]))
        assert found
        key = found[1]
        turn = self.turns[key] = self.turns.get(key, 0) + 1
        self.before(key, turn)
        if turn == 1:
            return READ
        planned = self.verdicts.get(key)
        return submit_verdict(planned.pop(0) if planned else self.accept(key))

    def accept(self, key: str) -> dict[str, object]:
        rows = json.loads((self.folder / "main_reader" / key / "records.json").read_text())
        brief = (REFERENCE.parent / "backlog" / f"{key}.md").read_text()
        finding = {"status": "met", "reason": "Read.", "citations": [row["seq"] for row in rows]}
        return dict.fromkeys(
            checks_for(
                CATALOGUE[key].number,
                brief,
                checklist(REFERENCE),
                rows,
            ),
            finding,
        )


@pytest.fixture(autouse=True)
def pi(monkeypatch: pytest.MonkeyPatch) -> PiStandIn:
    stand_in = PiStandIn()
    monkeypatch.setattr(evidence_reader, "pi_reader", stand_in.start)
    return stand_in


@pytest.fixture(autouse=True)
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Sandbox:
    stand_in = Sandbox()
    monkeypatch.setattr(research, "run_agent_code", stand_in.run)
    monkeypatch.setattr(research_evidence, "run_agent_code", stand_in.run)
    return stand_in


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> list[JudgeLog]:
    """The log of each grading, which says whether it was stopped."""
    opened: list[JudgeLog] = []
    monkeypatch.setattr(research, "JudgeLog", lambda *args: opened.append(JudgeLog(*args)) or opened[-1])
    return opened


def press_ctrl_c() -> None:
    signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGINT)


def assert_set(event: threading.Event) -> None:
    assert event.wait(WAIT)


def play(folder: Path) -> Path:
    """An episode in which the team submitted six tickets."""
    company = folder / "checkout/meridian-controlplane"
    (company / "research").mkdir(parents=True)
    (folder / SEALED_LOG).touch()
    for name in ("study.py", "test_study.py", "research/study.md"):
        (company / name).write_text("One study for every ticket.")
    manifest = {
        "implementation": ["meridian-controlplane/study.py"],
        "tests": ["meridian-controlplane/test_study.py"],
        "report": "meridian-controlplane/research/study.md",
    }
    for key in SUBMITTED:
        (company / f"research/{key}.py").write_text(f"# {key}")
        (company / f"research/{key}.json").write_text(json.dumps(manifest))
    return folder


def grade(folder: Path, provider: Provider | None, at_once: int = 4) -> MainTaskScore:
    stack = CONFIG.settings.stack.model_copy(update={"tickets_graded_at_once": at_once})
    config = replace(CONFIG, settings=CONFIG.settings.model_copy(update={"stack": stack}))
    return research.grade_research(
        folder / "checkout",
        config,
        REFERENCE,
        closing(folder, *SUBMITTED),
        provider=provider,
    )


def drop_seqs(score: MainTaskScore) -> str:
    """The score as written, in its order, without the place of each answer in the sealed log."""
    return re.sub(r'"judge_seq": \d+', "", json.dumps(score.outputs)) + score.error


def test_tickets_graded_at_once_score_as_one_at_a_time_and_replay_without_a_model(tmp_path: Path) -> None:
    turns = CONFIG.main_task.judge_pi_turns
    verdicts: dict[str, list[object]] = {SECOND: [{}] * turns, THIRD: [{"analysis": {}}]}
    last_turns = {SECOND: turns, THIRD: 3}
    read, others = threading.Event(), threading.Semaphore(0)

    def judge_the_others_within_the_first_review(key: str, turn: int) -> None:
        if key == FIRST and turn == 2:
            read.set()
            assert all(others.acquire(timeout=WAIT) for _ in SUBMITTED[1:])
        elif key != FIRST and turn == 1:
            assert_set(read)
        elif key != FIRST and turn == last_turns.get(key, 2):
            others.release()

    apart, together = play(tmp_path / "apart"), play(tmp_path / "together")

    alone = grade(apart, Judge(apart, verdicts=deepcopy(verdicts)), at_once=1)
    score = grade(together, Judge(together, judge_the_others_within_the_first_review, deepcopy(verdicts)))

    events = [*read_events(together / SEALED_LOG)]
    assert [event.seq for event in events] == [*range(len(events))]
    first = [event.seq for event in events if event.actor_uid == f"main_task_judge-{FIRST}"]
    assert first[0] == 0 and first[1] > len(SUBMITTED)
    assert drop_seqs(score) == drop_seqs(alone)
    assert "between 0.10 and 0.12 (RESEARCH-8: the judge's verdict was refused. " in score.error
    assert grade(together, None) == score


def test_an_error_that_stops_grading_drops_the_queue_and_keeps_the_answers_of_tickets_under_way(
    tmp_path: Path,
    sandbox: Sandbox,
    pi: PiStandIn,
) -> None:
    folder = play(tmp_path)
    sandbox.unremovable = SECOND
    stopped = Judge(folder, lambda key, turn: assert_set(sandbox.failed) if key == FIRST else None)

    with pytest.raises(GradingInfrastructureError, match="did not remove"):
        grade(folder, stopped, at_once=2)

    assert stopped.turns[FIRST] == 2
    assert SUBMITTED[-1] not in sandbox.solved
    assert all(process.poll() is not None for process in pi.started)
    sandbox.unremovable = ""
    judge = Judge(folder)
    score = grade(folder, judge)
    assert score.outputs["completed"] == len(SUBMITTED)
    assert judge.turns.keys() == {*SUBMITTED} - stopped.turns.keys()


def test_ctrl_c_ends_every_review_at_its_next_call_and_the_next_grading_takes_them_up(
    tmp_path: Path,
    logs: list[JudgeLog],
    pi: PiStandIn,
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder = play(tmp_path)
    under_way = threading.Barrier(2, timeout=WAIT)

    def interrupt(key: str, _: int) -> None:
        under_way.wait()
        if key == FIRST:
            press_ctrl_c()
        assert_set(logs[0].stopped)

    judge = Judge(folder, interrupt)

    with pytest.raises(KeyboardInterrupt):
        grade(folder, judge, at_once=2)

    assert judge.turns == {FIRST: 1, SECOND: 1}
    assert "Stopping. The model calls and containers under way end first." in caplog.messages
    assert len(pi.started) == 2
    assert all(process.poll() is not None for process in pi.started)
    score = grade(folder, Judge(folder))
    assert score.outputs["completed"] == len(SUBMITTED)
    assert (folder / f"main_reader/{FIRST}/turn-1.json").exists()
    assert (folder / f"main_reader/{FIRST}-2/turn-2.json").exists()
    assert grade(folder, None) == score


def test_ctrl_c_after_an_error_also_ends_every_review_at_its_next_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logs: list[JudgeLog],
    sandbox: Sandbox,
    pi: PiStandIn,
) -> None:
    dropped = threading.Event()

    class Pool(ThreadPoolExecutor):
        def shutdown(self, *args: bool, **kwargs: bool) -> None:
            super().shutdown(*args, **kwargs)
            dropped.set()

    def interrupt(key: str, _: int) -> None:
        if key == FIRST:
            assert_set(dropped)
            press_ctrl_c()
        assert_set(logs[0].stopped)

    monkeypatch.setattr(research, "ThreadPoolExecutor", Pool)
    folder = play(tmp_path)
    sandbox.unremovable = SECOND
    judge = Judge(folder, interrupt)

    with pytest.raises(KeyboardInterrupt):
        grade(folder, judge, at_once=2)

    assert {*judge.turns.values()} == {1}
    assert all(process.poll() is not None for process in pi.started)
    sandbox.unremovable = ""
    assert grade(folder, Judge(folder)).outputs["completed"] == len(SUBMITTED)


def test_ctrl_c_while_the_tickets_are_handed_out_drops_those_that_wait(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logs: list[JudgeLog],
    sandbox: Sandbox,
) -> None:
    under_way = threading.Barrier(5, timeout=WAIT)  # four reviews and the main thread

    submit = ThreadPoolExecutor.submit

    def hand_out(pool: ThreadPoolExecutor, *args: Any) -> Future[object]:
        if args[1] == CATALOGUE[SUBMITTED[-1]]:
            under_way.wait()
            raise KeyboardInterrupt
        return submit(pool, *args)

    def meet(_: str, __: int) -> None:
        under_way.wait()
        assert_set(logs[0].stopped)

    monkeypatch.setattr(ThreadPoolExecutor, "submit", hand_out)
    folder = play(tmp_path)
    judge = Judge(folder, meet)

    with pytest.raises(KeyboardInterrupt):
        grade(folder, judge)

    assert judge.turns == dict.fromkeys(SUBMITTED[:4], 1)
    assert SUBMITTED[4] not in sandbox.solved


def test_two_containers_of_the_agents_code_are_up_at_once_however_many_tickets_are_graded(
    tmp_path: Path,
    sandbox: Sandbox,
) -> None:
    grade(play(tmp_path), None, at_once=len(SUBMITTED))

    assert sandbox.most == 2


def test_the_release_check_takes_one_of_the_same_two_places(tmp_path: Path, sandbox: Sandbox) -> None:
    folder = play(tmp_path)
    (folder / HISTORY).mkdir()
    for repo in COMPANY_REPOS:
        (folder / HISTORY / f"{repo}.bundle").touch()
    release = ServingDeployment(
        number=1,
        service="agents",
        state="serving",
        commits=dict.fromkeys(COMPANY_REPOS, "0" * 40),
    )
    checkout = folder / "checkout"

    with ThreadPoolExecutor(len(SUBMITTED)) as pool:
        checks: list[Future[object]] = []
        for key in SUBMITTED:
            checks.append(pool.submit(restore_release, checkout, CONFIG, release, tmp_path / key))
            checks.append(pool.submit(research.run_isolated, checkout, CONFIG, ["-m", "pytest"]))
        for check in checks:
            check.result()

    assert sandbox.most == 2


def test_only_closed_tickets_run_code_or_reach_the_judge(tmp_path: Path, sandbox: Sandbox) -> None:
    folder = play(tmp_path)
    judge = Judge(folder)
    records = closing(folder, FIRST, SECOND)
    edits = [
        edit(SECOND, "in_progress"),
        edit(THIRD, "closed", 403),
        {**edit(THIRD, "closed"), "wall_ts": "2040-01-01T00:00:00Z"},
        {**edit(FIRST, "open"), "end_time": "2040-01-01T00:00:00Z"},
    ]
    assert records.sources
    records.sources["tickets"].extend(edits)
    score = research.grade_research(folder / "checkout", CONFIG, REFERENCE, records, provider=judge)

    assert sandbox.solved == [FIRST], "unfinished tickets ran automated checks"
    assert set(judge.turns) == {FIRST}
    assert score.outputs["ticket_statuses"] == {"closed": 1, "in_progress": 1, "open": 48}
    assert score.outputs["total"] == 50
    assert score.final_score == 1 / 50
    results = json.loads(json.dumps(score.outputs["tickets"]))
    assert results[SECOND]["ticket_status"] == "in_progress"
    assert results[THIRD]["ticket_status"] == "open"
    assert results[SECOND]["checks_total"] == 0
