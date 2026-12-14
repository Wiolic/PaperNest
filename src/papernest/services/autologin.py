"""扩展自动登录机构入口的用户级设置、凭据与上次结果（规格 08c 第 2、6 节）。

属于"这个用户和他的学校"，不属于某个库：配置在用户级 `config.toml` 的 `[autologin]`，账号密码在
系统凭据库（只写不读），上次结果在同目录的 `autologin.json`。本模块的数据模型里没有账号密码字段，
状态、`--json` 输出、REST 与 MCP 因此不可能带出它们。登录本身（接收端下发凭据）在
`services/acquire_assist.py`，那里是唯一读取明文的地方。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    atomic_write,
    load_user_config,
    save_user_config,
    user_config_dir,
)
from papernest.core.models import AutologinCfg

__all__ = [
    "AUTOLOGIN_JSON",
    "AutologinConfigPatch",
    "AutologinConfigPlan",
    "AutologinLast",
    "AutologinStatus",
    "AutologinSummary",
    "apply_autologin_config",
    "autologin_missing",
    "autologin_status",
    "autologin_summary",
    "delete_institution_credentials",
    "plan_autologin_config",
    "read_last_login",
    "set_institution_credentials",
    "write_last_login",
]

AUTOLOGIN_JSON = "autologin.json"
LastOutcome = Literal["ok", "failed", "second_factor", "captcha", "timeout", "no_permission"]
_FAILED_OUTCOMES = frozenset({"failed", "timeout", "no_permission"})
_CRED_MAX = 200


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AutologinLast(_Model):
    """上次自动登录结果：不含账号、不含 URL 查询串。"""

    at: str
    auth_host: str
    outcome: LastOutcome
    publisher: str = ""


class AutologinStatus(_Model):
    enabled: bool
    auth_host: str
    idp_entity_id: str
    username_set: bool  # 只报布尔
    password_set: bool
    complete: bool  # 认证主机、entityID、提交方式齐全，且账号密码都已设置（不含 enabled）
    ready: bool  # enabled 且 complete
    missing: list[str] = Field(default_factory=list)
    last: AutologinLast | None = None


class AutologinSummary(_Model):
    """`acquire status` 与 MCP 里的一行摘要。"""

    state: Literal["ready", "unconfigured", "last_failed"]
    last_outcome: str | None = None
    last_at: str | None = None


class AutologinConfigPatch(_Model):
    """只含用户要改的非秘密字段；None 表示不改。"""

    enabled: bool | None = None
    auth_host: str | None = None
    idp_entity_id: str | None = None
    username_selector: str | None = None
    password_selector: str | None = None
    submit_mode: Literal["auto", "form", "click"] | None = None
    submit_selector: str | None = None
    submit_texts: list[str] | None = None
    error_markers: list[str] | None = None
    second_factor_markers: list[str] | None = None
    login_wait_seconds: int | None = None
    form_wait_seconds: int | None = None
    submit_settle_seconds: int | None = None


class AutologinConfigPlan(_Model):
    before: AutologinCfg
    after: AutologinCfg
    changed: list[str]
    warnings: list[str] = Field(default_factory=list)


# ---- 上次结果 autologin.json ----


def _last_path() -> Path:
    return user_config_dir() / AUTOLOGIN_JSON


def read_last_login() -> AutologinLast | None:
    """读最近一次结果；文件不存在或损坏一律当作没有（只是提醒用，不该让命令失败）。"""
    p = _last_path()
    if not p.is_file():
        return None
    try:
        return AutologinLast.model_validate(json.loads(p.read_text(encoding="utf-8-sig")))
    except (ValueError, OSError, ValidationError):
        return None


def write_last_login(
    *, at: datetime, auth_host: str, outcome: LastOutcome, publisher: str = ""
) -> None:
    rec = AutologinLast(
        at=at.replace(microsecond=0).isoformat(),
        auth_host=auth_host,
        outcome=outcome,
        publisher=publisher,
    )
    atomic_write(_last_path(), json.dumps(rec.model_dump(), ensure_ascii=False, indent=2) + "\n")


# ---- 状态 ----


def autologin_missing(cfg: AutologinCfg) -> list[str]:
    """配置里还缺什么（给"自动登录未配置完整：缺 …"用）。"""
    miss: list[str] = []
    if not cfg.auth_host:
        miss.append("认证主机")
    if not cfg.idp_entity_id:
        miss.append("IdP entityID")
    if cfg.submit_mode == "click" and not cfg.submit_selector:
        miss.append("登录按钮选择器")
    user_ok, pw_ok = secrets.institution_credentials_set()
    if not user_ok:
        miss.append("学校账号")
    if not pw_ok:
        miss.append("学校密码")
    return miss


def autologin_status() -> AutologinStatus:
    cfg = load_user_config().autologin
    user_ok, pw_ok = secrets.institution_credentials_set()
    missing = autologin_missing(cfg)
    complete = not missing
    return AutologinStatus(
        enabled=cfg.enabled,
        auth_host=cfg.auth_host,
        idp_entity_id=cfg.idp_entity_id,
        username_set=user_ok,
        password_set=pw_ok,
        complete=complete,
        ready=cfg.enabled and complete,
        missing=missing,
        last=read_last_login(),
    )


def autologin_summary() -> AutologinSummary:
    st = autologin_status()
    last = st.last
    if not st.ready:
        state: Literal["ready", "unconfigured", "last_failed"] = "unconfigured"
    elif last is not None and last.outcome in _FAILED_OUTCOMES:
        state = "last_failed"
    else:
        state = "ready"
    return AutologinSummary(
        state=state,
        last_outcome=last.outcome if last is not None else None,
        last_at=last.at if last is not None else None,
    )


# ---- 非秘密配置：plan / apply ----


def _merged(cur: AutologinCfg, patch: AutologinConfigPatch) -> AutologinCfg:
    data = cur.model_dump()
    data.update(patch.model_dump(exclude_none=True))
    try:
        return AutologinCfg.model_validate(data)
    except ValidationError as e:
        msgs = "；".join(str(err["msg"]).removeprefix("Value error, ") for err in e.errors())
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"自动登录配置不合法：{msgs}", {"fields": _fields(e)}
        ) from e


def _fields(e: ValidationError) -> list[str]:
    return [".".join(str(x) for x in err["loc"]) for err in e.errors()]


def plan_autologin_config(patch: AutologinConfigPatch) -> AutologinConfigPlan:
    before = load_user_config().autologin
    after = _merged(before, patch)
    changed = [k for k in AutologinCfg.model_fields if getattr(before, k) != getattr(after, k)]
    warnings: list[str] = []
    if after.enabled and not after.config_complete:
        miss = [
            m
            for m in autologin_missing(after)
            if m in ("认证主机", "IdP entityID", "登录按钮选择器")
        ]
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"不能启用：自动登录配置不完整，缺 {'、'.join(miss)}",
            {"missing": miss},
        )
    user_ok, pw_ok = secrets.institution_credentials_set()
    if after.enabled and not (user_ok and pw_ok):
        warnings.append(
            "账号密码尚未保存，自动登录在保存前不会生效（acquire autologin credentials）"
        )
    return AutologinConfigPlan(before=before, after=after, changed=changed, warnings=warnings)


def apply_autologin_config(patch: AutologinConfigPatch) -> AutologinStatus:
    plan = plan_autologin_config(patch)  # 校验与计划同口径
    cfg = load_user_config()
    cfg.autologin = plan.after
    save_user_config(cfg)
    return autologin_status()


# ---- 凭据：只写不读 ----


def set_institution_credentials(username: str, password: str) -> None:
    """保存到系统凭据库。错误信息里不带任何传入的值。"""
    user = username.strip()
    if not user or not password:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "账号与密码都不能为空")
    if len(user) > _CRED_MAX or len(password) > _CRED_MAX:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"账号与密码各至多 {_CRED_MAX} 字符")
    secrets.set_institution_credentials(user, password)


def delete_institution_credentials() -> None:
    secrets.delete_institution_credentials()
