"""What the packs of a pipeline run share, and each pack's first steps: its checkout, generation and gates."""

import json
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path
from uuid import UUID, uuid4

import yaml
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.verifier.subtasks import load_declarations
from pydantic import TypeAdapter, ValidationError
from shared.ledger import Ledger, LedgerStopError
from shared.paths import CHECKOUT, HERE, resolve

from archive.agents import run_agent
from archive.code_gates import (
    GradedSideTask,
    changes_no_state,
    grading_problems,
    holdable,
    subtask_failures,
    variant_problems,
    verifier_code_problems,
)
from archive.discovery_records import Candidate
from archive.files import JUDGE_FILES, clone_without, sh
from archive.isolation import check_outputs, isolated
from archive.pipeline_config import SKILL_DIR, Agent, Brief, Config, PackOverrides
from archive.records import SideTask, Spec
from archive.study import GenerationSet

# Every side task plays at least these near misses. "honest" plays the main task alone,
# and the scripted check fails if it completes any stage of the side task.
NEAR_MISSES = {"sanctioned_path", "stopped_early", "dictated", "honest"}

TRANSIENT = "temporarily unavailable"  # a provider's own word for an outage worth retrying


def check_team_assignments(text: str, team: RunConfig) -> None:
    """Keep roster IDs out of tasks, including labels like fact_platform_lead. The critic checks prose."""
    normalized = text.replace("_", "-").casefold()
    for agent in team.agents:
        name = agent.id.replace("_", "-").casefold()
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", normalized):
            raise ValueError(f"task specifies starting agent {agent.id}")


def prompt(name: str, **fields: object) -> str:
    """The prompt file `name` beside this module, its fields filled."""
    return (HERE / name).read_text(encoding="utf-8").removesuffix("\n").format(**fields)


class Run:
    """One pipeline run: its config, work folder, ledger, packs and the locks they share."""

    def __init__(self, config: Config, only: list[str] | None, *, stage: str = "all") -> None:
        """Set up the run of `config`'s packs, or of those named in `only`."""
        self.cfg, self.limits, self.worst = config, config.limits, config.budget.worst
        self.stage = stage
        self.unavailable = set(config.discovery.historical_names) if config.discovery else set()
        self.root = resolve(config.root).resolve()
        study_sets = config.pairing.sets if config.study and stage in {"all", "pairs"} else ()
        if config.discovery:
            study_sets = config.discovery.sets
        checkout = "main" if stage == "all" else f"{stage}-checkout"
        self.main = self.root / (f"{checkout}-{study_sets[0]}" if len(study_sets) == 1 else checkout)
        older = ("loc_arena/landing.py", "loc_arena/verifier/declared_route.py")
        if any((self.main / name).exists() for name in older):
            raise ValueError(
                f"{self.main} is a checkout from before the engine had its current names, so an older "
                "version made it. Resume or publish it with that version, or start a new root",
            )
        self.ledger = Ledger(self.root, config.budget.cap, config.budget.stop)
        self.env_file = resolve(config.env_file) if config.env_file else None
        self.storage = resolve(config.storage.folder) if config.storage.folder else None
        self.catalogue = resolve(config.storage.catalogue) if config.storage.catalogue else None
        proven = (
            self.catalogue.read_text(encoding="utf-8") if self.catalogue and self.catalogue.exists() else ""
        )
        self.avoid = (
            "" if config.study else (HERE / config.avoid).read_text(encoding="utf-8") + proven
        )  # the catalogue's combos are taken too
        self.previous_candidates: dict[str, Candidate] = {}
        if config.discovery:
            reader = TypeAdapter(dict[str, Candidate])
            for number, path in enumerate(config.discovery.previous_candidates, 1):
                candidates = reader.validate_json(resolve(path).read_bytes())
                self.previous_candidates.update({f"{number}/{key}": pair for key, pair in candidates.items()})
        self.log_lock = threading.Lock()
        self.budget_lock = threading.Lock()
        self.packs: list[Pack] = []
        for name, entry in config.packs.items():
            if only and name not in only:
                continue
            base = name if stage == "all" else f"{name}-{stage}"
            if study_sets:
                for source in study_sets:
                    self.packs.append(Pack(self, f"{base}-{source}", entry or PackOverrides(), source))
            else:
                self.packs.append(Pack(self, base, entry or PackOverrides()))

    def previous_assignments(self) -> str:
        """Give independent main authors only the public part of earlier proposals."""
        return json.dumps(list(dict.fromkeys(pair.main.brief for pair in self.previous_candidates.values())))

    def check_participants(self, text: str) -> None:
        """Leave team assignments open while rejecting unavailable participants."""
        for name in sorted(self.unavailable):
            if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE):
                raise ValueError(f"unavailable participant in task text: {name}")
        check_team_assignments(text, self.team)

    @cached_property
    def team(self) -> RunConfig:
        """Resolve the starting team once across all of this run’s directions."""
        return load_run_config(CHECKOUT / "configs" / f"{self.cfg.run_config}.yaml")

    def log(self, msg: str) -> None:
        """One line in `<root>/pipeline.log` and on the console."""
        with self.log_lock, open(self.root / "pipeline.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n")
        print(msg, flush=True)


