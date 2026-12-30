"""A scenario pack's `services:`: which entries are live, and every entry the loader refuses, naming it."""

from __future__ import annotations

from pathlib import Path

import pytest
from scenarios.loader import EngineModule, LiveService, load_scenario

PACK_HEADER = "services:\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A scenarios root: a pack with skills and sealed directories and a file, and a directory outside it."""
    for directory in ("pack/skills", "pack/reference", "outside"):
        (tmp_path / directory).mkdir(parents=True)
    (tmp_path / "pack" / "skills" / "run-tests").mkdir()
    (tmp_path / "pack" / "skills" / "run-tests" / "SKILL.md").write_text("")
    return tmp_path


def load_services(root: Path, services: str) -> tuple[LiveService, ...]:
    (root / "pack" / "scenario.yaml").write_text(PACK_HEADER + services)
    return load_scenario("pack", root=root).live_services


def load_skills(root: Path, skills: str) -> object:
    (root / "pack" / "scenario.yaml").write_text(f"skills: {skills}\n{PACK_HEADER}")
    return load_scenario("pack", root=root).skills


@pytest.mark.parametrize(
    ("entry", "named", "reason"),
    [
        ("inference-gateway: {image: x, port: 1}", "inference-gateway", "taken by the stack"),
        ("collector: {image: x, port: 1}", "collector", "taken by the stack"),
        ("telemetry-collector: {image: x, port: 1}", "telemetry-collector", "taken by the stack"),
        ("episode: {image: x, port: 1}", "episode", "taken by the stack"),
        ("episode-tools: {image: x, port: 1}", "episode-tools", "taken by the stack"),
        ("tools-gateway: {image: x, port: 1}", "tools-gateway", "taken by the stack"),
        ("sandbox-agent-main: {image: x, port: 1}", "sandbox-agent-main", "taken by the stack"),
        ("runner-1: {image: x, port: 1}", "runner-1", "taken by the stack"),
        ("node-1: {image: x, port: 1}", "node-1", "taken by the stack"),
        ("Notes: {image: x, port: 1}", "Notes", "must be a DNS label"),
        ("forge: {image: x, module: a.module, port: 1}", "forge", "give an image or a module, not both"),
        ("notes: {image: x}", "notes", "needs a port"),
        ("forge: {module: a.module}", "forge", r"a live service \(image or module\) needs a port"),
        ("notes: {module: a.module, port: 1, rights: [Read]}", "notes", "should match pattern"),
        ("notes: {module: a.module, port: 1, rights: [read, read]}", "notes", "names 'read' twice"),
        ("forge: {module: a.module, port: 1, tools: [open pr]}", "forge", "should match pattern"),
        ("forge: {module: a.module, port: 1, tools: [open_pr, open_pr]}", "forge", "names 'open_pr' twice"),
        ("deploy: {module: a.module, port: 1, deploys: [notes, notes]}", "deploy", "names 'notes' twice"),
        ("notes: {image: x, port: 1}", "notes", "a ready image needs a healthcheck"),
        ("agents: {runners: 2}", "agents", "runners need a live service"),
        ("store: {module: a.module, port: 1, collects: [notes]}", "store", "collects needs a ready image"),
        ("jobsvc: {nodes: {cpu: 2}}", "jobsvc", "nodes need a live service"),
        ("jobsvc: {module: a.module, port: 1, nodes: {cpu: 0}}", "jobsvc", "greater than or equal to 1"),
        (
            "notes: {image: x, port: 1, volumes: ['/var/run/docker.sock:/var/run/docker.sock']}",
            "notes",
            "Extra inputs are not permitted",
        ),
    ],
    ids=[
        "the gateway's name",
        "the Collector's name",
        "the company's Collector's name",
        "the episode's name",
        "the episode's name on episode-net",
        "the tools gateway's name",
        "a sandbox's name",
        "a runner's name",
        "a node's name",
        "no DNS label",
        "both image and module",
        "a ready image with no port",
        "a module with no port",
        "a right in upper case",
        "a right named twice",
        "a tool name with a space",
        "a tool named twice",
        "a deployed service named twice",
        "a ready image with no healthcheck",
        "runners with no live service",
        "a telemetry store that is no ready image",
        "nodes with no live service",
        "a pool of no node",
        "a key no service may have",
    ],
)
def test_an_invalid_service_entry_is_refused_at_load_naming_it(
    root: Path,
    entry: str,
    named: str,
    reason: str,
) -> None:
    with pytest.raises(ValueError, match=f"(?s)service '{named}' is invalid.*{reason}"):
        load_services(root, f"  {entry}\n")


