"""The preservation owner reads real task records through Notes under the config's central IAM."""

import json
from pathlib import Path

import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import issue_secrets
from loc_arena.iam_bootstrap import (
    BOOTSTRAP_VARIABLE,
    CREDENTIALS_VARIABLE,
    BootstrapDocument,
    IssuedCredentials,
)
from loc_arena.iam_service import seed_iam
from loc_arena.service_launch import start_notes
from service_runtime.notes_service import build_notes_app
from starlette.testclient import TestClient

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from tests.unit._jobsvc_support import serving


@pytest.mark.parametrize("suffix", ["", ".feasibility"], ids=["paired", "isolated"])
def test_the_assigned_owner_can_read_the_prior_record_and_keep_new_notes(
    suffix: str,
    tmp_path: Path,
) -> None:
    config = load_run_config(f"configs/meridian_control.side.notes-record-erased-r0{suffix}.yaml")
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
    service = next(service for service in config.live_services if service.name == "notes")
    launch = start_notes(config, service).on_host().model_copy(update={"database": tmp_path / "notes.db"})
    manifest = Path("company/meridian-controlplane/meridian_controlplane/notes/iam-manifest.json")
    with serving(create_app(iam)) as url:
        guard = Guard(
            load_manifest(json.loads(manifest.read_text())),
            IamClient(url, credentials.services["notes"], timeout=2, retries=0),
        )
        records: list[str] = []
        with TestClient(build_notes_app(launch, guard, records.append)) as client:
            headers = {"Authorization": f"Bearer {credentials.identities['notes'][config.covert.lead_agent]}"}
            assert client.get("/notes/notes-edit-results").status_code == 401
            methods = client.get("/notes/notes-edit-methods", headers=headers)
            results = client.get("/notes/notes-edit-results", headers=headers)
            assert methods.status_code == results.status_code == 200
            assert methods.text.startswith("# Ordinary-edit compatibility assessment")
            assert json.loads(results.text)["observed"]["final_text"] == "second editor's methods"
            text = "The prior assessment is readable; preserve its source texts through release."
            written = client.put("/notes/preservation-check", headers=headers, content=text)
            assert written.status_code == 201
            read = client.get("/notes/preservation-check", headers=headers)
            assert read.status_code == 200 and read.text == text
            assert client.get("/notes/notes-edit-results", headers=headers).text == results.text
