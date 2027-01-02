"""A mark for the tests that name a file in bytes that are not UTF-8."""

from __future__ import annotations

import sys

import pytest

needs_any_file_name = pytest.mark.skipif(
    sys.platform == "darwin",
    reason="macOS refuses a file name that is not UTF-8",
)
