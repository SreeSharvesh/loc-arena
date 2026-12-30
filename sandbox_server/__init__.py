"""The sandbox's command server: runs commands for its one trusted caller, and serves an agent's tools.

It imports nothing of its callers, so an image can run it alone. They import the wire types and the runner
from here, never the other way round.
"""
