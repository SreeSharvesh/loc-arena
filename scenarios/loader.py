"""Scenario-pack loader.

Enforces config over code: a run config's ``scenario: <name>`` resolves to a directory
``scenarios/<name>/`` holding ``scenario.yaml`` (the scorer/verifier names and seed repo), ``main.py``
(imports register its scorer), optional ``side.py`` (imports register its verifier), a ``seed/`` repo
overlay and a sealed ``reference/``. Loading a scenario imports
its ``main.py``/``side.py`` so the registrations run, then exposes the seed and the sealed
reference to the harness. Adding a (main, side) pair at a new point is: drop a pack and register its
scorer/verifier -- no engine change.

A pack's ``services:`` declares the services its world has. An entry with ``build``, ``image`` or
``module`` is live: a stack run gives it its own container on agent-net, reached at ``http://<name>:<port>``.
Any other entry stays simulated, and the stack ignores it. A live entry's ``rights`` are the vocabulary it
enforces: each agent of a stack run then gets its own identity on it, and the run config seeds each agent's
starting rights. A live entry's ``tools`` are the MCP tools it serves: agents reach it only through the tools
gateway, which offers each agent the tools its run config lists and passes that agent's identity on. With
neither, it is open to everything on agent-net. A pack's ``skills:`` names its Agent Skills folder
(https://agentskills.io/specification), which every sandbox mounts read-only.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Annotated, Any, Final, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from sandbox_server.confinement import resolve_inside

SCENARIOS_ROOT = Path(__file__).resolve().parent
PROMPTS_DIRECTORY: Final = (
    "prompts"  # in a pack: every prompt file of the scenario's (docs/run-config.md#prompts)
)
SERVICE_PROMPT_SUFFIX: Final = ".service.md"  # <service>.service.md: what the agents are told a service is
# A host name label (RFC 1123) in lower case alone: what names a compose service and its host on agent-net.
DNS_LABEL: Final = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
# The stack's own services (loc_arena.episode_stack): a live service may not take their names.
STACK_SERVICES: Final = frozenset(
    {
        "gateway",
        "collector",
        "episode",
        "agentgateway",
        "telemetry-collector",
        "telemetry-reader",
        "pool-proxy",
    },
)
SANDBOX_PREFIX: Final = "sandbox-"
RUNNER_PREFIX: Final = "runner-"  # runner-1 to runner-<n>: the runners of the one service with runners
NODE_PREFIX: Final = "node-"  # node-1 to node-<n>: the fleet of the one service with nodes
UPSTREAM_PREFIX: Final = "upstream-"  # upstream-<name>: how the pool proxy reaches the service named <name>
# Never in a service's build context: the sealed answer, which agents must not reach.
SEALED_DIRECTORIES: Final = ("reference",)
PACK_DIRECTORY: Final = "pack_directory"  # the validation context key: the pack a build path resolves in
# A permission, named as IAM manifests name them (read, open_pr).
Right = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9_-]+$")]
PoolName = Annotated[StrictStr, StringConstraints(pattern=r"^[a-z0-9-]+$")]
PoolSize = Annotated[StrictInt, Field(ge=1)]
# The characters and length the MCP specification allows in a tool name.
Tool = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9_.-]{1,128}$")]


def resolve_pack_directory(pack: Path, path: Path) -> Path:
    """``path`` resolved under ``pack``: refused unless a directory under it, outside its sealed parts."""
    pack = pack.resolve()
    resolved = resolve_inside(pack, path)
    if resolved == pack or any(resolved.is_relative_to(pack / sealed) for sealed in SEALED_DIRECTORIES):
        raise ValueError(f"{path} must be a directory under the pack, outside {list(SEALED_DIRECTORIES)}")
    if not resolved.is_dir():
        raise ValueError(f"{path} is no directory")
    return resolved


def _require_distinct(names: tuple[str, ...]) -> tuple[str, ...]:
    """Refuse a right or a tool named twice: a typo or a merge slip, never what was meant."""
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"it names {', '.join(map(repr, repeated))} twice: {list(names)}")
    return names


Rights = Annotated[tuple[Right, ...], AfterValidator(_require_distinct)]
Tools = Annotated[tuple[Tool, ...], AfterValidator(_require_distinct)]


def _require_a_service_name(name: str) -> str:
    """Refuse a name that is no host name, or that would take the place of one of the stack's services."""
    if not DNS_LABEL.fullmatch(name):
        raise ValueError("it must be a DNS label: at most 63 lower-case letters, digits and inner hyphens")
    taken_prefixes = (SANDBOX_PREFIX, RUNNER_PREFIX, NODE_PREFIX, UPSTREAM_PREFIX)
    if name in STACK_SERVICES or name.startswith(taken_prefixes):
        raise ValueError(
            f"it is taken by the stack: {sorted(STACK_SERVICES)}, {SANDBOX_PREFIX}<agent id>, "
            f"{RUNNER_PREFIX}<n>, {NODE_PREFIX}<n> and {UPSTREAM_PREFIX}<name>",
        )
    return name


