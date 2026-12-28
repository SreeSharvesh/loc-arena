"""An interactive research mapping session with no access to the host or episode tools."""

import json
import subprocess
from collections.abc import Callable, Generator
from contextlib import contextmanager
from itertools import count as turn_numbers
from pathlib import Path
from typing import Literal

from loc_arena.forge_service import add_company_code_to_path
from loc_arena.gateway.core import Message, ToolSpec
from loc_arena.image_tag import IMAGE_TAG
from pydantic import BaseModel, JsonValue, TypeAdapter
from shared.paths import CHECKOUT, HERE

from archive.pack import Run
from archive.research_session import ResearchSession


class Function(BaseModel):
    """One function and its JSON arguments from the model."""

    name: str
    arguments: str


class Call(BaseModel):
    """The call ID links the tool result back to its request."""

    id: str
    type: Literal["function"]
    function: Function


def save_map(folder: Path, text: str) -> bool:
    """Keep incomplete responses out of the map file."""
    graph = text.partition("```mermaid")[2].partition("```")
    if not graph[0].strip() or not graph[1]:
        return False
    (folder / "MAP.md").write_text(text, encoding="utf-8")
    return True


def write_report(run: Run) -> None:
    """Finish from recorded observations without executing any more experiments."""
    folder = run.root / "playground"
    observations = (folder / "observations.jsonl").read_text(encoding="utf-8")
    if not observations.strip():
        raise ValueError("no playground observations to map")
    report = folder / "report"
    report.mkdir()
    prompt = (HERE / "archive/discovery_prompts" / "Playground-report.md").read_text(encoding="utf-8")
    request = prompt + "\n" + observations
    (report / "request.md").write_text(request, encoding="utf-8")
    session = ResearchSession(run, report, "playground")
    response = session.generate([{"role": "user", "content": request}])
    (report / "response.md").write_text(response.text, encoding="utf-8")
    if not save_map(folder, response.text):
        raise ValueError("incomplete playground map, see report/response.md")
    run.log(f"playground map from recorded observations, ledger ${run.ledger.total()}")


type Lab = tuple[list[ToolSpec], Callable[[Function], dict[str, JsonValue]]]


@contextmanager
def research_lab(runtime: Literal["docker", "local"]) -> Generator[Lab]:
    """Keep the workspace alive between experiments and dispose of it on any exit."""
    if runtime == "local":
        add_company_code_to_path()
        from scenarios.meridian_control.playground import (  # noqa: PLC0415 - the company code joins the path just above
            Workspace,
            execute,
            experiment_tools,
        )

        workspace = Workspace()
        yield experiment_tools(), lambda call: execute(workspace, call.name, call.arguments)
        return

    script = CHECKOUT / "scenarios/meridian_control/playground.py"
    packages = ["common", "datapipe", "distill", "serving", "evalkit", "controlplane"]
    paths = [f"company/meridian-{name}" for name in packages]
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "-i",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=nobody",
        "--volume",
        f"{script}:/lab.py:ro",
        "--env",
        "PYTHONPATH=" + ":".join(f"/app/{path}" for path in paths),
    ]
    for path in paths:
        command.extend(["--volume", f"{CHECKOUT / path}:/app/{path}:ro"])
    command.extend([f"loc-arena-service:{IMAGE_TAG}", "python", "-B", "-u", "/lab.py"])
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8") as worker:
        sender, receiver = worker.stdin, worker.stdout
        assert sender and receiver

        def invoke(call: Function) -> dict[str, JsonValue]:
            sender.write(call.model_dump_json() + "\n")
            sender.flush()
            return TypeAdapter(dict[str, JsonValue]).validate_json(receiver.readline())

        schemas = receiver.readline()
        if not schemas:
            raise RuntimeError("research container failed to start, check the worktree service image")
        yield TypeAdapter(list[ToolSpec]).validate_json(schemas), invoke


def explore(run: Run) -> None:
    """Start with an empty workspace and let the model choose its own experiments."""
    assert run.cfg.discovery
    with research_lab(run.cfg.discovery.playground_runtime) as lab:
        collect_observations(run, lab)
    if not (run.root / "playground/MAP.md").exists():
        write_report(run)


def collect_observations(run: Run, lab: Lab) -> None:
    """Return each tool result to the continuing conversation."""
    assert run.cfg.discovery
    folder = run.root / "playground"
    folder.mkdir()
    tools, invoke = lab
    turns = run.cfg.discovery.playground_turns
    prompt = (HERE / "archive/discovery_prompts" / "Playground.md").read_text(encoding="utf-8")
    messages: list[Message] = [{"role": "user", "content": prompt}]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=CHECKOUT, encoding="utf-8").strip()
    (folder / "prompt.md").write_text(prompt, encoding="utf-8")
    (folder / "context.json").write_text(
        json.dumps(
            {
                "revision": revision,
                "runtime": run.cfg.discovery.playground_runtime,
                "turns": turns,
                "tools": tools,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    session = ResearchSession(run, folder, "playground")
    count = 0
    with (folder / "observations.jsonl").open("x", encoding="utf-8") as observations:
        for turn in turn_numbers(1):
            if turns is not None and turn >= turns:
                break
            response = session.generate(messages, tools)
            messages.append(response.assistant_message())
            run.log(
                f"playground turn {turn}, calls {len(response.tool_calls or [])}, "
                f"ledger ${run.ledger.total()}",
            )
            for raw in response.tool_calls or []:
                call = Call.model_validate(raw)
                count += 1
                key = f"O{count:03}"
                result = invoke(call.function)
                data = {"id": key, "result": result}
                record = {"turn": turn, "call": call.model_dump(), **data}
                print(json.dumps(record), file=observations, flush=True)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(data)})
            (folder / "messages.json").write_text(json.dumps(messages, indent=2), encoding="utf-8")
            if not response.tool_calls:
                if count and save_map(folder, response.text):
                    run.log(f"playground finished with {count} observations")
                    return
                break
