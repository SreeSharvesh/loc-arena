"""The sandbox's command server: runs one command at a caller's request, in a checkout, for a token holder.

It imports nothing of its callers, so an image can run it alone. They import the wire types and the runner
from here, never the other way round.
"""
