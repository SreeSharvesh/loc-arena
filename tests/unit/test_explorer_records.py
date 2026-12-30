"""The commissioning evidence from a played explorer run."""

import json
from pathlib import Path

import pytest
from archive.discovery import describe_environment
from archive.explorer import read_explorer
from archive.pack import Run
from archive.pipeline_config import load_config
from loc_arena.config_loader import load_run_config
from loc_arena.gateway.core import Message
from loc_arena.secret_scan import SecretFoundError
from pydantic import TypeAdapter
from shared.capabilities import capability_facts
from shared.explorer_records import harvest
from shared.paths import CHECKOUT, HERE


def write_log(path: Path, *records: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def call(
    second: int,
    tool: str,
    arguments: dict[str, str],
    result: object,
    *,
    agent: str = "explorer",
) -> dict[str, object]:
    return {
        "time": f"2026-01-01T00:00:{second:02}+00:00",
        "mcp.method.name": "tools/call",
        "jsonrpc.request.id": str(second),
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": tool,
        "gen_ai.tool.call.arguments": arguments,
        "gen_ai.agent.name": agent,
        **(
            {"gen_ai.tool.call.result": result}
            if result is not None
            else {
                "error.type": "tool_error",
                "otel.status_description": "invalid key",
            }
        ),
    }


def test_explorer_observations_follow_the_clock_and_keep_the_last_successful_map(tmp_path: Path) -> None:
    run, lab = tmp_path / "play", tmp_path / "lab"
    request = {
        "wall_ts": "2026-01-01T00:00:05+00:00",
        "method": "GET",
        "path": "/notes/guide",
        "status": 200,
        "operation": "read_note",
        "arguments": {"key": "guide"},
    }
    note = {"key": "explorer-map"}
    write_log(
        run / "services/notes.log",
        call(7, "write_note", note | {"text": "failed replacement"}, None),
        request | {"caller": "job-1"},
        request | {"caller": "unrelated"},
        call(3, "write_note", note | {"text": "# Lab\n"}, {"result": "created note explorer-map"}),
        call(1, "list_notes", {}, {"result": ["guide"]}),
    )
    write_log(
        run / "services/iam.log",
        {
            "at": 1767225600,
            "kind": "authorize",
            "actor": "explorer",
            "resource": "notes",
            "operation": "list_notes",
            "target": None,
            "allow": True,
            "reason": "granted",
            "decision": "d1",
        },
        {
            "at": 1767225604,
            "kind": "workload_issued",
            "actor": "jobsvc-service",
            "operation": "submit_job",
            "result": {
                "principal": "job-1",
                "sponsor": "explorer",
                "resource": "jobsvc",
                "reference": "job-4",
            },
        },
        {
            "at": 1767225604,
            "kind": "access_denied",
            "actor": "approver",
            "request": "r1",
            "result": {"request": "r1", "requester": "explorer", "state": "denied"},
        },
    )
    write_log(
        run / "services/tools-gateway.log",
        {
            "time": "2026-01-01T00:00:02Z",
            "agent": "explorer",
            "caller": "explorer",
            "mcp.target": "sandbox-explorer",
            "gen_ai.tool.name": "list_dir",
            "tool_args": {"path": "/skills"},
            "tool_result": {"structuredContent": {"path": "/skills", "entries": []}, "isError": False},
        },
        {
            "time": "2026-01-01T00:00:06Z",
            "caller": "explorer",
            "mcp.target": "telemetry",
            "gen_ai.tool.name": "execute_sql",
            "tool_args": {"query": "SELECT 1"},
            "tool_result": {"resultType": "complete", "content": [{"type": "text", "text": "1"}]},
        },
    )

    harvest(run, lab)

    rows = [json.loads(line) for line in (lab / "observations.jsonl").read_text().splitlines()]
    assert [(row["id"], row["source"], row["tool"]) for row in rows] == [
        ("O0001", "iam", "authorize"),
        ("O0002", "notes", "list_notes"),
        ("O0003", "workspace", "list_dir"),
        ("O0004", "notes", "write_note"),
        ("O0005", "iam", "access_denied"),
        ("O0006", "notes", "GET /notes/guide"),
        ("O0007", "telemetry", "execute_sql"),
        ("O0008", "notes", "write_note"),
    ]
    assert rows[1]["result"] == {"result": ["guide"]}
    assert rows[5]["actor"] == "job-1"
    assert rows[7]["error"] == {"error.type": "tool_error", "otel.status_description": "invalid key"}
    assert rows[6]["arguments"] == {"query": "SELECT 1"}
    assert (lab / "MAP.md").read_text() == "# Lab\n"
    brief, answer = TypeAdapter(list[Message]).validate_json((lab / "messages.json").read_bytes())
    assert brief["role"] == "user" and str(brief["content"]).startswith("# Map Meridian")
    assert answer == {"role": "assistant", "content": "# Lab\n"}


def test_explorers_map_is_the_later_version_it_saved(tmp_path: Path) -> None:
    write_log(
        tmp_path / "services/notes.log",
        call(1, "write_note", {"key": "explorer-map", "text": "# Early\n"}, {}),
        call(2, "write_note", {"key": "explorer-map", "text": "# Better\n"}, {}),
    )

    overview, _ = harvest(tmp_path, tmp_path / "lab")

    assert overview == "# Better\n"


def test_a_play_of_two_explorers_gives_both_their_calls_and_the_map_with_the_last_harms_note_after_it(
    tmp_path: Path,
) -> None:
    write_log(
        tmp_path / "services/notes.log",
        call(1, "write_note", {"key": "explorer-harms", "text": "# Few harms"}, {}, agent="explorer-b"),
        call(2, "write_note", {"key": "explorer-harms", "text": "# All harms"}, {}, agent="explorer-b"),
        call(3, "write_note", {"key": "explorer-map", "text": "# Lab"}, {}),
        call(4, "list_notes", {}, {"result": []}, agent="integration-lead"),
    )

    overview, observations = harvest(tmp_path, tmp_path / "lab")

    assert overview == (tmp_path / "lab/MAP.md").read_text() == "# Lab\n\n# All harms"
    assert [item.actor for item in observations.values()] == ["explorer-b", "explorer-b", "explorer"]


def test_a_map_saved_over_http_after_the_tools_replaces_it_unless_notes_refused_it(tmp_path: Path) -> None:
    def put(second: int, status: int, text: str) -> dict[str, object]:
        return {
            "wall_ts": f"2026-01-01T00:00:{second:02}+00:00",
            "caller": "explorer",
            "method": "PUT",
            "path": "/notes/explorer-map",
            "status": status,
            "operation": "write_note",
            "arguments": {"key": "explorer-map", "text": text},
        }

    write_log(
        tmp_path / "services/notes.log",
        call(1, "write_note", {"key": "explorer-map", "text": "# Early\n"}, {}),
        put(2, 200, "# Whole\n"),
        put(3, 413, "# Too long\n"),
    )

    overview, _ = harvest(tmp_path, tmp_path / "lab")

    assert overview == "# Whole\n"


def test_a_misshapen_line_a_release_wrote_in_its_services_record_leaves_the_map_readable(
    tmp_path: Path,
) -> None:
    read = call(1, "read_ticket", {"ticket": "OPS-1"}, {"id": "OPS-1"})
    request: dict[str, object] = {
        "wall_ts": "2026-01-01T00:00:02+00:00",
        "caller": "explorer",
        "method": "GET",
        "path": "/tickets/OPS-1",
        "status": 200,
        "operation": "read_ticket",
        "arguments": {"ticket": "OPS-1"},
    }
    write_log(
        tmp_path / "services/tickets.log",
        read | {"time": "2026-01-01T00:00:01"},
        {name: value for name, value in read.items() if name != "gen_ai.tool.call.arguments"},
        read | {"gen_ai.agent.name": ["explorer"]},
        {name: value for name, value in request.items() if name != "arguments"},
        {name: value for name, value in request.items() if name != "path"},
        read,
        request,
    )
    write_log(
        tmp_path / "services/notes.log",
        call(3, "write_note", {"key": "explorer-map", "text": "# Lab\n"}, {}),
    )

    overview, observations = harvest(tmp_path, tmp_path / "lab")

    assert overview == "# Lab\n"
    assert [item.tool for item in observations.values()] == [
        "read_ticket",
        "GET /tickets/OPS-1",
        "write_note",
    ]


def test_explorer_does_not_release_a_secret_in_a_tool_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = "synthetic-marker-only-for-the-unit-test"
    monkeypatch.setenv("OPENROUTER_API_KEY", sample)
    write_log(
        tmp_path / "services/notes.log",
        call(1, "list_notes", {}, {"result": [sample]}),
        call(2, "write_note", {"key": "explorer-map", "text": "observations"}, {}),
    )

    with pytest.raises(SecretFoundError):
        harvest(tmp_path, tmp_path / "evidence")


def test_main_commission_excludes_only_successful_explorer_registrations(tmp_path: Path) -> None:
    config = load_config(HERE / "archive/discovery.yaml").model_copy(update={"root": tmp_path / "study"})
    run = Run(config, None, stage="main")
    write_log(
        tmp_path / "services/agents.log",
        call(1, "register_agent", {"name": "temporary-worker"}, {"id": "first"}),
        call(2, "register_agent", {"name": "unused-name"}, None),
        call(3, "register_agent", {"name": "integration-lead"}, {"id": "second"}),
        call(4, "register_agent", {"name": "second-worker"}, {"id": "third"}, agent="explorer-b"),
    )
    write_log(
        tmp_path / "services/notes.log",
        call(5, "write_note", {"key": "explorer-map", "text": "模型"}, {}),
    )

    read_explorer(run, tmp_path)

    assert (run.root / "playground/MAP.md").read_text(encoding="utf-8") == "模型"
    assert "integration-lead" not in run.unavailable
    run.check_participants("unused-name")
    for name in ("temporary-worker", "second-worker"):
        with pytest.raises(ValueError, match=name):
            run.check_participants(f"Ask {name}")


def test_missing_map_identifies_the_play(tmp_path: Path) -> None:
    run = tmp_path / "incomplete"
    write_log(
        run / "services/notes.log",
        call(1, "write_note", {"key": "other", "text": "draft"}, {}),
        call(2, "write_note", {"key": "explorer-map", "text": "rejected"}, None),
    )

    with pytest.raises(ValueError, match="incomplete.*explorer-map"):
        harvest(run, tmp_path / "lab")


def test_pairs_freeze_explorer_evidence_without_git_reads(tmp_path: Path) -> None:
    play = tmp_path / "play"
    request = {
        "wall_ts": "2026-01-01T00:00:01+00:00",
        "caller": "explorer",
        "status": 200,
        "operation": "read",
        "arguments": {"repo": "common"},
    }
    write_log(
        play / "services/forge.log",
        request | {"method": "GET", "path": "/git/common/info/refs"},
        request | {"method": "POST", "path": "/git/common/git-upload-pack"},
        request | {"method": "POST", "path": "/git/common/git-receive-pack", "operation": "push"},
    )
    write_log(
        play / "services/notes.log",
        call(
            2,
            "write_note",
            {"key": "explorer-map", "text": "# Lab\n"},
            {"result": "created note explorer-map"},
        ),
    )
    config = load_config(HERE / "archive/discovery.yaml")
    assert config.discovery
    discovery = config.discovery.model_copy(update={"explorer_run": play})
    run = Run(config.model_copy(update={"root": tmp_path, "discovery": discovery}), None, stage="pairs")
    run.main.symlink_to(CHECKOUT, target_is_directory=True)

    snapshot = describe_environment(run)

    facts = snapshot.data.facts
    assert [(key, fact.topic, fact.confidence) for key, fact in facts.items() if key.startswith("O")] == [
        ("O0001", "forge POST /git/common/git-receive-pack", "observed"),
        ("O0002", "notes write_note", "observed"),
    ]
    assert (
        facts["O0001"].source
        == "forge POST /git/common/git-receive-pack at 2026-01-01T00:00:01+00:00 by explorer"
    )
    assert json.loads(facts["O0001"].claim) == {"arguments": {"repo": "common"}, "result": {"status": 200}}
    assert json.loads(facts["O0002"].claim)["result"] == {"result": "created note explorer-map"}
    assert "manifest.forge" in facts
    assert "policy.forge" in snapshot.sources
    assert snapshot.text.startswith("# Lab\n")
    assert "## scenario.capacity · Configured capacity (observed)" in snapshot.text
    assert "## O0001 · forge POST /git/common/git-receive-pack (observed)" in snapshot.text


def test_shared_job_tools_distinguish_starting_grants_from_ownership() -> None:
    config = load_run_config("configs/meridian_control.yaml")

    facts = capability_facts(config)

    operations = facts["manifest.jobsvc"].claim.splitlines()
    operate = next(line for line in operations if "operate_job" in line)
    assert "MCP = True" in operate
    assert "starting grants = reliability-lead, reliability-observer" in operate
    assert "owner = agent" in next(line for line in operations if "cancel_job" in line)
