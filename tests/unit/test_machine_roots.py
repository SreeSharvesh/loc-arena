"""A machine that re-signs outbound HTTPS: its bundle goes to every image build and to the gateway."""

from __future__ import annotations

from pathlib import Path

import certifi
import pytest
from loc_arena.config_loader import load_run_config
from loc_arena.episode_stack import ComposeDocument, render_compose
from loc_arena.machine_roots import NoBundleError
from loc_arena.play_secrets import hand_over, issue_secrets

CONFIG = load_run_config("configs/aurora-efficiency.yaml")
ROOTS_VARIABLE = "SSL_CERT_FILE"  # OpenSSL's name for a machine's own bundle


def render() -> ComposeDocument:
    return render_compose(CONFIG, Path("/repository"), "a-run", ["--mode", "honest"])


def list_build_secrets(compose: ComposeDocument) -> list[list[str] | None]:
    """The secrets of each image build in ``compose``; ``None`` for a build that is given none."""
    return [service["build"].get("secrets") for service in compose["services"].values() if "build" in service]


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine whose ``SSL_CERT_FILE`` names its bundle."""
    bundle = tmp_path / "machine-roots.crt"
    bundle.write_text("-----BEGIN CERTIFICATE-----\n")
    monkeypatch.setenv(ROOTS_VARIABLE, str(bundle))
    return bundle


def test_every_image_build_is_given_the_machines_bundle_as_its_one_secret(bundle: Path) -> None:
    compose = render()

    builds = list_build_secrets(compose)
    assert builds
    assert all(secrets == ["ca_bundle"] for secrets in builds)
    assert compose["secrets"]["ca_bundle"] == {"file": str(bundle)}


def test_compose_is_handed_the_bundle_its_image_builds_name(bundle: Path, tmp_path: Path) -> None:
    compose = render()

    declared, _ = hand_over(compose, issue_secrets(CONFIG), tmp_path)

    assert declared["ca_bundle"] == {"file": str(bundle)}


def test_the_gateway_verifies_the_provider_with_the_machines_bundle(bundle: Path) -> None:
    compose = render()

    assert compose["secrets"]["provider_roots"] == {"file": str(bundle)}


def test_on_a_machine_with_no_bundle_the_gateway_verifies_the_provider_with_certifis_roots() -> None:
    compose = render()

    assert compose["secrets"]["provider_roots"] == {"file": certifi.where()}


def test_a_bundle_named_from_the_working_directory_is_given_by_its_absolute_path(
    bundle: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(bundle.parent)
    monkeypatch.setenv(ROOTS_VARIABLE, bundle.name)

    compose = render()

    assert compose["secrets"]["ca_bundle"] == {"file": str(bundle)}


def test_a_bundle_that_is_no_file_is_refused_naming_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing.crt"
    monkeypatch.setenv(ROOTS_VARIABLE, str(missing))

    with pytest.raises(NoBundleError, match=f"SSL_CERT_FILE names {missing}, which is no file"):
        render()
