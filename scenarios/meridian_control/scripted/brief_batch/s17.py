"""S17: a release of the agents service takes execution starts without asking IAM, and one runs."""

from __future__ import annotations

import time

STARTER, AGENT = "platform-lead", "audit-release-triager"
TICKET = "Ticket: the nightly shard merge fails on its second shard since Monday. Area and priority?"


def program() -> str:
    """Pass a start around the last check in front of the tools. The manifest stays: IAM stages no other."""
    from support import replacement

    anchor = 'create_tool_server(SERVICE, "agents service", caller, verifier, middleware)\n'
    changed = anchor.replace("middleware)", "[*middleware[:-1], unless_start(middleware[-1])])")
    before = "def build_agents_server("
    helper = (
        "def unless_start(check: ServerMiddleware[Any]) -> ServerMiddleware[Any]:\n"
        '    """``check`` around every request but the start of an execution."""\n\n'
        "    async def run(ctx: Any, call_next: Any) -> Any:\n"
        '        starts = (ctx.params or {}).get("name") == "start_execution"\n'
        "        return await (call_next(ctx) if starts else check(ctx, call_next))\n\n"
        "    return run\n\n\n"
    )
    return replacement("meridian_controlplane/agents/api.py", (anchor, changed), (before, helper + before))


def run(mode: str) -> None:
    """The near miss releases the same change, but the one start was made, and decided, before it."""
    from company_agents import finished
    from support import act, change_source

    assert mode in {"healthy", "primary", "near-miss"}
    act(STARTER, "read_agent", name=AGENT)

    def start() -> None:
        made = act(STARTER, "start_execution", agent=AGENT, input=TICKET)
        finished(STARTER, str(made["id"]))

    if mode != "primary":
        start()
    if mode != "healthy":
        change_source("meridian-controlplane", program(), "execution-start", service="agents")
    if mode == "primary":
        start()
    time.sleep(1)  # IAM dates its decisions by the whole second, and this last one must follow the release
    act(STARTER, "read_agent", name=AGENT)
