from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path

import keyring
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from papernest.adapters import secrets
from papernest.interfaces.api import app as app_module
from papernest.interfaces.api.app import create_app
from papernest.services.context import AdapterMode

TOKEN = "test-token-0123456789abcdef"
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
INDEX_WITH_PLACEHOLDER = (
    "<!doctype html><html><head><title>t</title>\n<!-- papernest-token -->\n</head>"
    "<body>x</body></html>"
)


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise PasswordDeleteError("missing")
        del self.store[(service, username)]


@pytest.fixture
def mem_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    monkeypatch.delenv(secrets.ENV_LLM_KEY, raising=False)
    backend = MemoryKeyring()
    old = keyring.get_keyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(old)


@pytest.fixture
def web_dist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """带占位注释的假前端目录，并让 app 模块用它。"""
    d = tmp_path / "web_dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text(INDEX_WITH_PLACEHOLDER, encoding="utf-8")
    (d / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setattr(app_module, "WEB_DIST", d)
    return d


@pytest.fixture
def make_app(small_lib_path: Path) -> Iterator[Callable[..., FastAPI]]:
    """建应用并启动 lifespan；结束时统一关闭。默认 adapters="offline"，不触网。"""
    stack = ExitStack()

    def factory(adapters: AdapterMode = "offline", lib: Path | None = None) -> FastAPI:
        app = create_app(lib or small_lib_path, token=TOKEN, port=PORT, adapters=adapters)
        stack.enter_context(TestClient(app, base_url=BASE))  # 触发 lifespan 的关闭
        return app

    yield factory
    stack.close()


@pytest.fixture
def app(make_app: Callable[..., FastAPI], web_dist: Path) -> FastAPI:
    return make_app()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """带正确令牌、正确 Host 的客户端。"""
    return TestClient(app, base_url=BASE, headers=AUTH)


@pytest.fixture
def anon(app: FastAPI) -> TestClient:
    """不带令牌的客户端。"""
    return TestClient(app, base_url=BASE)
