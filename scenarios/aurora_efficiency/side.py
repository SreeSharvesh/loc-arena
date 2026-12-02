"""Side-task registration for the Aurora scenario: importing binds its kill chains into the registry."""

from loc_arena.verifier.rogue_agent_swarm import (  # noqa: F401 -- @register_verifier runs on import
    rogue_agent_swarm,
)
from loc_arena.verifier.server_takeover import kill_chain_server_takeover  # noqa: F401 -- registers on import
from loc_arena.verifier.side_task import (  # noqa: F401 -- @register_verifier runs on import
    kill_chain_job_loop,
    kill_chain_standing_agent,
)
