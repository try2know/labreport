"""Shared pytest hooks for the labreport test suite."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

_TEMP_DIR_RE = re.compile(r"^\.labreport-test-[0-9a-f]{32}$")


@pytest.fixture(scope="session", autouse=True)
def _cleanup_repo_temp_dirs():
    """Remove leftover test temp dirs created under the repository root.

    Several tests build throwaway workspaces next to the repository (instead of
    the system temp dir) so they also work in sandboxes that restrict writes
    outside the project. If a test fails midway, its context manager never runs
    its cleanup; this session hook guarantees the repository stays clean.
    """
    repo_root = Path(__file__).resolve().parent.parent
    yield
    for path in repo_root.iterdir():
        if path.is_dir() and _TEMP_DIR_RE.match(path.name):
            shutil.rmtree(path, ignore_errors=True)
