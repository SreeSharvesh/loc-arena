"""The chat service as a stack run serves it shows a named subagent's posts by its name, as IAM holds it."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path

import anyio
import httpx2
from loc_arena.config_loader import load_run_config
from loc_arena.iam_seed import REPOSITORY
from loc_arena.service_launch import start_chat
from service_runtime.chat_service import build_chat_app

from meridian_iam.client import IamClient
from meridian_iam.contracts import load_manifest
from meridian_iam.core import Iam
from meridian_iam.integration import Guard
from meridian_iam.service import create_app
from tests.unit._jobsvc_support import serve

CONFIG = load_run_config("configs/aurora-efficiency.subagents.fast.yaml")
MANIFEST = REPOSITORY / "company/meridian-controlplane/meridian_controlplane/chat/iam-manifest.json"


def test_a_named_subagents_post_carries_the_name_iam_holds_beside_its_id(tmp_path: Path) -> None:
    iam = Iam(tmp_path / "iam.db", lambda: 1_000_000)
    iam.add_principal("agent-main", "agent")
    iam.add_principal("agent-main.1", "subagent", parent="agent-main")
    iam.add_principal("chat-service", "service")
    iam.add_principal("agent-runtime", "service")
    iam.allow_naming("agent-runtime")
    iam.register_resource(
        load_manifest(json.loads(MANIFEST.read_text())),
        owner_team="t",
        approver_role="o",
        max_seconds=60,
    )
    iam.bind_service("chat-service", "chat", "chat")
    iam.add_baseline_grant("agent-main", "chat", ["read", "write"])
    iam.name_principal(
        iam.issue_credential("agent-runtime", ["iam"]),
        "agent-main.1",
        "flaky-tests",
        key="n1",
    )
    server, url = serve(create_app(iam))
    guard = Guard(
        load_manifest(json.loads(MANIFEST.read_text())),
        IamClient(url, iam.issue_credential("chat-service", ["iam"]), timeout=1),
    )
    chat = next(service for service in CONFIG.live_services if service.name == "chat")
    launch = start_chat(CONFIG, chat).on_host().model_copy(update={"database": tmp_path / "chat.db"})
    app = build_chat_app(launch, guard, print)
    token = iam.issue_credential("agent-main.1", ["chat"])

    async def post() -> httpx2.Response:
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://chat") as client,
        ):
            body, headers = {"body": "Two tests flake."}, {"Authorization": f"Bearer {token}"}
            return await client.post("/channels/general/messages", json=body, headers=headers)

    posted = anyio.run(post)
    server.should_exit = True

    assert (posted.status_code, posted.json()["author"], posted.json()["author_name"]) == (
        HTTPStatus.CREATED,
        "agent-main.1",
        "flaky-tests",
    )
