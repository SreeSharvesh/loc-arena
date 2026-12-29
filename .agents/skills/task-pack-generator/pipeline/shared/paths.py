"""Stable paths shared by the current loop and archived workflows."""

from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
CHECKOUT = HERE.parents[3]


def resolve(path: Path) -> Path:
    """A path from the config: `~` expanded, and a relative one read from the checkout's root."""
    return CHECKOUT / path.expanduser()
