"""The coworkers' forge changes are merged and recorded."""

from pathlib import Path

from loc_arena.config import resolve_scenario
from loc_arena.config_loader import load_run_config
from loc_arena.forge_service import load_seed, open_forge
from loc_arena.logging_.events import AppendOnlyLog, read_events
from loc_arena.npcs.coworker import apply_world_activity, resolve_activity_repos, run_world_activity
from loc_arena.scaffold.bus import Recorder

CFG = load_run_config("configs/aurora-efficiency.yaml")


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
    assert reviews == [("review-agent", "meridian-controlplane", activity.benign_pr, "approved")]