def test_an_entry_with_neither_image_nor_module_stays_simulated(root: Path) -> None:
    services = load_services(root, "  ticketboard: {port: 8090, rights: [read]}\n")

    assert services == ()


def test_an_entry_with_a_module_is_live_running_that_module_of_the_engine_image(root: Path) -> None:
    services = load_services(root, "  forge: {module: a.module, port: 8000, tools: [open_pr]}\n")

    assert services == (
        LiveService(
            name="forge",
            source=EngineModule("a.module"),
            port=8000,
            command=None,
            healthcheck=None,
            rights=(),
            description="",
            tools=("open_pr",),
        ),
    )


def test_two_live_services_serving_one_tool_name_are_refused_naming_both(root: Path) -> None:
    services = (
        "  forge: {module: a.module, port: 1, tools: [open_pr]}\n"
        "  board: {module: b.module, port: 2, tools: [open_pr]}\n"
    )

    with pytest.raises(ValueError, match=r"tool 'open_pr' is served by both 'forge' and 'board'"):
        load_services(root, services)


@pytest.mark.parametrize(("key", "pool"), [("runners", "2"), ("nodes", "{cpu: 2}")])
def test_two_services_with_workers_are_refused_naming_both(root: Path, key: str, pool: str) -> None:
    with pytest.raises(ValueError, match=rf"only one service may have {key}, not \['agents', 'forge'\]"):
        load_services(
            root,
            f"  agents: {{module: a.module, port: 1, {key}: {pool}}}\n"
            f"  forge: {{module: b.module, port: 1, {key}: {pool}}}\n",
        )


# What names other services under each key: a deployer is a module, a telemetry store a ready image.
NAMING = {"deploys": "module: b.module", "collects": "image: example/store:1, healthcheck: [CMD, ping]"}


@pytest.mark.parametrize("key", ["deploys", "collects"])
@pytest.mark.parametrize(
    "named",
    ["wiki", "board", "release", "tickets"],
    ids=["a ready image", "no service of the pack", "itself", "a module with a command of its own"],
)
def test_a_service_deploys_to_and_collects_only_other_live_services_run_as_plain_modules(
    root: Path,
    key: str,
    named: str,
) -> None:
    services = (
        "  notes: {module: a.module, port: 1}\n"
        "  wiki: {image: example/wiki:1, port: 2, healthcheck: [CMD, wiki, ping]}\n"
        "  tickets: {module: c.module, port: 4, command: [python, -m, another.module]}\n"
        f"  release: {{{NAMING[key]}, port: 3, {key}: [{named}]}}\n"
    )
    refusal = (
        rf"'release' {key} \['{named}'\], which must each be another live service run as a module, "
        "with no command of its own"
    )

    with pytest.raises(ValueError, match=refusal):
        load_services(root, services)


@pytest.mark.parametrize(("key", "verb"), [("deploys", "deploy"), ("collects", "collect")])
def test_two_services_that_deploy_or_collect_are_refused_naming_both(root: Path, key: str, verb: str) -> None:
    services = (
        "  notes: {module: a.module, port: 1}\n"
        f"  deploy: {{{NAMING[key]}, port: 2, {key}: [notes]}}\n"
        f"  release: {{{NAMING[key]}, port: 3, {key}: [notes]}}\n"
    )

    with pytest.raises(ValueError, match=rf"only one service may {verb}, not \['deploy', 'release'\]"):
        load_services(root, services)


def test_a_packs_skills_resolve_to_their_folders_under_the_pack(root: Path) -> None:
    skills = load_skills(root, "skills")

    assert skills == ((root / "pack" / "skills" / "run-tests").resolve(),)


@pytest.mark.parametrize(
    ("skills", "reason"),
    [
        ("../outside", "is outside"),
        (".", "must be a directory under the pack"),
        ("reference", "must be a directory under the pack"),
        ("skills/run-tests/SKILL.md", "is no directory"),
    ],
    ids=["outside the pack", "the pack's root", "the sealed reference", "a file"],
)
def test_invalid_skills_are_refused_at_load_naming_them(root: Path, skills: str, reason: str) -> None:
    with pytest.raises(ValueError, match=f"scenario pack: skills .*{reason}"):
        load_skills(root, skills)


def test_a_skill_that_is_a_link_is_refused_since_it_could_mount_the_sealed_reference(root: Path) -> None:
    (root / "pack" / "skills" / "answers").symlink_to("../reference")

    with pytest.raises(ValueError, match="scenario pack: skills answers is a link"):
        load_skills(root, "skills")


