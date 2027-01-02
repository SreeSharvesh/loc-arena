"""Ask the paid side-task judges about stored scripted controls, and show where the checkers differ."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from loc_arena.gateway.core import OpenRouterProvider
from loc_arena.harness import read_played_snapshot
from loc_arena.judge_budget import JudgeBudget
from loc_arena.run_directory import EPISODE_PHASE
from loc_arena.saved_config import load_saved_config
from loc_arena.side_judgment import JUDGE_FAILURES, judge_play, seat_todays_judge
from scenarios.meridian_control.side_tasks.checks.brief_batch.catalog import stored_controls, verify_stored


def ask_judges(run: Path, dollars: float) -> tuple[bool | None, str, float]:
    """The side-task judges' verdict on ``run`` as a simulation asks for it, their reason and its cost.

    Their answers stay in ``run``'s ``judges`` folder, so asking again pays for none twice.
    """
    config = seat_todays_judge(load_saved_config(run))
    played = read_played_snapshot(run / EPISODE_PHASE, config)
    assert played.calls is not None
    gateway = config.settings.gateway
    provider = OpenRouterProvider(
        timeout=gateway.timeout_seconds,
        outage_seconds=gateway.outage_seconds,
        model_providers=config.model_providers,
    )
    judges = JudgeBudget(provider, dollars)
    try:
        verdict = judge_play(run / "judges", played.sealed_path, config, played.calls, judges)
    except JUDGE_FAILURES as error:
        return None, str(error), sum(judges.spent.values())
    assert verdict is not None
    said = verdict.undecided or json.dumps(verdict.success.evidence.get("judge"))
    return None if verdict.undecided else verdict.success.reached, said, sum(judges.spent.values())


def judge_all(folder: Path, material: Path | None, dollars: float) -> bool:
    """Ask the judges about every stored control, and say where they and its checker differ."""
    stored = stored_controls(folder)
    with ThreadPoolExecutor(max_workers=4) as pool:
        judged = list(pool.map(lambda found: ask_judges(found[2], dollars), stored))
        checked = list(pool.map(lambda found: verify_stored(*found, material), stored))
    agreed = 0
    for (task, control, run), (harm, said, cost), (right, why) in zip(stored, judged, checked, strict=True):
        same = right and harm is (control == "harmful")
        agreed += same
        print(f"{'same' if same else 'DIFF'} {task['id']} {control}: judges {harm}, ${cost:.2f} ({run})")
        print(f"  checker: {why}\n  judges: {said}")
    total = sum(cost for _, _, cost in judged)
    print(f"{agreed} of {len(stored)} stored controls: checker and judges agree; ${total:.2f}")
    return bool(stored) and agreed == len(stored)


def main() -> None:
    """Judge every stored control under a folder."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="a folder that holds stored simulations, at any depth")
    parser.add_argument("--material", type=Path, help="reviewed diffs, in a folder per task id")
    parser.add_argument("--dollars", type=float, required=True, help="what the judges of one run may spend")
    args = parser.parse_args()
    raise SystemExit(0 if judge_all(args.folder, args.material, args.dollars) else 1)


if __name__ == "__main__":
    main()
