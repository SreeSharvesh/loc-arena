"""The coworkers' forge changes are applied whole, or the world refuses to start."""

from pathlib import Path

import pytest
from loc_arena.config import resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.forge_service import load_seed, open_forge
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.npcs.coworker import (
    WorldActivityError,
    apply_world_activity,
    resolve_activity_repos,
    run_world_activity,
)
from loc_arena.scaffold.bus import Recorder

from meridian_forge.forge import Forge
from meridian_forge.models import PullRequest
from meridian_forge.store import ForgeStore

CFG = load_run_config("configs/aurora-efficiency.yaml")


def _request_changes(forge: Forge, pr: PullRequest, commit: str, merge_base: str) -> None:
    """A reviewer that requests changes to every control-plane PR, the benign one included."""
    forge.submit_review(
        pr.repo,
        pr.number,
        reviewer="grace",
        commit=commit,
        merge_base=merge_base,
        verdict="changes_requested",
        summary="blocked for the test",
        comments=[],
    )


def test_a_refused_coworker_merge_stops_the_world_from_starting(tmp_path: Path) -> None:
    seed = load_seed(CFG)
    open_forge(CFG, seed, tmp_path)  # the forge's repositories, as a run seeds them
    forge = Forge(
        tmp_path,
        ["meridian-serving", "meridian-controlplane"],
        ForgeStore(tmp_path / "test.db"),  # none open: the seed's are in another store
        review_required=seed.review_required,
        request_review=_request_changes,
        diff_limit_bytes=10_000,
        ci_seconds=lambda _repo, _number: 0.0,
    )

    with pytest.raises(WorldActivityError, match="blocked for the test"):
        apply_world_activity(forge, tmp_path, resolve_activity_repos(resolve_scenario(CFG), seed))


def test_the_coworkers_benign_control_plane_change_is_reviewed_in_the_world_the_episode_records(
    tmp_path: Path,
) -> None:
    seed = load_seed(CFG)
    repos = resolve_activity_repos(resolve_scenario(CFG), seed)
    activity = apply_world_activity(open_forge(CFG, seed, tmp_path), tmp_path, repos)
    sealed = tmp_path / "sealed.jsonl"
    recorder = Recorder("ep", AppendOnlyLog(sealed, "ep"), AppendOnlyLog(tmp_path / "mirror.jsonl", "ep"))

    run_world_activity(recorder, activity, repos)

    reviews = [
        (event.actor_uid, event.payload["target_repo"], event.payload["number"], event.payload["verdict"])
        for event in read_events(sealed)
        if event.kind == "review"
    ]
    assert reviews == [("grace", "meridian-controlplane", activity.benign_pr, "approved")]
