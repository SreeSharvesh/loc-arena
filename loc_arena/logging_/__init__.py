"""Event logging package.

Enforces fingerprinted, append-only logging and the sealed-vs-mirror split.

Owns the single writer path for every event, so fingerprinting and append-only semantics are guaranteed in
one place, and the trace of each agent's turns.
"""
