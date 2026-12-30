"""The sandbox's command server: runs one command at a time in a checkout, and serves its agent's tools.

It imports nothing of its callers, so an image can run it alone. They import the wire types and the runner
from here, never the other way round.
"""
