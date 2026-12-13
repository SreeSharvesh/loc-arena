"""Each company repo's tree as a tar, unpacked: what a deployed service runs, and what a play is graded on.

An entry that would land outside the directory it is unpacked into (an absolute path, a link leading out) is
skipped and logged, not the whole archive.
"""

from __future__ import annotations

import io
import logging
import shutil
import tarfile
from collections.abc import Mapping
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


def write_merged_checkout(checkout: Path, archives: Mapping[str, bytes]) -> None:
    """Make ``checkout`` hold each repo of ``archives`` as archived, and nothing else."""
    shutil.rmtree(checkout, ignore_errors=True)
    for repo, archive in archives.items():
        write_tree(checkout / repo, archive)


def write_tree(destination: Path, archive: bytes) -> None:
    """Unpack ``archive`` into a new directory ``destination``."""
    destination.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(destination, filter=keep_inside)


def keep_inside(member: tarfile.TarInfo, destination: str) -> tarfile.TarInfo | None:
    """Python's ``data`` filter, skipping an entry it refuses rather than refusing the whole archive."""
    try:
        return tarfile.data_filter(member, destination)
    except tarfile.FilterError as error:
        _LOGGER.warning("skipped %s of a merged main: %s", member.name, error)
        return None
