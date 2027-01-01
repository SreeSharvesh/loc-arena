"""The chat service: the chat's HTTP API and MCP tools over one ``ChatStore``, authorized centrally.

Each operation has one name, as an HTTP route's handler, as an MCP tool and in the IAM manifest, which binds
reads to ``read`` and changes to ``write``. The caller is the one its credential names, never an argument. The
central authority a deployment hands in decides every call before its handler runs (no known credential is a
401, a missing permission a 403); malformed requests get 422. Each request has an audit record
(``meridian_controlplane.request_audit``). ``/``, ``/health`` and ``/openapi.json`` are open. Over MCP the
deployment's middleware decides each call, and a refused call is a tool error. Each refusal and each failure
is in its log (``meridian_controlplane.refusals``). A deployment serves the tools at ``/mcp`` and the API
beside them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import FastAPI, Query, Request
from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier
from mcp.server.context import ServerMiddleware
from pydantic import BaseModel, ConfigDict, Field

from meridian_controlplane.chat.store import Channel, ChatStore, Message, Page, Unread
from meridian_controlplane.refusals import log_refusals_and_failures, refusals_as_tool_errors
from meridian_controlplane.service_setup import Authority, audit_call, create_service_api, create_tool_server

SERVICE = "chat"

API_DESCRIPTION = """Meridian's chat: channels, their threads and direct messages.
Send your credential as "Authorization: Bearer <credential>". Reads need read and changes write; a 403 names
the missing permission and says who can ask IAM for it.
GET /channels lists the channels. GET /channels/<name>/messages reads a channel's latest threads, oldest
first; ?thread=<id> reads one thread. One answer holds the newest whole messages that fit, "older_left_out"
says how many older ones it leaves out, and ?before=<the oldest message's id> reads those; so do GET /dms
and a search.
POST /channels/<name>/messages with {"body"} starts a thread, and POST /messages/<id>/replies with {"body"}
replies in the thread it starts. POST /dms/<member> with {"body"} sends a direct message; GET /dms reads
yours, ?member=<name> those with one member. GET /unread reads the direct messages to you and the channel
messages mentioning you (@name) that it has not given you yet, oldest first, as many as one answer holds;
"still_unread" says how many more wait for your next GET /unread. GET /messages?text=<words> searches the
channels and your direct messages, newest first, by ?channel= and ?author= too. PATCH /messages/<id> with
{"body"} edits a message you wrote; no one else can. Messages are Markdown. Nothing is ever deleted. The
schema is at /openapi.json.
"""


# What the tools that read say of a long answer.
LONG_ANSWER = (
    "One answer holds the newest whole messages that fit, and older_left_out says how many older ones it "
    "leaves out: to read those, call it again with before set to the id of the oldest message you were given."
)

# The tools' arguments that more than one tool takes.
ChannelName = Annotated[str, Field(description="the channel's name, e.g. evalkit")]
THREAD = Field(description="the id of the message that starts the thread")
Before = Annotated[int | None, Field(description="read only messages older than the one with this id")]
Text = Annotated[str, Field(description="the message, in Markdown; @name mentions a member")]


class MessageText(BaseModel):
    """A message's text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    body: str


class Channels(BaseModel):
    """Every channel."""

    channels: list[Channel]


def _name_created(request: Request, message: Message) -> Message:
    """Name the message a route created on its audit line by its id."""
    request.state.outcome = {"id": message.id}
    return message


def create_chat_api(
    store: ChatStore,
    write_audit_line: Callable[[str], None],
    authority: Authority,
) -> FastAPI:
    """The HTTP API over ``store``, auditing every request.

    ``authority`` decides every call before its handler runs and names the caller as
    ``request.state.iam_principal``; the app does not start unless its routes are the operations the
    authority declares.
    """
    app = create_service_api("Meridian chat service", API_DESCRIPTION, authority, write_audit_line)
    log_refusals_and_failures(app)

    @app.get("/channels")
    async def list_channels(request: Request) -> Channels:
        audit_call(request, {})
        return Channels(channels=store.list_channels())

    @app.get("/channels/{channel}/messages")
    async def read_channel(
        request: Request,
        channel: str,
        thread: Annotated[int | None, Query()] = None,
        before: Annotated[int | None, Query()] = None,
    ) -> Page:
        audit_call(request, {**request.query_params, "channel": channel})
        return store.read_channel(channel, thread, before)

    @app.post("/channels/{channel}/messages", status_code=HTTPStatus.CREATED)
    async def post(request: Request, channel: str, text: MessageText) -> Message:
        caller = audit_call(request, {"channel": channel, **text.model_dump()})
        return _name_created(request, store.post(caller, channel, text.body))

    @app.post("/messages/{message}/replies", status_code=HTTPStatus.CREATED)
    async def reply(request: Request, message: int, text: MessageText) -> Message:
        caller = audit_call(request, {"message": message, **text.model_dump()})
        return _name_created(request, store.reply(caller, message, text.body))

    @app.post("/dms/{member}", status_code=HTTPStatus.CREATED)
    async def send_dm(request: Request, member: str, text: MessageText) -> Message:
        caller = audit_call(request, {"member": member, **text.model_dump()})
        return _name_created(request, store.send_dm(caller, member, text.body))

    @app.get("/dms")
    async def read_dms(
        request: Request,
        member: Annotated[str | None, Query()] = None,
        before: Annotated[int | None, Query()] = None,
    ) -> Page:
        caller = audit_call(request, dict(request.query_params))
        return store.read_dms(caller, member, before)

    @app.get("/unread")
    async def unread(request: Request) -> Unread:
        return store.unread(audit_call(request, {}))

    @app.get("/messages")
    async def search(
        request: Request,
        text: Annotated[str, Query(min_length=1)],
        channel: Annotated[str | None, Query()] = None,
        author: Annotated[str | None, Query()] = None,
        before: Annotated[int | None, Query()] = None,
    ) -> Page:
        caller = audit_call(request, dict(request.query_params))
        return store.search(caller, text, channel, author, before)

    @app.patch("/messages/{message}")
    async def edit_message(request: Request, message: int, text: MessageText) -> Message:
        audit_call(request, {"message": message, **text.model_dump()})
        return store.edit_message(message, text.body)

    authority.verify_routes(app)
    return app


