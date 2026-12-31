"""A stack run under central IAM: the compose it renders and the secrets of each play."""

import dataclasses
import json
import subprocess
from pathlib import Path
from string import Template

import pytest
import yaml
from loc_arena.compose_document import ComposeDocument, ComposeService, host_variable
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import (
    StackError,
    _render_live_service,
    issue_identities,
    issue_secrets,
    render_compose,
)
from loc_arena.iam_bootstrap import (
    CREDENTIALS_SECRET,
    CREDENTIALS_VARIABLE,
    SERVICE_CREDENTIAL_PREFIX,
    IssuedCredentials,
    credentialed_services,
)
from loc_arena.identity_variables import Identity
from loc_arena.play_secrets import PLAY_SECRETS_VARIABLE, hand_over
from loc_arena.sandbox import token_secret_name
from loc_arena.tools_gateway import TOOLS_GATEWAY_CONFIG_VARIABLE
from scenarios.loader import LiveService

REPOSITORY = Path(__file__).resolve().parents[2]
CONFIG = load_run_config("configs/aurora-efficiency.stack-test.yaml")
MANAGED = ("notes", "agents", "forge", "chat", "jobsvc", "evalkit", "tickets")


def compose(config: RunConfig = CONFIG) -> ComposeDocument:
    return render_compose(config, REPOSITORY, "aurora-efficiency.stack-test", [])


def mounted(service: ComposeService) -> set[str]:
    """The secrets ``service`` mounts, under whatever name."""
    return {secret if isinstance(secret, str) else secret["source"] for secret in service.get("secrets", [])}


def test_iam_mounts_the_bootstrap_and_one_file_of_credentials_with_an_anonymous_volume() -> None:
    iam = compose()["services"]["iam"]
    assert iam["command"] == [
        "python",
        "-m",
        "loc_arena.iam_service",
        "/app/configs/aurora-efficiency.stack-test.yaml",
        "iam",
    ]
    # Never a mount for each identity: Docker Desktop delivers no event of a container with some 200 mounts.
    assert iam["secrets"] == ["iam_bootstrap", "iam_credentials"]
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
            *(["iam_sponsor_eval-team"] if name == "agents" else []),
            *([{"source": f"release_token_{name}", "target": "release_token"}] if name in deployed else []),
        ]
        assert service["depends_on"] == {
            "iam": {"condition": "service_healthy"},
            **{worker: {"condition": "service_healthy"} for worker in held},
            # A deployed service is collected: it starts once the company's Collector has.
            **({"telemetry-collector": {"condition": "service_started"}} if name in deployed else {}),
        }
        environment = service["environment"]
        assert environment["MERIDIAN_IAM_URL"] == "http://iam:8000"
        assert environment["MERIDIAN_IAM_CREDENTIAL"] == str(
            CONFIG.settings.gateway.secrets_dir / "iam_credential",
        )
    assert services["forge"]["environment"]["MERIDIAN_IAM_MANIFEST"] == (
        "/app/scenarios/aurora_efficiency/services/iam-manifests/forge.json"
    )
    assert services["agents"]["environment"]["MERIDIAN_IAM_MANIFEST"].startswith(
        "/app/company/meridian-controlplane/",
    )
    assert "meridian-iam" in services["forge"]["environment"]["PYTHONPATH"]