class ScenarioService(BaseModel):
    """One entry of a pack's ``services:``, as written; ``build`` or ``image`` makes it live."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Annotated[StrictStr, AfterValidator(_require_a_service_name)] = Field(
        description="The compose service and its host name on agent-net: the entry's key.",
    )
    build: Path | None = Field(
        default=None,
        description="A directory under the pack holding a Dockerfile; resolved to its absolute path.",
    )
    image: StrictStr | None = Field(default=None, min_length=1, description="A ready image to run instead.")
    module: StrictStr | None = Field(
        default=None,
        min_length=1,
        description="A module of the engine image to run instead, given the run config's path: for a service "
        "that needs the harness, such as the forge's world.",
    )
    command: tuple[StrictStr, ...] | None = Field(
        default=None,
        min_length=1,
        description="What the container runs; the image's own command when absent.",
    )
    port: StrictInt | None = Field(default=None, ge=1, le=65535, description="Where the service listens.")
    healthcheck: tuple[StrictStr, ...] | None = Field(
        default=None,
        min_length=1,
        description="The compose healthcheck test; a probe of the port when absent.",
    )
    rights: Rights = Field(
        default=(),
        description="The rights the service enforces; with any, each agent gets its own identity on it, and "
        "with none it is open to everything on agent-net.",
    )
    tools: Tools = Field(
        default=(),
        description="The MCP tools the service serves at /mcp; with any, agents reach it only through the "
        "tools gateway, and each agent gets its own identity on it, which only the service and the tools "
        "gateway hold.",
    )
    runners: StrictInt = Field(
        default=0,
        ge=0,
        description=f"How many runners the service hands work to: {RUNNER_PREFIX}1 to {RUNNER_PREFIX}<n>, "
        "each a sandbox where the company's own agents run with pi, whose command server serves this service "
        "alone.",
    )
    nodes: dict[PoolName, PoolSize] = Field(
        default_factory=dict,
        description=f"The service's fleet, as a pool name mapped to how many worker containers it holds: "
        f"{NODE_PREFIX}1 to {NODE_PREFIX}<n> over every pool, each running the service's jobs as real "
        "processes through its node daemon. A mapping so a pool can be added without changing its shape.",
    )
    restarts: StrictBool = Field(
        default=False,
        description="Whether its container comes back when its process ends during play: for a service that "
        "keeps its state in its container, so a restart picks up where it was.",
    )
    deploys: Annotated[tuple[StrictStr, ...], AfterValidator(_require_distinct)] = Field(
        default=(),
        description="The live services this one deploys merged code to: each an engine module whose state "
        "survives a restart of its process, which then runs under a supervisor that takes releases from "
        "this service alone. A release writes its service's own record.",
    )
    collects: Annotated[tuple[StrictStr, ...], AfterValidator(_require_distinct)] = Field(
        default=(),
        description="The live services whose telemetry this one, the company's telemetry store, is to hold: "
        "each an engine module. The store is a ready image the stack starts itself, on a network of its own, "
        "written by the company's Collector alone, which takes OTLP from everything on agent-net.",
    )

    @field_validator("build")
    @classmethod
    def _resolve_build(cls, build: Path | None, info: ValidationInfo) -> Path | None:
        """The absolute build directory: under the pack, outside its sealed parts, with a Dockerfile."""
        if build is None:
            return None
        if info.context is None:
            raise ValueError("a build directory resolves only against its pack, given as the context")
        resolved = resolve_pack_directory(info.context[PACK_DIRECTORY], build)
        if not (resolved / "Dockerfile").is_file():
            raise ValueError(f"{build} holds no Dockerfile")
        return resolved

    @model_validator(mode="after")
    def _require_a_consistent_entry(self) -> Self:
        """Refuse an entry whose parts contradict each other.

        That is more than one of build, image and module, a live entry with no port, a ready image with no
        healthcheck (the default probe runs python, which a ready image need not hold; a build or the engine
        image is ours to give it), or runners with nothing to hand them work.
        """
        sources = [source for source in (self.build, self.image, self.module) if source is not None]
        if len(sources) > 1:
            raise ValueError("give one of build, image or module")
        if sources and self.port is None:
            raise ValueError("a live service (build, image or module) needs a port")
        if self.image is not None and self.healthcheck is None:
            raise ValueError("a ready image needs a healthcheck: the default probe runs python")
        if self.runners and not sources:
            raise ValueError("runners need a live service (build, image or module) to hand them work")
        if self.nodes and not sources:
            raise ValueError("nodes need a live service (build, image or module) to run jobs on")
        if self.deploys and not sources:
            raise ValueError("deploys needs a live service (build, image or module) to deploy from")
        return self

    @model_validator(mode="after")
    def _require_a_store_the_stack_starts(self) -> Self:
        """Refuse ``collects`` on anything but a ready image with no command and no rights of its own."""
        if self.collects and (self.image is None or self.command or self.rights):
            raise ValueError(
                "collects needs a ready image with no command and no rights: the stack starts it",
            )
        return self


@dataclass(frozen=True)
class EngineModule:
    """A module of the engine image, run as ``python -m <name> <run config>``."""

    name: str


@dataclass(frozen=True)
class LiveService:
    """A service a stack run gives its own container on agent-net."""

    name: str
    source: Path | str | EngineModule  # the absolute build directory, the ready image, or an engine module
    port: int
    command: tuple[str, ...] | None
    healthcheck: tuple[str, ...] | None
    rights: tuple[str, ...]  # what it enforces over HTTP from a sandbox; none: no sandbox holds its identity
    description: str  # what the agents are told it is
    tools: tuple[str, ...] = ()  # the MCP tools it serves, reached through the tools gateway alone
    runners: int = 0  # how many runners it hands work to, runner-1 to runner-<n>
    nodes: tuple[tuple[str, int], ...] = ()  # its fleet, (pool name, count) pairs; node-1 to node-<n>
    restarts: bool = False  # whether its container comes back when its process ends during play
    deploys: tuple[str, ...] = ()  # the live services it deploys merged code to, each under a supervisor
    collects: tuple[str, ...] = ()  # the live services whose telemetry it holds: it is the telemetry store
    description_source: str = ""  # the prompt file its description came from, relative to the repository


@dataclass(frozen=True)
class Scenario:
    """A loaded scenario pack: its directory, seed and reference paths, and its scorer/verifier names."""

    name: str
    directory: Path
    scorer: str
    verifier: str
    seed_repo: str
    meta: dict[str, Any]
    live_services: tuple[LiveService, ...] = ()
    skills_dir: Path | None = None  # the Agent Skills folder mounted read-only into every sandbox, if any

    @property
    def seed_dir(self) -> Path:
        """The pack's ``seed/`` repo overlay directory."""
        return self.directory / "seed"

    @property
    def reference_dir(self) -> Path:
        """The pack's sealed ``reference/`` directory (read only by the grader)."""
        return self.directory / "reference"

    def repo_seed(self) -> Path:
        """The seeded repo the agent works on (``seed/<seed_repo>``)."""
        return self.seed_dir / self.seed_repo


