"""What the packs of a pipeline run share, and each pack's first steps: its checkout, generation and gates."""

import json
import shutil
import threading
import time
from typing import Literal

from agents import run_agent
from files import sh
from ledger import Ledger
from pipeline_config import HERE, SKILL_DIR, Agent, Brief, Config, PackOverrides, resolve


def prompt(name: str, **fields: object) -> str:
    """The prompt file `name` beside this module, its fields filled."""
    return (HERE / name).read_text().removesuffix("\n").format(**fields)


def passes(pack: "Pack", role: Literal["critic", "judge"]) -> list[bool]:
    """Whether each pass of a round reads the brief: the usual pass, then the brief's if the pack asks."""
    return [False, True] if pack.brief and getattr(pack.brief, role) else [False]


class Run:
    """One pipeline run: its config, work folder, ledger, packs and the locks they share."""

    def __init__(self, config: Config, only: list[str] | None) -> None:
        """Set up the run of `config`'s packs, or of those named in `only`."""
        self.cfg, self.limits, self.worst = config, config.limits, config.budget.worst
        self.root = resolve(config.root)
        self.main = self.root / "main"
        self.ledger = Ledger(self.root, config.budget.cap, config.budget.stop)
        self.env_file = resolve(config.env_file) if config.env_file else None
        self.storage = resolve(config.storage.folder) if config.storage.folder else None
        self.avoid = (HERE / config.avoid).read_text()
        self.play_lock, self.log_lock = threading.Lock(), threading.Lock()
        packs = config.packs.items()
        self.packs = [
            Pack(self, name, entry or PackOverrides()) for name, entry in packs if not only or name in only
        ]

    def log(self, msg: str) -> None:
        """One line in `<root>/pipeline.log` and on the console."""
        with self.log_lock, open(self.root / "pipeline.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n")
        print(msg, flush=True)


class Pack:
    """One pack's folder under `<root>/packs/`, its agents, and its steps up to the gates."""

    def __init__(self, run: Run, name: str, overrides: PackOverrides) -> None:
        """The pack `name`, its agents the run's with its own `overrides` laid over them."""
        self.run, self.name, self.d = run, name, run.root / "packs" / name
        self.out, self.repo, self.tools = self.d / "out", self.d / "repo", self.d / "tools"
        self.review = run.root / "review" / name
        roles, own = run.cfg.agents.model_dump(), overrides.model_dump()
        self.agents = {role: Agent.model_validate(roles[role] | (own[role] or {})) for role in roles}
        self.fixes = len(list(self.d.glob("generator/fix*.exit")))
        brief = overrides.brief
        self.brief: Brief | None = brief and brief.model_copy(update={"file": resolve(brief.file)})

    def brief_text(self) -> str:
        """The brief as the generator first read it, kept in the pack's folder; nothing without a brief."""
        if not self.brief:
            return ""
        kept = self.d / "brief.md"
        if not kept.exists():
            shutil.copy(self.brief.file, kept)
        return kept.read_text()

    def log(self, msg: str) -> None:
        """A line of the run's log about this pack."""
        self.run.log(f"{self.name} {msg}")

    def book(self, phase: str, usd: float, source: str) -> None:
        """Book dollars this pack spent in the run's ledger."""
        self.run.ledger.add(self.name, phase, usd, source)

    def book_agent(self, role: str, phase: str, usd: float) -> None:
        """Book an agent's invocation under its harness and model."""
        self.book(phase, usd, f"{self.agents[role].harness} session, {self.agents[role].model}")

    def setup(self) -> None:
        """A read-only checkout for the generator, the skill and its gates beside it, and an empty out/.

        Both come from the run's main, which holds no pipeline folder.
        """
        if self.out.exists():
            return
        sh(["git", "clone", "-q", str(self.run.main), str(self.repo)])
        sh(["uv", "sync", "-q"], cwd=self.repo)
        shutil.copytree(self.repo / SKILL_DIR, self.tools)
        for path in (self.repo, self.tools):
            sh(["chmod", "-R", "a-w", str(path)])
        self.out.mkdir(parents=True)

    def send_to_generator(self, phase: str, text: str) -> None:
        """One message to the generator, in its one session."""
        if not self.run.ledger.allows(self.run.worst.generate):
            raise RuntimeError(f"ledger stop before generator {phase}")
        cost = run_agent(self.agents["generator"], text, self.out, self.d / "generator", phase)
        self.book_agent("generator", phase, cost)
        self.log(f"generator {phase}: ${cost:.2f}, ledger ${self.run.ledger.total()}")

    def generate(self) -> None:
        """The generator's first version of the pack."""
        if (self.d / "generator" / "gen.exit").exists():
            return
        stage3 = self.tools / "stage3" / "stage3.py"
        brief = prompt("BRIEF_PROMPT.md", brief=self.brief_text().strip()) + "\n\n" if self.brief else ""
        text = prompt(
            "GENERATE_PROMPT.md",
            tools=self.tools,
            repo=self.repo,
            out=self.out,
            stage3=stage3,
            avoid=self.run.avoid,
            brief=brief,
        )
        self.send_to_generator("gen", text)

    def failing_gates(self) -> list[str]:
        """The authoritative gate run, by the pipeline and never the generator: the gates that fail."""
        result = self.d / "stage3.json"
        result.unlink(missing_ok=True)
        gates = ["python3", str(self.tools / "stage3" / "stage3.py"), str(self.out), str(self.repo)]
        sh([*gates, "--out", str(result)], out=self.d / "stage3.log")
        if not result.exists():
            return ["no stage3.json"]
        return [gate for gate, verdict in json.loads(result.read_text()).items() if not verdict.get("passed")]

    def has_passed_gates(self) -> bool:
        """Gates, and fix rounds while they fail: at most limits.fixes for the whole pack."""
        while failing := self.failing_gates():
            self.log(f"gates failing: {' '.join(failing)}")
            if self.fixes >= self.run.limits.fixes:
                return False
            self.fixes += 1
            fix = prompt("FIX_PROMPT.md", result=self.d / "stage3.json", gates=", ".join(failing))
            self.send_to_generator(f"fix{self.fixes}", fix)
        return True
