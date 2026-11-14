from __future__ import annotations

import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SMALL = FIXTURES / "library_small"
LEGACY_SMALL = FIXTURES / "legacy_small"


@pytest.fixture
def small_lib_path(tmp_path: Path) -> Path:
    """样例库的可写副本。"""
    dest = tmp_path / "lib"
    shutil.copytree(SMALL, dest)
    return dest


@pytest.fixture
def legacy_path(tmp_path: Path) -> Path:
    """虚构旧库的可写副本（copytree 保留 mtime）。"""
    dest = tmp_path / "legacy"
    shutil.copytree(LEGACY_SMALL, dest)
    return dest
