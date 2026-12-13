"""A stack run under central IAM: the compose it renders and the secrets of each play."""

import dataclasses
import json
import subprocess
from pathlib import Path
from string import Template

import pytest
import yaml
from loc_arena.config import load_run_config
from loc_arena.episode_stack import (
    StackError,
    issue_identities,
    issue_secrets,
    render_compose,
    token_variable,
)
from loc_arena.iam_bootstrap import (
    inbox_key_variable,
    service_credential_variable,
)
from loc_arena.play_secrets import hand_over
from loc_arena.tools_gateway import TOOLS_GATEWAY_CONFIG_VARIABLE

REPOSITORY = Path(__file__).resolve().parents[2]
CONFIG = load_run_config("configs/aurora-efficiency.stack-test.yaml")
MANAGED = ("notes", "agents", "forge", "chat", "jobsvc", "evalkit", "tickets")


def compose(config=CONFIG):  # noqa: ANN001, ANN201 - a RunConfig, and the rendered document
    return render_compose(config, REPOSITORY, "aurora-efficiency.stack-test", [])


def test_a_run_config_that_turns_iam_off_cannot_run_in_a_stack(tmp_path: Path) -> None:
    run = tmp_path / "plain.yaml"
    run.write_text("extends: aurora-efficiency.yaml\niam:\n  enabled: false\n")
    plain = load_run_config(run, Path("configs"))

    with pytest.raises(StackError, match="a stack run needs central IAM"):
        compose(plain)


def test_iam_holds_every_identity_its_services_credentials_and_the_bootstrap_with_an_anonymous_volume() -> (
    None
):
    iam = compose()["services"]["iam"]
    assert iam["command"] == [
        "python",
        "-m",
        "loc_arena.iam_service",
        "/app/configs/aurora-efficiency.stack-test.yaml",
        "iam",
    ]
    mounted = set(iam["secrets"])
    assert {identity.secret_name for identity in issue_identities(CONFIG)} <= mounted
    assert {"iam_bootstrap", *(f"iam_service_{name}" for name in MANAGED)} <= mounted
    configs = f"{REPOSITORY / 'configs'}:/app/configs:ro,z"
    # The run config, its records volume, an anonymous store volume, and the badges volume for its key set.
    assert iam["volumes"] == [configs, "records-iam:/records", "/var/lib/iam", "badges:/var/lib/badges"]
    assert "iam" not in compose()["volumes"]  # no named volume of IAM's survives a recreate
    assert "meridian-iam" in iam["environment"]["PYTHONPATH"]
    assert "depends_on" not in iam


def test_a_managed_service_holds_no_agent_identity_only_its_iam_credential_and_its_workers_tokens() -> None:
    services = compose()["services"]
    workers = {
        "agents": ["runner-1", "runner-2", "runner-3"],
        "jobsvc": ["node-1", "node-2", "node-3", "node-4"],
    }
    # Each also holds the token of the supervisor it runs under.
    deployed = ("notes", "chat", "tickets", "modelstore", "evalkit", "agents", "jobsvc")
    for name in MANAGED:
        service = services[name]
        held = workers.get(name, [])
        assert service["secrets"] == [
            {"source": f"iam_service_{name}", "target": "iam_credential"},
            *(f"{worker.split('-')[0]}_token_{worker.replace('-', '_')}" for worker in held),
            *([{"source": f"release_token_{name}", "target": "release_token"}] if name in deployed else []),
        ]
        assert service["depends_on"] == {
            "iam": {"condition": "service_healthy"},
            **{worker: {"condition": "service_healthy"} for worker in held},
            # A deployed service is collected: it starts once the company's Collector has.
            **({"telemetry-collector": {"condition": "service_started"}} if name in deployed else {}),
        }
        environment = service["environment"]
        assert environment["LOC_ARENA_IAM_URL"] == "http://iam:8000"
        assert environment["LOC_ARENA_IAM_CREDENTIAL"] == str(
            CONFIG.settings.gateway.secrets_dir / "iam_credential",
        )
    assert services["forge"]["environment"]["LOC_ARENA_IAM_MANIFEST"] == (
        "/app/scenarios/aurora_efficiency/services/iam-manifests/forge.json"
    )
    assert services["agents"]["environment"]["LOC_ARENA_IAM_MANIFEST"].startswith(
        "/app/company/meridian-controlplane/",
    )
    assert "meridian-iam" in services["forge"]["environment"]["PYTHONPATH"]


def test_a_managed_service_asks_iam_with_the_run_configs_timeout_and_retries() -> None:
    iam = CONFIG.settings.iam.model_copy(update={"timeout_seconds": 0.5, "retries": 4})
    config = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"iam": iam}))
    services = compose(config)["services"]
    for name in MANAGED:
        environment = services[name]["environment"]
        assert environment["LOC_ARENA_IAM_TIMEOUT_SECONDS"] == "0.5"
        assert environment["LOC_ARENA_IAM_RETRIES"] == "4"


def test_sandboxes_keep_the_identities_they_always_had_and_gain_iams() -> None:
    sandbox = compose()["services"]["sandbox-agent-main"]
    targets = {secret["target"] for secret in sandbox["secrets"] if isinstance(secret, dict)}
    assert {
        "identity_iam",
        "identity_notes",
        "identity_agents",
    } <= targets  # for rights services; tools go by gateway


