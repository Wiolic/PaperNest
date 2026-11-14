from __future__ import annotations

import logging
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError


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
def mem(monkeypatch: pytest.MonkeyPatch) -> MemoryKeyring:
    monkeypatch.delenv(secrets.ENV_LLM_KEY, raising=False)
    backend = MemoryKeyring()
    old = keyring.get_keyring()
    keyring.set_keyring(backend)
    yield backend  # type: ignore[misc]
    keyring.set_keyring(old)


def test_roundtrip_and_delete(mem: MemoryKeyring) -> None:
    assert secrets.get_secret("k") is None
    secrets.set_secret("k", "v1")
    assert secrets.get_secret("k") == "v1"
    secrets.delete_secret("k")
    assert secrets.get_secret("k") is None
    secrets.delete_secret("k")  # 重复删除不报错


def test_env_has_priority_over_keyring(mem: MemoryKeyring, monkeypatch: pytest.MonkeyPatch) -> None:
    assert secrets.llm_key_source() == "none" and secrets.get_llm_api_key() is None
    secrets.set_secret(secrets.LLM_KEY_NAME, "from-keyring")
    assert secrets.llm_key_source() == "keyring"
    assert secrets.get_llm_api_key() == "from-keyring"
    monkeypatch.setenv(secrets.ENV_LLM_KEY, "from-env")
    assert secrets.llm_key_source() == "env"
    assert secrets.get_llm_api_key() == "from-env"


def test_no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from keyring.backends.fail import Keyring as FailKeyring

    monkeypatch.delenv(secrets.ENV_LLM_KEY, raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(FailKeyring())
    try:
        assert secrets.get_secret("k") is None
        assert secrets.llm_key_source() == "none"
        with pytest.raises(PaperNestError) as ei:
            secrets.set_secret("k", "v")
        assert ei.value.code == ErrorCode.NOT_SUPPORTED
    finally:
        keyring.set_keyring(old)


def test_secrets_never_written_plaintext(
    mem: MemoryKeyring, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    value = "sk-test-DISTINCTIVE-0123456789"
    with caplog.at_level(logging.DEBUG):
        secrets.set_secret(secrets.LLM_KEY_NAME, value)
        assert secrets.get_llm_api_key() == value
        secrets.llm_key_source()
    assert value not in caplog.text
    for f in tmp_path.rglob("*"):
        if f.is_file():
            assert value.encode() not in f.read_bytes()
    assert mem.store  # 值只在 keyring 后端里
