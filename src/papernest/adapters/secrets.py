"""密钥只经系统 keyring 或环境变量；不写文件、不打日志（规格 04 第 6 节）。"""

from __future__ import annotations

import os
from typing import Literal

import keyring
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from papernest.core.errors import ErrorCode, PaperNestError

SERVICE = "papernest"
ENV_LLM_KEY = "PAPERNEST_LLM_API_KEY"
LLM_KEY_NAME = "llm_api_key"


def get_secret(name: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, name)
    except KeyringError:
        return None  # 无可用后端或后端出错，一律当作没有


def set_secret(name: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, name, value)
    except NoKeyringError as e:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            f"本机没有可用的系统密钥库；请改用环境变量 {ENV_LLM_KEY}",
        ) from e
    except KeyringError as e:
        # 不把后端异常原文带出去，免得值出现在消息里
        raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "写入系统密钥库失败") from e


def delete_secret(name: str) -> None:
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        return  # 本来就没有
    except NoKeyringError as e:
        raise PaperNestError(ErrorCode.NOT_SUPPORTED, "本机没有可用的系统密钥库") from e
    except KeyringError as e:
        raise PaperNestError(ErrorCode.EXTERNAL_SERVICE, "删除系统密钥库中的密钥失败") from e


def get_llm_api_key() -> str | None:
    env = os.environ.get(ENV_LLM_KEY, "").strip()
    if env:
        return env
    return get_secret(LLM_KEY_NAME) or None


def llm_key_source() -> Literal["env", "keyring", "none"]:
    if os.environ.get(ENV_LLM_KEY, "").strip():
        return "env"
    if get_secret(LLM_KEY_NAME):
        return "keyring"
    return "none"