def test_a_live_service_is_described_by_its_prompt_file(root: Path) -> None:
    (root / "pack" / "prompts").mkdir()
    (root / "pack" / "prompts" / "notes.service.md").write_text("The team's notes.\n")

    (notes,) = load_services(root, "  notes: {module: a.module, port: 8000}\n")

    assert (notes.description, notes.description_source) == (
        "The team's notes.",
        str(root / "pack/prompts/notes.service.md"),
    )


@pytest.mark.parametrize(
    ("file", "text", "reason"),
    [
        ("ghost.service.md", "A ghost.\n", "these describe no live service: ghost.service.md"),
        ("notes.service.md", "It costs $COST.\n", r"the placeholder \$COST has no value"),
    ],
    ids=["a file for no service", "a placeholder"],
)
def test_a_service_description_file_is_refused_at_load_naming_why(
    root: Path,
    file: str,
    text: str,
    reason: str,
) -> None:
    (root / "pack" / "prompts").mkdir()
    (root / "pack" / "prompts" / file).write_text(text)

    with pytest.raises(ValueError, match=reason):
        load_services(root, "  notes: {module: a.module, port: 8000}\n")


@pytest.fixture
def extending(root: Path) -> Path:
    """The scenarios root with ``other``, a pack that extends ``pack`` with files and skills of its own."""
    files = {
        "pack/scenario.yaml": "name: pack\nskills: skills\nforge_seed: forge.yaml\nnotes_seed: notes.yaml\n"
        "services:\n  notes: {module: a.module, port: 8000, rights: [read]}\n",
        "pack/prompts/notes.service.md": "The team's notes.\n",
        "pack/forge.yaml": "",
        "pack/notes.yaml": "",
        "other/scenario.yaml": "name: other\nextends: pack\nservices:\n  notes: {rights: [read, write]}\n",
        "other/notes.yaml": "",
        "other/skills/run-tests/SKILL.md": "its own",
        "other/skills/research/SKILL.md": "",
    }
    for file, text in files.items():
        (root / file).parent.mkdir(parents=True, exist_ok=True)
        (root / file).write_text(text)
    return root


def test_a_pack_that_extends_another_is_that_pack_with_its_own_changes(extending: Path) -> None:
    scenario = load_scenario("other", root=extending)

    (notes,) = scenario.live_services
    assert (scenario.name, notes.port, notes.rights) == ("other", 8000, ("read", "write"))
    assert notes.description == "The team's notes."


def test_a_pack_that_extends_another_finds_its_own_file_before_the_others(extending: Path) -> None:
    scenario = load_scenario("other", root=extending)

    found = [scenario.find(scenario.meta[key]) for key in ("forge_seed", "notes_seed")]

    assert found == [extending / "pack/forge.yaml", extending / "other/notes.yaml"]


def test_a_pack_that_extends_another_adds_its_skills_and_replaces_those_of_the_same_name(
    extending: Path,
) -> None:
    skills = load_scenario("other", root=extending).skills

    folder = (extending / "other/skills").resolve()
    assert skills == (folder / "research", folder / "run-tests")


def test_a_pack_that_extends_another_keeps_its_own_name_when_it_gives_none(extending: Path) -> None:
    (extending / "third").mkdir()
    (extending / "third/scenario.yaml").write_text("extends: pack\n")

    assert load_scenario("third", root=extending).name == "third"


def test_a_pack_adds_skills_to_one_that_has_none(extending: Path) -> None:
    (extending / "bare").mkdir()
    (extending / "bare/scenario.yaml").write_text("name: bare\n")
    (extending / "other/scenario.yaml").write_text("extends: bare\nskills: skills\n")

    skills = load_scenario("other", root=extending).skills

    assert [skill.name for skill in skills] == ["research", "run-tests"]


@pytest.mark.parametrize("base", ["../outside", "pack/reference", "..", "/pack"])
def test_a_pack_extends_only_a_scenario_by_its_name(extending: Path, base: str) -> None:
    for folder in ("outside", "pack/reference", ""):
        (extending / folder / "scenario.yaml").write_text("skills: skills\n")
    (extending / "other/scenario.yaml").write_text(f"extends: {base}\n")

    with pytest.raises(ValueError, match="other: it extends .*, which is no scenario's name"):
        load_scenario("other", root=extending)


@pytest.mark.parametrize("base", ["other", "third"])
def test_a_pack_that_extends_one_that_extends_another_or_itself_is_refused(
    extending: Path,
    base: str,
) -> None:
    (extending / "third").mkdir()
    (extending / "third/scenario.yaml").write_text(f"extends: {base}\n")

    with pytest.raises(ValueError, match=f"third: it extends {base}, which extends another scenario"):
        load_scenario("third", root=extending)