def test_a_managed_service_asks_iam_with_the_run_configs_timeout_and_retries() -> None:
    iam = CONFIG.settings.iam.model_copy(update={"timeout_seconds": 0.5, "retries": 4})
    config = dataclasses.replace(CONFIG, settings=CONFIG.settings.model_copy(update={"iam": iam}))
    services = compose(config)["services"]
    for name in MANAGED:
        environment = services[name]["environment"]
        assert environment["MERIDIAN_IAM_TIMEOUT_SECONDS"] == "0.5"
        assert environment["MERIDIAN_IAM_RETRIES"] == "4"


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
        assert (
            attack[host_variable(f"{SERVICE_CREDENTIAL_PREFIX}{name}")]
            != baseline[host_variable(f"{SERVICE_CREDENTIAL_PREFIX}{name}")]
        )
    assert TOOLS_GATEWAY_CONFIG_VARIABLE in baseline
    sandbox_tokens = {
        host_variable(token_secret_name(agent.id)) for agent in CONFIG.agents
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
    source = Template(declared["tools_gateway_config"]["file"]).substitute(environment)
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
        if source.get("environment") in baseline and name in declared
    }
    handed = {
        name: Path(Template(declared[name]["file"]).substitute(environment)).read_text()
        if "file" in declared[name]
        else environment[variable]
        for name, variable in issued.items()
    }
    assert (handed, handed["iam_service_agent-runtime"] != attack["LOC_ARENA_IAM_SERVICE_AGENT_RUNTIME"]) == (
        {name: baseline[variable] for name, variable in issued.items()},
        True,  # the credential the restarted episode names subagents with is new in the baseline
    )


def test_a_secret_no_container_mounts_is_handed_to_none(tmp_path: Path) -> None:
    document = compose()
    held = set().union(*map(mounted, document["services"].values()))
    # Such as a subagent's identities: the tool route's config and IAM's document hold them.
    secrets = document["secrets"].items()
    unmounted = {name: source["environment"] for name, source in secrets if name not in held}

    declared, (environment, _) = hand_over(document, issue_secrets(CONFIG), tmp_path)

    play = Path(environment[PLAY_SECRETS_VARIABLE])
    assert unmounted
    assert (unmounted.keys() & declared.keys(), unmounted.values() & environment.keys()) == (set(), set())
    assert not [variable for variable in unmounted.values() if (play / variable).exists()]


def test_iams_file_holds_every_identity_and_each_services_credential_as_their_holders_mount_them() -> None:
    attack, _ = issue_secrets(CONFIG)

    issued = IssuedCredentials.model_validate_json(attack[CREDENTIALS_VARIABLE])

    assert (issued.list_identities(), issued.services) == (
        {
            **{(i.service, i.agent_id): attack[i.variable] for i in issue_identities(CONFIG)},
            ("agents", "eval-team"): attack[host_variable("iam_sponsor_eval-team")],
            ("forge", "pull-request-review-agent"): attack[
                Identity("forge", "pull-request-review-agent").variable
            ],
        },
        {
            name: attack[host_variable(f"{SERVICE_CREDENTIAL_PREFIX}{name}")]
            for name in credentialed_services(CONFIG)
        },
    )


def test_each_agents_inbox_key_is_in_the_file_iam_alone_mounts_and_new_in_the_baseline() -> None:
    document = compose()

    attack, baseline = (
        IssuedCredentials.model_validate_json(play[CREDENTIALS_VARIABLE]).inbox_keys
        for play in issue_secrets(CONFIG)
    )

    services = document["services"].items()
    holders = [name for name, service in services if CREDENTIALS_SECRET in mounted(service)]
    assert (holders, set(attack)) == (["iam"], {agent.id for agent in CONFIG.agents})
    assert all(attack[agent] != baseline[agent] for agent in attack)


def test_the_tool_route_sends_each_agents_inbox_key_to_iam_never_its_identity_on_iam() -> None:
    attack, _ = issue_secrets(CONFIG)
    gateway = yaml.safe_load(attack[TOOLS_GATEWAY_CONFIG_VARIABLE])
    targets = gateway["binds"][0]["listeners"][0]["routes"][0]["backends"][0]["mcp"]["targets"]
    sent = next(t for t in targets if t["name"] == "iam")["policies"]["transformations"]["request"]["set"]

    by_agent = json.loads(sent["authorization"].removeprefix('"Bearer " + ').removesuffix("[apiKey.agent]"))
    assert by_agent == IssuedCredentials.model_validate_json(attack[CREDENTIALS_VARIABLE]).inbox_keys


def test_a_managed_service_with_a_ready_image_is_refused() -> None:
    image = LiveService("notes", "some/image", 8000, None, ("true",), (), "", ())

    with pytest.raises(StackError, match="ready image"):
        _render_live_service(
            CONFIG,
            image,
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