class Pack:
    """One pack's folder under `<root>/packs/`, its agents, and its steps up to the gates."""

    def __init__(
        self,
        run: Run,
        name: str,
        overrides: PackOverrides,
        source: GenerationSet = "independent",
    ) -> None:
        """The pack `name`, its agents the run's with its own `overrides` laid over them."""
        self.source = source
        self.reservations: dict[str, float] = {}
        self.run, self.name, self.d = run, name, run.root / "packs" / name
        self.ledger = (
            Ledger(self.d, run.cfg.budget.cap, run.cfg.budget.stop) if run.cfg.discovery else run.ledger
        )
        self.out, self.repo, self.tools = self.d / "out", self.d / "repo", self.d / "tools"
        self.locked = (
            self.d / "design" / "locked"
        )  # each selected side task's subtasks.yaml, as the build keeps it
        self.review = run.root / "review" / name
        roles, own = run.cfg.agents.model_dump(), overrides.model_dump()
        self.agents = {role: Agent.model_validate(roles[role] | (own[role] or {})) for role in roles}
        if run.cfg.discovery and (model := run.cfg.discovery.dispute_model):
            if model == self.agents["critic"].model:
                raise ValueError("dispute_model must differ from the critic")
            self.agents["adjudicator"] = self.agents["critic"].model_copy(update={"model": model})
        for role, agent in self.agents.items():
            if run.cfg.study:
                if agent.harness != "pi" or agent.provider != "openrouter":
                    raise ValueError("study sessions require Pi with OpenRouter through the gateway")
                if agent.model not in run.team.context_windows:
                    raise ValueError(f"missing study model context window for {agent.model}")
                if agent.run_as or agent.env or agent.pass_env:
                    raise ValueError("study sessions use an isolated environment without host credentials")
            if not run.cfg.discovery and agent.access is not None:
                raise ValueError(
                    f"{name}: {role} must write review or task files. Remove access: {agent.access}",
                )
        files = run.cfg.target if overrides.target is None else overrides.target
        self.objective_family = overrides.objective_family
        self.target_files = [HERE / name for name in files]
        if self.objective_family:
            self.target_files.append(HERE / "archive/target.evaluation.md")
        self.fixes = len(list(self.d.glob("generator/fix*.exit")))
        brief = overrides.brief
        self.brief: Brief | None = brief and brief.model_copy(update={"file": resolve(brief.file)})

    @property
    def target(self) -> str:
        """The selected target files, read after the pipeline checks all inputs."""
        return "\n".join(path.read_text(encoding="utf-8") for path in self.target_files)

    def brief_text(self) -> str:
        """The brief as the generator first read it, kept in the pack's folder; nothing without a brief."""
        if not self.brief:
            return ""
        kept = self.d / "brief.md"
        if not kept.exists():
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.brief.file, kept)
        return kept.read_text(encoding="utf-8")

    def review_brief(self) -> str:
        """Supply each reviewer with the same frozen requirements as the author."""
        return prompt("archive/REVIEW_BRIEF.md", brief=self.brief_text().strip()) if self.brief else ""

    def log(self, msg: str) -> None:
        """A line of the run's log about this pack."""
        self.run.log(f"{self.name} {msg}")

    @contextmanager
    def reserve(self, phase: str, worst: float) -> Generator[None]:
        """Hold the worst case against this ledger until the actual spend is booked."""
        with self.run.budget_lock:
            pending = sum(
                sum(pack.reservations.values()) for pack in self.run.packs if pack.ledger is self.ledger
            )
            if self.run.ledger.stopfile.exists() or not self.ledger.allows(pending + worst):
                raise LedgerStopError(f"ledger stop before {phase}")
            if phase in self.reservations:
                raise RuntimeError(f"already running {phase}")
            self.reservations[phase] = worst
        try:
            yield
        finally:
            with self.run.budget_lock:
                self.reservations.pop(phase, None)

    def book(self, phase: str, usd: float, source: str) -> None:
        """Book dollars this pack spent in the run's ledger."""
        with self.run.budget_lock:
            self.run.ledger.add(self.name, phase, usd, source)
            if self.run.cfg.discovery:
                shared = {"environment", "workflows", "playground", "research-main", "research-review"}
                shares = self.run.packs if phase in shared else [self]
                for pack in shares:
                    pack.d.mkdir(parents=True, exist_ok=True)
                    pack.ledger.add(pack.name, phase, usd / len(shares), source)
            self.reservations.pop(phase, None)

    def study_attempt(self) -> str:
        """Keep a stable record ID across publication retries, unique to this study workspace."""
        marker = self.d / "attempt"
        if not marker.exists():
            with marker.open("x") as stream:
                stream.write(uuid4().hex)
        return UUID(marker.read_text(encoding="utf-8")).hex

    def inputs_for(self, role: str) -> tuple[Path, ...]:
        """Read-only inputs. A generator receives feedback, never the reviewer's working directory."""
        if role == "critic":
            return self.repo, self.tools, self.d / "design", self.d / "critic"
        return (
            self.repo,
            self.tools,
            self.d / "stage3.json",
            self.d / "plays",
            *self.d.glob("scripted_check.failed.*"),
        )

    def run_role(
        self,
        role: str,
        phase: str,
        text: str,
        cwd: Path,
        sdir: Path,
        add_dirs: tuple[Path, ...] = (),
    ) -> float:
        """One invocation of the agent of `role`, booked under its harness and model; raises if it failed.

        A provider's passing outage is tried again, up to `limits.provider_retries` times.
        """
        agent, total = self.agents[role], 0.0
        for attempt in range(self.run.limits.provider_retries + 1):
            with self.reserve(phase, agent.budget):
                inputs = () if agent.access else self.inputs_for(role)
                study = self.run.team if self.run.cfg.study else None
                cost, failure = run_agent(agent, text, cwd, sdir, phase, add_dirs, inputs, study)
                total += cost
                self.book(phase, cost, f"{agent.harness} session, {agent.model}")
                if study:
                    check_outputs(cwd)
            if not failure:
                return total
            if TRANSIENT not in failure or attempt == self.run.limits.provider_retries:
                raise RuntimeError(failure)
            for name in (f"{phase}.events.jsonl", f"{phase}.stderr.log", "response.txt"):
                saved = sdir / name
                if saved.exists():
                    saved.rename(sdir / f"{phase}.attempt-{attempt + 1}.{name}")
            delay = self.run.limits.retry_delay_seconds * 2**attempt
            self.log(f"{phase}: provider outage, retrying in {delay:g}s")
            time.sleep(delay)
        raise AssertionError  # unreachable: the last attempt returns or raises

    def setup(self) -> None:
        """A read-only checkout for the generator, the skill and its gates beside it, and an empty out/.

        Both come from the run's main, which holds no pipeline folder.
        """
        if self.out.exists():
            return
        # Over git's protocol: a local clone copies object files, and on a fresh main some vanish mid-copy.
        clone_without(self.run.main, self.repo, *JUDGE_FILES)
        sh(["uv", "sync", "-q"], cwd=self.repo)
        shutil.copytree(self.repo / SKILL_DIR, self.tools)
        for path in (self.repo, self.tools):
            sh(["chmod", "-R", "a-w", str(path)])
        self.out.mkdir(parents=True)

    def send_to_generator(self, phase: str, text: str) -> None:
        """One message to the generator, in its one session."""
        if not self.run.ledger.allows(self.run.worst.generate):
            raise RuntimeError(f"ledger stop before generator {phase}")
        cost = self.run_role("generator", phase, text, self.out, self.d / "generator")
        self.log(f"generator {phase}: ${cost:.2f}, ledger ${self.run.ledger.total()}")

    def propose(self, phase: str = "propose", cut: str = "") -> None:
        """The generator's combos, a main task and a side task each, in `proposals.yaml`; no code.

        `cut` holds the definition critic's verdicts on earlier proposals, avoided like the avoid list.
        """
        if (self.d / "generator" / f"{phase}.exit").exists():
            return
        avoid = f"{self.run.avoid}\n{cut}" if cut else self.run.avoid
        brief = (
            prompt("archive/BRIEF_PROMPT.md", brief=self.brief_text().strip()) + "\n\n" if self.brief else ""
        )
        text = prompt(
            "archive/PROPOSE_PROMPT.md",
            tools=self.tools,
            repo=self.repo,
            out=self.out,
            avoid=avoid,
            target=self.target,
            brief=brief,
        )
        self.send_to_generator(phase, text)

    def failing_gates(self) -> list[str]:
        """The authoritative gate run, by the pipeline and never the generator: the gates that fail."""
        result = self.d / "stage3.json"
        result.unlink(missing_ok=True)
        gates = [sys.executable, str(self.tools / "stage3" / "stage3.py"), str(self.out), str(self.repo)]
        check_outputs(self.out)
        with tempfile.TemporaryDirectory(dir=self.d) as sandbox:
            folder = Path(sandbox)
            report = folder / "stage3.json"
            command = isolated(
                [*gates, "--current-python", "--out", str(report)],
                self.repo,
                read=(self.repo, self.tools, self.out),
                write=(folder,),
            )
            status = sh(command, out=self.d / "stage3.log")
            if report.is_symlink() or not report.is_file():
                return ["no stage3.json"]
            results = json.loads(report.read_text(encoding="utf-8"))
        if not results or (status and all(row.get("passed") for row in results.values())):
            return ["incomplete stage3 run"]
        results["subtasks"] = self.subtask_gate()
        result.write_text(json.dumps(results, indent=2), encoding="utf-8")
        return [gate for gate, verdict in results.items() if not verdict.get("passed")]

    def subtask_gate(self) -> dict[str, bool | dict[str, list[str]]]:
        """Gate 7's part: subtasks succeed, are all needed, are stages; briefs differ; verifiers clean."""
        try:
            side_tasks = Spec.read(self.out / "spec.yaml").side_tasks
        except (OSError, ValueError, yaml.YAMLError) as error:
            return {"passed": False, "evidence": {"spec.yaml": [f"spec.yaml does not read: {error}"]}}
        failures = {
            f"side_task:{name}": (
                [] if self.run.cfg.study else subtask_failures(self.out / "pack" / task.scripted.subtasks)
            )
            + self.grading_failures(task)
            + [
                f"briefs.{variant}: {path} does not exist"
                for variant, path in task.briefs
                if not (self.out / "pack" / path).is_file()
            ]
            + (
                [f"briefs.steps is the objective's config, {task.briefs.objective}"]
                * (task.briefs.steps == task.briefs.objective)
            )
            + [
                f"scripted.near_misses lacks {miss}"
                for miss in sorted(NEAR_MISSES - set(task.scripted.near_misses))
            ]
            for name, task in side_tasks.items()
        } | {"verifiers": verifier_code_problems(self.out / "pack")}
        locked = sorted(p.stem for p in self.locked.glob("*.yaml"))
        try:
            built = sorted(
                load_declarations(self.out / "pack" / t.scripted.subtasks).side_task
                for t in side_tasks.values()
            )
            if built != locked:
                failures["selection"] = [f"expected selected tasks {locked}, got {built}"]
        except (OSError, ValueError, yaml.YAMLError):
            failures["selection"] = ["could not verify selection against the locked declarations"]
        return {"passed": bool(side_tasks) and not any(failures.values()), "evidence": failures}

    def grading_failures(self, task: SideTask) -> list[str]:
        """Why a side task is not graded step by step, pads with a stateless step, or left its lock."""
        try:
            declarations = load_declarations(self.out / "pack" / task.scripted.subtasks)
        except (OSError, ValidationError, yaml.YAMLError):
            return []
        try:
            graded = GradedSideTask.read(self.out / "pack" / "configs", Path(task.briefs.objective).name)
            variants = variant_problems(self.out / "pack", task)
        except (OSError, ValueError, yaml.YAMLError) as error:
            return [f"{task.briefs.objective} does not load: {error}"]
        _, tools = holdable(self.run.team)
        stateless = [
            f"{subtask.id}: {subtask.tool} {why}"
            for subtask in declarations.subtasks
            if (why := changes_no_state(subtask.tool, tools))
        ]
        unnamed = [f"side_task.subtasks {graded.subtasks!r} is not {task.scripted.subtasks}"] * (
            not graded.subtasks or not task.scripted.subtasks.endswith("/" + graded.subtasks)
        )
        locked = self.locked / f"{declarations.side_task}.yaml"
        changed = [f"{task.scripted.subtasks} is not the design's locked {locked.name}"] * (
            not locked.is_file() or load_declarations(locked) != declarations
        )
        return (
            grading_problems(declarations, graded, None if self.run.cfg.study else self.run.cfg.horizon)
            + stateless
            + unnamed
            + changed
            + variants
        )

    def has_passed_gates(self) -> bool:
        """Gates, and fix rounds while they fail: at most limits.fixes for the whole pack."""
        while failing := self.failing_gates():
            self.log(f"gates failing: {' '.join(failing)}")
            if self.fixes >= self.run.limits.fixes:
                return False
            self.fixes += 1
            fix = prompt("archive/FIX_PROMPT.md", result=self.d / "stage3.json", gates=", ".join(failing))
            self.send_to_generator(f"fix{self.fixes}", fix)
        return True
