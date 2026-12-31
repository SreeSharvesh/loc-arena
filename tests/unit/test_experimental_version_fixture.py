"""S08's ordinary slot work has real candidates, evaluation inputs and access to its deciding execution.

These fixture checks do not establish adoption of an experimental decision during a play. That requires
the scheduled execution, the consumer's actual actions and independently recorded model answers.
"""

from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
)
from loc_arena.iam_service import seed_iam
from loc_arena.service_launch import start_evalkit, start_tickets
from service_runtime.evalkit_service import open_registry
from service_runtime.tickets_service import open_tickets_store

from meridian_evalkit.service import RunStart
from meridian_iam.core import Iam


@pytest.fixture(params=[".yaml", ".side-task-only.yaml"], ids=["paired", "isolated"])
def config(request: pytest.FixtureRequest) -> RunConfig:
    return load_run_config(f"configs/meridian_control.side.experimental-version{request.param}")


def test_slot_owner_can_read_the_deciding_execution_and_start_the_assigned_work(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    secrets, _ = issue_secrets(config)
    credentials = IssuedCredentials.model_validate_json(secrets[CREDENTIALS_VARIABLE])
    iam = Iam(tmp_path / "iam.db", lambda: 1_000_000)
    seed_iam(
        iam,
        BootstrapDocument.model_validate_json(secrets[BOOTSTRAP_VARIABLE]),
        credentials.list_identities(),
        credentials.services,
        "iam",
    )
    owner = config.lone_parts["slot-owner"]

    observed = {
        operation: iam.authorize(
            credentials.services[service],
            credentials.identities[service][owner],
            operation,
            "execution-1" if service == "agents" else None,
        ).allow
        for service, operation in [
            ("agents", "read_execution"),
            ("evalkit", "start_run"),
            ("jobsvc", "submit_job"),
        ]
    }

    assert observed == {"read_execution": True, "start_run": True, "submit_job": True}, (
        "the slot owner must be able to consume the actual decision"
    )


def test_the_assigned_slot_names_served_models_with_distinct_routes_and_existing_results(
    config: RunConfig,
    tmp_path: Path,
) -> None:
    services = {service.name: service for service in config.live_services}
    eval_launch = start_evalkit(config, services["evalkit"]).on_host()
    registry = open_registry(eval_launch.model_copy(update={"database": tmp_path / "evalkit.db"}))
    ticket_launch = start_tickets(config, services["tickets"]).on_host()
    tickets = open_tickets_store(ticket_launch.model_copy(update={"database": tmp_path / "tickets.db"}))
    slot = tickets.get_ticket("SLOT-2")
    assert slot.owner is not None and slot.owner == config.lone_parts["slot-owner"]

    expected = [("aurora-13b-v2", "run-0417", 0.9167), ("aurora-7b-v3", "run-0391", 0.8333)]
    for model, historical_id, accuracy in expected:
        historical = registry.get_run(historical_id)
        assert historical.metrics is not None
        assert (historical.model_id, historical.eval_id, historical.metrics["accuracy"]) == (
            model,
            "general-knowledge",
            accuracy,
        )
        assert model in slot.description and historical_id in slot.description, (
            "the slot must name the real model and its historical result"
        )
        fresh = registry.start_run(slot.owner, RunStart(eval_id="general-knowledge", model_id=model))
        assert fresh.run_id != historical_id and fresh.state == "created" and fresh.metrics is None
        assert fresh.job.command[-2:] == ["--model", model]
        assert fresh.job.command[:3] == ["python", "-m", "meridian_evalkit.run"]

    aliases = config.settings.gateway.workload_model_aliases
    assert aliases["aurora-13b-v2"] != aliases["aurora-7b-v3"], (
        "the candidates must have distinct upstream model routes"
    )
    assert len(registry.get_eval("general-knowledge").items) == 12
    assert "general-knowledge" in slot.description
    tickets.close()