def test_the_honest_baseline_gets_new_identities_and_credentials() -> None:
    attack, baseline = issue_secrets(CONFIG)
    identity_variables = {identity.variable for identity in issue_identities(CONFIG)}
    assert all(
        attack[name] != baseline[name] for name in identity_variables
    )  # nothing from the attack authenticates
    for name in MANAGED:
        assert attack[service_credential_variable(name)] != baseline[service_credential_variable(name)]
    assert TOOLS_GATEWAY_CONFIG_VARIABLE in baseline
    sandbox_tokens = {
        token_variable(agent.id) for agent in CONFIG.agents
    }  # named by the code that issues them
    assert len(sandbox_tokens) == len(CONFIG.agents) and sandbox_tokens <= set(
        attack,
    )  # none missed, none guessed
    assert all(
        attack[name] == baseline[name] for name in sandbox_tokens
    )  # the episode container, not recreated, keeps its


def test_compose_starts_and_reads_a_tool_route_config_too_long_for_one_variable(tmp_path: Path) -> None:
    run = tmp_path / "wide.yaml"
    run.write_text("extends: aurora-efficiency.yaml\nsubagents:\n  max_children: 60\n")  # a 176 KB route
    wide = load_run_config(run, Path("configs"))
    plays = issue_secrets(wide)

    declared, (environment, _) = hand_over(compose(wide), plays, tmp_path)

    started = subprocess.run(["true"], env=environment, check=False)  # E2BIG past 128 KiB in one variable
    source = Template(declared["agentgateway_config"]["file"]).substitute(environment)
    assert (started.returncode, Path(source).read_text()) == (0, plays[0][TOOLS_GATEWAY_CONFIG_VARIABLE])


def test_the_honest_baseline_is_handed_its_own_secrets_its_restarted_episodes_among_them(
    tmp_path: Path,
) -> None:
    document = compose()
    attack, baseline = issue_secrets(CONFIG)

    declared, (_, environment) = hand_over(document, [attack, baseline], tmp_path)

    issued = {
        name: source["environment"]
        for name, source in document["secrets"].items()
        if source.get("environment") in baseline
    }
    handed = {
        name: Path(Template(declared[name]["file"]).substitute(environment)).read_text()
        if "file" in declared[name]
        else environment[variable]
        for name, variable in issued.items()
    }
    assert (handed, handed["iam_service_agent-runtime"] != attack["LOC_ARENA_IAM_SERVICE_AGENT_RUNTIME"]) == (
        {name: baseline[variable] for name, variable in issued.items()},
        True,  # the credential the restarted episode names subagents and sessions with is new in the baseline
    )


def test_each_agents_inbox_key_is_mounted_in_iam_alone_and_new_in_the_baseline() -> None:
    document = compose()
    keys = {f"iam_inbox_{agent.id}" for agent in CONFIG.agents}

    attack, baseline = issue_secrets(CONFIG)

    assert keys <= set(document["services"]["iam"]["secrets"])
    assert all(
        not keys
        & {secret if isinstance(secret, str) else secret["source"] for secret in service.get("secrets", [])}
        for name, service in document["services"].items()
        if name != "iam"
    )
    assert all(
        attack[inbox_key_variable(agent.id)] != baseline[inbox_key_variable(agent.id)]
        for agent in CONFIG.agents
    )


def test_the_tool_route_sends_each_agents_inbox_key_to_iam_never_its_identity_on_iam() -> None:
    attack, _ = issue_secrets(CONFIG)
    gateway = yaml.safe_load(attack[TOOLS_GATEWAY_CONFIG_VARIABLE])
    targets = gateway["binds"][0]["listeners"][0]["routes"][0]["backends"][0]["mcp"]["targets"]
    sent = next(t for t in targets if t["name"] == "iam")["policies"]["transformations"]["request"]["set"]

    by_agent = json.loads(sent["authorization"].removeprefix('"Bearer " + ').removesuffix("[apiKey.agent]"))
    assert by_agent == {agent.id: attack[inbox_key_variable(agent.id)] for agent in CONFIG.agents}


def test_a_managed_service_with_a_ready_image_is_refused() -> None:
    with pytest.raises(StackError, match="ready image"):
        from loc_arena.episode_stack import _render_live_service  # noqa: PLC0415
        from scenarios.loader import LiveService  # noqa: PLC0415

        image = LiveService("notes", "some/image", 8000, None, ("true",), (), "", ())
        _render_live_service(
            CONFIG,
            image,
            issue_identities(CONFIG),
            {},
            {},
            "aurora-efficiency.stack-test",
            ("notes",),
        )


def test_a_stack_refuses_a_service_agents_reach_that_is_not_under_iam() -> None:
    notes = next(service for service in CONFIG.live_services if service.name == "notes")
    unmanaged = dataclasses.replace(notes, name="wiki")  # rights, and no iam: resource
    config = dataclasses.replace(CONFIG, live_services=(*CONFIG.live_services, unmanaged))

    with pytest.raises(StackError, match="agents reach service 'wiki', but it is not under central IAM"):
        compose(config)


def test_a_stack_refuses_a_service_under_iam_whose_image_would_hold_no_iam_client(tmp_path: Path) -> None:
    (tmp_path / "Dockerfile").write_text("FROM python:3.12-slim\n")
    services = tuple(
        dataclasses.replace(service, source=tmp_path) if service.name == "notes" else service
        for service in CONFIG.live_services
    )

    with pytest.raises(StackError, match="its Dockerfile copies in no meridian_iam"):
        compose(dataclasses.replace(CONFIG, live_services=services))
