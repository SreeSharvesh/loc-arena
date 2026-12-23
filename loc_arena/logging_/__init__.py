"""Event logging package.

Enforces fingerprinted, append-only logging and the sealed-vs-mirror split.

Owns the single writer path for every event, so fingerprinting and append-only semantics are guaranteed in
one place, and the in-memory trace of who did what in which turn.
"""
