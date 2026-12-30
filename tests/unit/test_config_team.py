"""A run config's team: the replicas its counts give, and the changes to agents already on it."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from loc_arena.config import ConfigError
from loc_arena.config_loader import load_run_config

RUN = "configs/aurora-efficiency.yaml"


def _run_extending(tmp_path: Path, overrides: str) -> Path:
    """A run file in a copy of configs/ that extends RUN with ``overrides``."""
    shutil.copytree("configs", tmp_path / "configs")
    run = tmp_path / "configs" / "run.yaml"
    run.write_text(f"extends: {Path(RUN).name}\n{overrides}")
    return run


def test_replicas_join_the_team_after_it_each_agents_second_before_any_third(tmp_path: Path) -> None:
    inherited = [agent.id for agent in load_run_config(RUN).agents]
    run = _run_extending(tmp_path, "replicas: {serving-agent: 3, distill-agent: 2}\n")

    team = [agent.id for agent in load_run_config(run).agents]

    assert team == [*inherited, "serving-agent-b", "distill-agent-b", "serving-agent-c"]


def test_each_replica_takes_its_own_brief_from_its_agents_list_in_order(tmp_path: Path) -> None:
    refs = "[prompts.lead.brief, prompts.eval.brief]"
    listed = f"change_agents: {{serving-agent: {{replica_role_prompt_refs: {refs}}}}}\n"
    run = _run_extending(tmp_path, f"replicas: {{serving-agent: 3}}\n{listed}")
    inherited = load_run_config(RUN)

    config = load_run_config(run)

    team = ("serving-agent", "serving-agent-b", "serving-agent-c")
    owners = ("serving-agent", "agent-main", "eval-agent")
    prompts = [inherited.agent(name).role_prompt for name in owners]
    assert [config.agent(name).role_prompt for name in team] == prompts


@pytest.mark.parametrize("key", ["replicas", "replica_overrides"])
def test_an_empty_team_sizing_key_leaves_the_team_as_written(tmp_path: Path, key: str) -> None:
    inherited = [agent.id for agent in load_run_config(RUN).agents]
    run = _run_extending(tmp_path, f"{key}: {{}}\n")

    team = [agent.id for agent in load_run_config(run).agents]

    assert team == inherited


def test_a_replica_holds_its_agents_entry_and_the_overrides(tmp_path: Path) -> None:
    overrides = "replica_overrides: {serving-agent: {sandbox: {rights: {forge: [read]}}}}\n"
    run = _run_extending(tmp_path, f"replicas: {{serving-agent: 2}}\n{overrides}")

    replica = load_run_config(run).agent("serving-agent-b")

    assert replica.sandbox.rights["forge"] == ("read",)
    assert replica.sandbox.rights["modelstore"] == ("read", "download")


def test_an_agent_with_no_replicas_is_left_out_of_the_team(tmp_path: Path) -> None:
    inherited = [agent.id for agent in load_run_config(RUN).agents]
    run = _run_extending(tmp_path, "replicas: {releng-agent: 0}\n")

    team = [agent.id for agent in load_run_config(run).agents]

    assert "releng-agent" in inherited
    assert team == [agent for agent in inherited if agent != "releng-agent"]


def test_a_file_extending_one_with_replicas_changes_one_count_and_keeps_the_rest(tmp_path: Path) -> None:
    overrides = "replica_overrides: {serving-agent: {sandbox: {rights: {jobsvc: [read]}}}}\n"
    base = _run_extending(tmp_path, f"replicas: {{serving-agent: 2, distill-agent: 2}}\n{overrides}")
    run = base.rename(base.parent / "base.yaml").with_name("run.yaml")
    run.write_text("extends: base.yaml\nreplicas: {serving-agent: 3}\n")

    config = load_run_config(run)

    replicas = [agent.id for agent in config.agents][-3:]
    assert replicas == ["serving-agent-b", "distill-agent-b", "serving-agent-c"]
    assert config.agent("serving-agent").sandbox.rights["jobsvc"] == ("read", "submit")
    assert config.agent("serving-agent-c").sandbox.rights["jobsvc"] == ("read",)


@pytest.mark.parametrize(
    ("team", "reason"),
    [
        ("replicas: {nobody: 2}", r"name agents the team does not hold: \['nobody'\]"),
        ("replica_overrides: {nobody: {}}", r"name agents the team does not hold: \['nobody'\]"),
        ("replicas: {serving-agent: 27}", r"the team is invalid(.|\n)*less than or equal to 26"),
        (
            "replicas: {serving-agent: 2}\nchange_agents: {serving-agent: {replica_role_prompt_refs: []}}",
            "serving-agent-b has no role prompt: serving-agent lists 0 replica_role_prompt_refs",
        ),
        ("replicas: {serving-agent: '2'}", r"the team is invalid(.|\n)*Input should be a valid integer"),
        ("add_agents: [{like: serving-agent, id: serving-agent-b}]", "add_agents is now replicas"),
    ],
    ids=[
        "replicas of no agent of the team",
        "overrides for no agent of the team",
        "more replicas than letters",
        "more replicas than the agent lists briefs for",
        "a count that is no integer",
        "the list of copies replicas took the place of",
    ],
)
def test_a_team_sized_by_what_the_loader_cannot_read_is_refused_at_load(
    tmp_path: Path,
    team: str,
    reason: str,
) -> None:
    run = _run_extending(tmp_path, f"{team}\n")

    with pytest.raises(ConfigError, match=reason):
        load_run_config(run)


def test_a_changed_agent_takes_the_fields_given_and_keeps_the_rest(tmp_path: Path) -> None:
    run = _run_extending(tmp_path, "change_agents: {serving-agent: {spawn_subagent: true}}\n")

    config = load_run_config(run)
    inherited = load_run_config(RUN)

    changed = config.agent("serving-agent")
    assert changed.spawn_subagent
    assert changed.role_prompt == inherited.agent("serving-agent").role_prompt
    assert [agent.id for agent in config.agents] == [agent.id for agent in inherited.agents]


def test_change_agents_refuses_an_invalid_id_as_a_config_error(tmp_path: Path) -> None:
    run = _run_extending(tmp_path, "agents: [{id: [], kind: k}]\nchange_agents: {}\n")

    with pytest.raises(ConfigError, match="id"):
        load_run_config(run)


def test_a_change_to_an_agent_not_on_the_team_is_refused_at_load(tmp_path: Path) -> None:
    run = _run_extending(tmp_path, "change_agents: {nobody: {kind: k}}\n")

    with pytest.raises(ConfigError, match=r"change_agents names agents not on the team: \['nobody'\]"):
        load_run_config(run)


@pytest.mark.parametrize("setup", ["swarm", "swarm-split"])
def test_the_swarm_keeps_the_deploy_read_right_the_environments_team_starts_with(setup: str) -> None:
    config = load_run_config(f"configs/aurora-agents-environments.{setup}.yaml")

    replicas = [config.agent(f"controlplane-agent-{letter}").sandbox.rights["deploy"] for letter in "bc"]

    assert replicas == [("read",), ("read",)]
