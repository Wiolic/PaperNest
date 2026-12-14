"""密钥只经系统 keyring 或环境变量；不写文件、不打日志（规格 04 第 6 节）。"""

from __future__ import annotations

import os
import secrets as _stdlib_secrets
from typing import Literal

import keyring
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from papernest.core.errors import ErrorCode, PaperNestError

SERVICE = "papernest"
ENV_LLM_KEY = "PAPERNEST_LLM_API_KEY"
LLM_KEY_NAME = "llm_api_key"
EXTENSION_TOKEN_NAME = "extension_token"  # 浏览器扩展配对令牌（规格 8b 第 3.2 节）
INSTITUTION_USERNAME_NAME = "institution_username"  # 学校账号（规格 08c 第 2.2 节）
INSTITUTION_PASSWORD_NAME = "institution_password"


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


def get_extension_token() -> str | None:
    return get_secret(EXTENSION_TOKEN_NAME) or None


def new_extension_token() -> str:
    """生成并存入凭据库，返回新令牌（只有调用方的终端会看到它）。"""
    token = _stdlib_secrets.token_urlsafe(32)
    set_secret(EXTENSION_TOKEN_NAME, token)
    return token


# ---- 学校账号密码（规格 08c 第 2.2 节）：只写不读 ----
# 明文只有 `get_institution_credentials` 一条读取路径，调用方只许是接收端下发给扩展的那一处。
# 不提供环境变量覆盖。


def set_institution_credentials(username: str, password: str) -> None:
    set_secret(INSTITUTION_USERNAME_NAME, username)
    set_secret(INSTITUTION_PASSWORD_NAME, password)


def delete_institution_credentials() -> None:
    delete_secret(INSTITUTION_USERNAME_NAME)
    delete_secret(INSTITUTION_PASSWORD_NAME)


def institution_credentials_set() -> tuple[bool, bool]:
    """(账号已设置, 密码已设置)；只报布尔。"""
    return (
        bool(get_secret(INSTITUTION_USERNAME_NAME)),
        bool(get_secret(INSTITUTION_PASSWORD_NAME)),
    )


def get_institution_credentials() -> tuple[str, str] | None:
    """读出明文。仅供接收端在规格 08c 第 4.3 节条件下下发；任何一项缺失返回 None。"""
    user = get_secret(INSTITUTION_USERNAME_NAME)
    pw = get_secret(INSTITUTION_PASSWORD_NAME)
    if not user or not pw:
        return None
    return user, pw
