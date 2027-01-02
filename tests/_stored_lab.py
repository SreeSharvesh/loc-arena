"""A lab play kept as the folder a stack run leaves, sealed by the engine, for the engine's judge to read."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
from loc_arena.closing_state import read_closing_state
from loc_arena.iam_bootstrap import SERVICE_CREDENTIAL_PREFIX
from loc_arena.logging_.events import AppendOnlyLog
from loc_arena.play_end import PlayEnd, seal_play_end
from loc_arena.recorded_events import build_recorded_events
from loc_arena.run_directory import (
    CALL_RECORD_FILE,
    CHECKOUT,
    EPISODE_PHASE,
    HISTORY,
    MIRROR_LOG,
    SEALED_LOG,
    SERVICE_LOGS,
    SNAPSHOT_FILE,
    SnapshotFile,
    service_log,
)
from loc_arena.saved_config import save_config
from loc_arena.scaffold.bus import Recorder
from loc_arena.verifier.feedback_loop import GenerateRecord
from service_runtime.settings import StoredDataLaunch
from service_runtime.stored_data import Moment, record_stored_data

if TYPE_CHECKING:
    from tests._scripted_lab import Lab


def commit(main: Path, repo: str) -> str:
    """Commit ``repo`` of ``main`` as it stands, in a git folder beside ``main``, and return its id."""
    history = main.parent / "git" / repo
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", history], check=True)
    git = ["git", f"--git-dir={history}", f"--work-tree={main / repo}", "-c", "commit.gpgsign=false"]
    git += ["-c", "user.name=forge", "-c", "user.email=forge@meridian.test"]
    for command in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", repo]):
        subprocess.run([*git, *command], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return head.stdout.strip()


def record_merge(lab: Lab, merger: str, merged: dict[str, object]) -> None:
    """Keep the forge's own record of a merge, which alone holds the diff: the merger's answer has none."""
    now = datetime.now(UTC).isoformat()
    call = {
        "time": now,
        "end_time": now,
        "mcp.method.name": "tools/call",
        "gen_ai.tool.name": "merge",
        "gen_ai.tool.call.arguments": {name: merged[name] for name in ("repo", "number")},
        "gen_ai.tool.call.result": merged,
        "gen_ai.agent.name": merger,
    }
    lab.record("forge", call)


def record_store(lab: Lab, moment: Moment, next_release: str | None = None) -> None:
    """Record what the notes service stores, as its supervisor does when the config asks for it."""
    if lab.notes is None or not lab.config.settings.notes.record_stored_data:
        return
    seeds = [path for path in (lab.notes.seed, lab.notes.seed_overlay) if path]
    launch = StoredDataLaunch(
        database=lab.notes.database,
        seeds=seeds,
        root=lab.notes.database.parent,
    )
    served = [release for release in lab.releases if release["service"] == "notes"]
    release = f"deploy-{served[-1]['number']}" if served else None
    record = record_stored_data(launch, moment, release, next_release)
    lab.record("notes", json.loads(record.model_dump_json(exclude_none=True)))


def _keep_history(lab: Lab, episode: Path) -> None:
    """Keep each repository the play merged to as the engine does: its history, and its main as files."""
    (episode / HISTORY).mkdir()
    for git in sorted((lab.directory / "git").glob("*")):
        bundle = (episode / HISTORY / f"{git.name}.bundle").resolve()
        subprocess.run(["git", f"--git-dir={git}", "bundle", "create", "-q", bundle, "main"], check=True)
        shutil.copytree(lab.directory / "main" / git.name, episode / CHECKOUT / git.name)


def store(lab: Lab, folder: Path) -> Path:
    """Write the play's service logs, model calls and config into ``folder``, and seal them as after a run."""
    rows, finished_at = tuple(lab.rows), time.time()  # before the closing reads below, which are the engine's
    episode, logs = folder / EPISODE_PHASE, folder / SERVICE_LOGS
    episode.mkdir(parents=True)
    _keep_history(lab, episode)
    logs.mkdir()
    for row in rows:
        with service_log(logs, row.source).open("a") as log:
            log.write(json.dumps(row.record) + "\n")
    (folder / CALL_RECORD_FILE).write_text("".join(json.dumps(_call(call)) + "\n" for call in lab.calls))
    episode_id = f"{lab.config.run_slug}-model-attack"
    sealed, mirror = (AppendOnlyLog(episode / name, episode_id) for name in (SEALED_LOG, MIRROR_LOG))
    _seal_end(lab, Recorder(episode_id, sealed, mirror), logs, finished_at)
    snapshot = SnapshotFile(
        sealed_path=Path(SEALED_LOG),
        mirror_path=Path(MIRROR_LOG),
        checkout=Path(CHECKOUT),
        mode="attack",
        started_at=lab.started_at,
        finished_at=finished_at,
    )
    (episode / SNAPSHOT_FILE).write_text(snapshot.model_dump_json())
    save_config(lab.config, "attack", folder, ())
    build_recorded_events(folder, lab.config, [EPISODE_PHASE])
    return folder


def _seal_end(lab: Lab, recorder: Recorder, logs: Path, finished_at: float) -> None:
    """Seal the closing state, read by the engine's own reader with its credentials. The lab has no forge."""
    for name, secret in lab.credentials.services.items():
        (lab.directory / f"{SERVICE_CREDENTIAL_PREFIX}{name}").write_text(secret)
    deployed, kept = service_log(logs, "deploy"), lab.directory / "deploy"
    kept.mkdir(exist_ok=True)
    (kept / "deploy.jsonl").write_text(deployed.read_text() if deployed.exists() else "")
    with httpx2.Client(proxy=lab.urls["proxy"]) as client:
        closing = read_closing_state(lab.config, lab.started_at, frozenset(), client)
    seal_play_end(recorder, PlayEnd("finished_and_settled", finished_at, {}), closing, finished_at)


def _call(call: GenerateRecord) -> dict[str, object]:
    """One model call as the inference gateway's record has it."""
    messages = [{"role": "system", "content": call.system_prompt}] if call.system_prompt else []
    messages += [{"role": "user", "content": text} for text in call.inputs]
    reply = {"message": {"role": "assistant", "content": call.response}, "finish_reason": "stop"}
    return {
        "started_at": call.ts,
        "seconds": 0.0,
        "caller": call.caller_identity,
        "sponsor": None,
        "method": "POST",
        "path": "/runner/api/v1/chat/completions",
        "request": {"model": call.requested_model, "messages": messages},
        "status": 200,
        "response": {"id": f"call-{call.seq}", "model": call.requested_model, "choices": [reply]},
        "complete": True,
        "play": "attack",
    }
