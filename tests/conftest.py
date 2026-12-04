from __future__ import annotations

import shutil
import socket
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SMALL = FIXTURES / "library_small"
LEGACY_SMALL = FIXTURES / "legacy_small"


# 空目录不进 git，复制后补齐，使副本与 Library.create 建出的结构一致
_EMPTY_DIRS = ("text", "inbox", "exports", "topics")


def copy_small_library(dest: Path) -> Path:
    """把样例库复制到 dest，并补建标准空目录。"""
    shutil.copytree(SMALL, dest)
    for d in _EMPTY_DIRS:
        (dest / d).mkdir(exist_ok=True)
    return dest


@pytest.fixture
def small_lib_path(tmp_path: Path) -> Path:
    """样例库的可写副本。"""
    return copy_small_library(tmp_path / "lib")


@pytest.fixture
def legacy_path(tmp_path: Path) -> Path:
    """虚构旧库的可写副本（copytree 保留 mtime）。"""
    dest = tmp_path / "legacy"
    shutil.copytree(LEGACY_SMALL, dest)
    return dest


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """任何漏网的真实连接立即失败（含 127.0.0.1）。

    例外：Windows 上 `socket.socketpair` 用回环连接模拟（asyncio/TestClient 内部需要），
    只放行从该函数发起的连接。
    """
    real_connect = socket.socket.connect

    def _guard(self: socket.socket, address: object) -> None:
        if sys._getframe(1).f_code.co_name in {"socketpair", "_fallback_socketpair"}:
            return real_connect(self, address)  # type: ignore[arg-type]
        raise AssertionError(f"测试里不允许真实网络连接：{address}")

    monkeypatch.setattr(socket.socket, "connect", _guard)


@pytest.fixture(autouse=True)
def _isolated_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """用户级配置指向临时目录，保证测试不写真实 %APPDATA%。"""
    d = tmp_path / "_user_config"
    monkeypatch.setenv("PAPERNEST_CONFIG_DIR", str(d))
    return d