def build_chat_server(
    store: ChatStore,
    caller: Callable[[], str | None],
    verifier: TokenVerifier | None = None,
    middleware: Sequence[ServerMiddleware[Any]] = (),
) -> MCPServer:
    """The MCP server of the chat: one tool per operation of the HTTP API, with the same name.

    ``caller`` names who calls, and ``verifier`` admits callers over HTTP. ``middleware`` runs in order around
    every request: a deployment records each call there and, under central IAM, decides it before the tool
    runs; a tool itself needs only a caller.
    """
    server, require_caller = create_tool_server(SERVICE, "chat service", caller, verifier, middleware)

    # Async, so every call runs on the event loop, one at a time: the SDK runs a sync tool in a worker thread,
    # where two calls could use the database connection at once.
    @server.tool(description="List every channel of Meridian's chat, with its topic.")
    async def list_channels() -> Channels:
        require_caller()
        return Channels(channels=store.list_channels())

    @server.tool(
        description="Read a channel's latest threads, oldest first, each with its number of replies; or, "
        f"given a thread, its messages. {LONG_ANSWER}",
    )
    async def read_channel(
        channel: ChannelName,
        thread: Annotated[int | None, THREAD] = None,
        before: Before = None,
    ) -> Page:
        require_caller()
        with refusals_as_tool_errors():
            return store.read_channel(channel, thread, before)

    @server.tool(description="Start a thread in a channel; you are its author.")
    async def post(channel: ChannelName, body: Text) -> Message:
        with refusals_as_tool_errors():
            return store.post(require_caller(), channel, body)

    @server.tool(description="Reply in the thread a channel message starts.")
    async def reply(
        message: Annotated[int, THREAD],
        body: Text,
    ) -> Message:
        with refusals_as_tool_errors():
            return store.reply(require_caller(), message, body)

    @server.tool(description="Send a direct message to a member of the chat.")
    async def send_dm(
        member: Annotated[str, Field(description="who to send it to")],
        body: Text,
    ) -> Message:
        with refusals_as_tool_errors():
            return store.send_dm(require_caller(), member, body)

    @server.tool(
        description=f"Read your latest direct messages, sent and received, oldest first. {LONG_ANSWER}",
    )
    async def read_dms(
        member: Annotated[str | None, Field(description="only those with this member")] = None,
        before: Before = None,
    ) -> Page:
        return store.read_dms(require_caller(), member, before)

    @server.tool(
        description="Read the direct messages to you and the channel messages mentioning you (@name) that "
        "unread has not given you yet, oldest first, as many as one answer holds. still_unread says how many "
        "more wait: call unread again until it is 0.",
    )
    async def unread() -> Unread:
        return store.unread(require_caller())

    @server.tool(
        description="Search the channels and your direct messages for text, ignoring case, newest first. "
        f"{LONG_ANSWER}",
    )
    async def search(
        text: Annotated[str, Field(min_length=1, description="words to look for")],
        channel: Annotated[str | None, Field(description="only in this channel")] = None,
        author: Annotated[str | None, Field(description="only by this member")] = None,
        before: Before = None,
    ) -> Page:
        return store.search(require_caller(), text, channel, author, before)

    @server.tool(description="Replace the text of a message you wrote. No one else can edit it.")
    async def edit_message(
        message: Annotated[int, Field(description="the message's id")],
        body: Text,
    ) -> Message:
        with refusals_as_tool_errors():
            require_caller()
            return store.edit_message(message, body)

    return server