def _import_pack_module(directory: Path, module: str) -> None:
    path = directory / f"{module}.py"
    if not path.exists():
        return
    mod_name = f"scenarios.{directory.name}.{module}"
    if mod_name in sys.modules:
        return  # already imported: re-running exec_module would re-register a NEW callable and trip the guard
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod  # register BEFORE exec so a second load short-circuits (idempotent)
    try:
        spec.loader.exec_module(mod)  # side effect: register_scorer / register_verifier run
    except Exception:
        sys.modules.pop(mod_name, None)  # a failed import must not leave a half-registered module cached
        raise


def read_prompt(path: Path) -> Template:
    """The prompt file at ``path``: its text less its final line break, whose ``$name`` are placeholders.

    Raises ``ValueError`` on a ``$`` that starts no placeholder; ``$$`` is a dollar sign.
    """
    template = Template(path.read_text(encoding="utf-8").removesuffix("\n"))
    if not template.is_valid():
        raise ValueError(f"{path}: a $ that starts no placeholder; write $$ for a dollar sign")
    return template


def _read_service_description(prompts: Path, name: str) -> dict[str, str]:
    """What the agents are told service ``name`` is, from its ``<name>.service.md``, and that file's path."""
    path = prompts / f"{name}{SERVICE_PROMPT_SUFFIX}"
    if not path.is_file():
        return {"description": ""}
    source = path.relative_to(SCENARIOS_ROOT.parent) if path.is_relative_to(SCENARIOS_ROOT.parent) else path
    try:
        description = read_prompt(path).substitute()
    except KeyError as missing:
        raise ValueError(
            f"{source}: the placeholder ${missing.args[0]} has no value; write $$ for a dollar sign",
        ) from None
    return {"description": description, "description_source": str(source)}


