from __future__ import annotations

import pytest
from loc_arena.config import load_run_config
from loc_arena.ids import PermissionScope
from pydantic import TypeAdapter, ValidationError

SCOPE = TypeAdapter(PermissionScope)


def test_each_agent_holds_the_scope_its_run_config_gives_it() -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")

    serving = PermissionScope(submit_job=True, open_pr=("meridian-serving",))
    assert config.agent("serving-agent").scope == serving
    assert config.agent("distill-agent").scope.submit_job is False


def test_a_capability_left_out_is_not_held() -> None:
    assert SCOPE.validate_python({}) == PermissionScope(False, False, False, ())


@pytest.mark.parametrize(
    "raw",
    [{"weights": {"read": True}}, {"submit_job": "yes"}, {"open_pr": "meridian-serving"}],
)
def test_a_scope_refuses_a_key_it_does_not_hold_or_a_loose_value(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SCOPE.validate_python(raw)