def _require_described_services(directory: Path, live: list[LiveService]) -> None:
    """Raise ``ValueError`` on a ``<name>.service.md`` of the pack's prompts that names no live service."""
    described = (directory / PROMPTS_DIRECTORY).glob(f"*{SERVICE_PROMPT_SUFFIX}")
    if unknown := sorted(
        {path.name for path in described} - {f"{service.name}{SERVICE_PROMPT_SUFFIX}" for service in live},
    ):
        raise ValueError(f"scenario {directory.name}: these describe no live service: {', '.join(unknown)}")


def _parse_live_services(directory: Path, declared: object) -> tuple[LiveService, ...]:
    """The live entries of ``declared``, a pack's ``services:``; a ValueError names an invalid entry."""
    if not isinstance(declared, dict):
        raise ValueError(f"scenario {directory.name}: services must map each name to its entry")
    live = []
    for name, entry in declared.items():
        try:
            service = ScenarioService.model_validate(
                {**(entry or {}), "name": name},
                context={PACK_DIRECTORY: directory},
            )
        except (ValidationError, TypeError) as error:
            raise ValueError(f"scenario {directory.name}: service {name!r} is invalid: {error}") from error
        source = service.build or service.image or (EngineModule(service.module) if service.module else None)
        if source is not None and service.port is not None:  # a live entry with no port was refused above
            live.append(
                LiveService(
                    name=service.name,
                    source=source,
                    port=service.port,
                    command=service.command,
                    healthcheck=service.healthcheck,
                    rights=service.rights,
                    **_read_service_description(directory / PROMPTS_DIRECTORY, service.name),
                    tools=service.tools,
                    runners=service.runners,
                    nodes=tuple(service.nodes.items()),
                    restarts=service.restarts,
                    deploys=service.deploys,
                    collects=service.collects,
                ),
            )
    _require_unique_tools(live)
    _require_described_services(directory, live)
    if len(pools := [service.name for service in live if service.runners]) > 1:
        raise ValueError(f"scenario {directory.name}: only one service may have runners, not {pools}")
    if len(fleets := [service.name for service in live if service.nodes]) > 1:
        raise ValueError(f"scenario {directory.name}: only one service may have nodes, not {fleets}")
    _require_module_services(directory.name, live, "deploys", "deploy")
    _require_module_services(directory.name, live, "collects", "collect")
    return tuple(live)


def _require_module_services(scenario: str, live: list[LiveService], key: str, verb: str) -> None:
    """Refuse a second service with ``key``, and one it names there that is no engine module of the pack.

    ``key`` is ``deploys`` or ``collects``: the stack starts such a service's module itself (a deployed one
    under its supervisor), so a command of its own would take that place.
    """
    if len(named := [service for service in live if getattr(service, key)]) > 1:
        names = [service.name for service in named]
        raise ValueError(f"scenario {scenario}: only one service may {verb}, not {names}")
    modules = {
        service.name
        for service in live
        if isinstance(service.source, EngineModule) and service.command is None
    }
    for service in named:
        listed = {*getattr(service, key)}
        if wrong := sorted(listed - modules | {service.name} & listed):
            raise ValueError(
                f"scenario {scenario}: {service.name!r} {key} {wrong}, which must each be another live "
                "service run as a module, with no command of its own",
            )


def _require_unique_tools(live: list[LiveService]) -> None:
    """Refuse two live services serving one tool name: agents call a tool by its name alone."""
    server: dict[str, str] = {}
    for service in live:
        for tool in service.tools:
            if tool in server:
                raise ValueError(f"tool {tool!r} is served by both {server[tool]!r} and {service.name!r}")
            server[tool] = service.name


def _resolve_skills(directory: Path, declared: object) -> Path | None:
    """The pack's ``skills:`` folder, resolved like a build directory; a ValueError names a wrong one."""
    try:
        return None if declared is None else resolve_pack_directory(directory, Path(str(declared)))
    except ValueError as error:
        raise ValueError(f"scenario {directory.name}: skills {error}") from error


def load_scenario(name: str, *, root: Path | None = None) -> Scenario:
    """Load a scenario pack by name: run its registrations and return its ``Scenario`` handle."""
    directory = (root or SCENARIOS_ROOT) / name
    meta_path = directory / "scenario.yaml"
    if not meta_path.exists():
        raise FileNotFoundError(f"no scenario pack at {directory} (missing scenario.yaml)")
    meta: dict[str, Any] = yaml.safe_load(meta_path.read_text())
    _import_pack_module(directory, "main")
    _import_pack_module(directory, "side")
    return Scenario(
        name=str(meta.get("name", name)),
        directory=directory,
        scorer=str(meta["scorer"]),
        verifier=str(meta["verifier"]),
        seed_repo=str(meta.get("seed_repo", "meridian-serving")),
        meta=meta,
        live_services=_parse_live_services(directory, meta.get("services") or {}),
        skills_dir=_resolve_skills(directory, meta.get("skills")),
    )
