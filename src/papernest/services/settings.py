"""库配置、profile、词表的读写与 LLM 用量汇总（规格 06 第 2、4 节）。

写操作成对提供 plan_*（只算差异，不写盘）与 apply_*（写锁内重算并 atomic_write）。
"""

from __future__ import annotations

import difflib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ValidationError

from papernest.adapters import secrets
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    CONFIG_NAME,
    Library,
    load_user_config,
    render_config,
    save_user_config,
)
from papernest.core.models import LibraryConfig
from papernest.core.state import UsageSummaryRow
from papernest.core.vocab import Vocab, parse_discovery
from papernest.services.context import ServiceContext

# format_version 在 [library] 节里，不在可改范围内
EDITABLE_SECTIONS = (
    "llm",
    "ingest",
    "note",
    "network",
    "acquire",
    "discovery",
    "word",
    "web",
)
# Vocab 只加载这三个文件；discovery.yaml 由 core.vocab.load_discovery 独立处理，
# 这里只做文本读写与 parse_discovery 校验（不进 VOCAB_FILES，免得被当成 Vocab 的文件）
DISCOVERY_NAME = "discovery"
VOCAB_FILES: dict[str, frozenset[str]] = {
    "tags": frozenset({"tags"}),
    "journals": frozenset({"journals"}),
    "characterization": frozenset({"prefixes", "methods"}),
}


def _diff(old: str, new: str, name: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return _lf(path.read_bytes().decode("utf-8-sig"))


# ---- 库信息 ----


class VocabCounts(BaseModel):
    tags: int
    journals: int
    characterization: int


class LibraryInfo(BaseModel):
    root: str
    name: str
    format_version: int
    papers: int
    vocab: VocabCounts


def library_info(ctx: ServiceContext) -> LibraryInfo:
    lib = ctx.library
    return LibraryInfo(
        root=str(lib.root.resolve()),
        name=lib.config.library.name,
        format_version=lib.config.library.format_version,
        papers=len(lib.list_citekeys()),
        vocab=VocabCounts(
            tags=len(ctx.vocab.tags),
            journals=len(ctx.vocab.journals),
            characterization=len(ctx.vocab.methods),
        ),
    )


class RecentLibrary(BaseModel):
    path: str
    exists: bool  # 该位置现在是否仍有文献库


def recent_libraries() -> list[RecentLibrary]:
    """用户级配置里的最近使用列表（最近的在前），附每个路径是否仍存在。"""
    cfg = load_user_config()
    return [
        RecentLibrary(path=p, exists=(Path(p) / CONFIG_NAME).is_file())
        for p in cfg.recent_libraries
    ]


def forget_recent_library(path: str) -> list[RecentLibrary]:
    """把一项从最近使用列表里拿掉（只改用户级配置，不碰那个文件夹），返回新列表。"""
    key = os.path.normcase(str(Path(path).resolve()))
    cfg = load_user_config()
    cfg.recent_libraries = [
        p for p in cfg.recent_libraries if os.path.normcase(str(Path(p).resolve())) != key
    ]
    save_user_config(cfg)
    return recent_libraries()


def init_library(path: Path, name: str) -> LibraryInfo:
    """创建空库并返回其信息。"""
    Library.create(path, name)
    ctx = ServiceContext.open(path)
    try:
        return library_info(ctx)
    finally:
        ctx.close()


class InitPlan(BaseModel):
    """`init_library` 将要做的事（只描述，不写盘）。"""

    path: str
    name: str
    will_create: list[str]


def plan_init_library(path: Path, name: str) -> InitPlan:
    """预览建库：目标位置已有库时与真正建库一样报 library_exists。"""
    target = Path(path)
    if (target / CONFIG_NAME).exists():
        raise PaperNestError(
            ErrorCode.LIBRARY_EXISTS, f"该位置已有文献库：{target}", {"root": str(target)}
        )
    return InitPlan(
        path=str(target.resolve()),
        name=name,
        will_create=[
            CONFIG_NAME,
            "profile.md",
            "notes/",
            "papers/",
            "text/",
            "topics/",
            "data/",
            "vocab/",
            "inbox/",
            "exports/",
            ".papernest/",
        ],
    )


# ---- LLM 密钥（值只进 keyring，永不回显） ----


class KeyStatus(BaseModel):
    source: Literal["env", "keyring", "none"]


def key_status() -> KeyStatus:
    return KeyStatus(source=secrets.llm_key_source())


def set_llm_key(ctx: ServiceContext, key: str) -> KeyStatus:
    value = key.strip()
    if not value:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "密钥不能为空")
    secrets.set_secret(secrets.LLM_KEY_NAME, value)
    ctx.reload_llm()
    return key_status()


def delete_llm_key(ctx: ServiceContext) -> KeyStatus:
    secrets.delete_secret(secrets.LLM_KEY_NAME)
    ctx.reload_llm()
    return key_status()


# ---- 库配置 ----


class LibraryConfigInfo(BaseModel):
    path: str
    config: dict[str, Any]


class ConfigChange(BaseModel):
    """一次库配置修改的预览或结果。"""

    key: str
    old_value: Any
    new_value: Any
    changed: bool
    diff: str
    applied: bool = False


def show_library_config(ctx: ServiceContext) -> LibraryConfigInfo:
    return LibraryConfigInfo(
        path=str(ctx.library.root / "papernest.toml"),
        config=ctx.library.config.model_dump(mode="json"),
    )


def _bad_arg(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _compute_config_change(ctx: ServiceContext, key: str, value: str) -> tuple[ConfigChange, Any]:
    section, dot, field = key.partition(".")
    if not dot or not field or "." in field:
        raise _bad_arg(f"键应形如 llm.model_extract：{key!r}", key=key)
    if section not in EDITABLE_SECTIONS:
        raise _bad_arg(
            f"只能修改 {', '.join(EDITABLE_SECTIONS)} 下的键：{key!r}",
            key=key,
            allowed=list(EDITABLE_SECTIONS),
        )
    current = ctx.library.config.model_dump()
    table: dict[str, Any] = current[section]
    if field not in table:
        raise _bad_arg(f"{section} 下没有这个键：{field!r}", key=key, known=sorted(table))
    old = table[field]
    # 字符串字段按原文取值；其他类型先当 JSON 解析（数字、布尔、列表），失败再交给 pydantic 报错
    parsed: Any = value
    if not isinstance(old, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = value
    table[field] = parsed
    try:
        new_cfg = LibraryConfig.model_validate(current)
    except ValidationError as e:
        raise PaperNestError(
            ErrorCode.CONFIG_INVALID,
            f"{key} 的值不合法：{value!r}",
            {
                "key": key,
                "errors": e.errors(include_url=False, include_input=False, include_context=False),
            },
        ) from e
    new_value = new_cfg.model_dump()[section][field]
    change = ConfigChange(
        key=key,
        old_value=old,
        new_value=new_value,
        changed=old != new_value,
        diff=_diff(render_config(ctx.library.config), render_config(new_cfg), "papernest.toml"),
    )
    return change, new_cfg


def plan_set_library_config(ctx: ServiceContext, key: str, value: str) -> ConfigChange:
    return _compute_config_change(ctx, key, value)[0]


def apply_set_library_config(ctx: ServiceContext, key: str, value: str) -> ConfigChange:
    with ctx.library.write_lock():
        change, new_cfg = _compute_config_change(ctx, key, value)
        if change.changed:
            ctx.library.config = new_cfg
            ctx.library.save_config()
    return change.model_copy(update={"applied": True})


# ---- 纯文本文件：profile.md 与词表 ----


class TextFile(BaseModel):
    name: str
    path: str
    exists: bool
    text: str


class TextChange(BaseModel):
    name: str
    path: str
    changed: bool
    diff: str
    applied: bool = False


def _plan_text(name: str, path: Path, new_text: str) -> TextChange:
    old = _read_text(path)
    new = _lf(new_text)
    return TextChange(name=name, path=str(path), changed=old != new, diff=_diff(old, new, name))


def _apply_text(ctx: ServiceContext, change: TextChange, new_text: str) -> TextChange:
    if change.changed:
        ctx.library.atomic_write(Path(change.path), _lf(new_text))
    return change.model_copy(update={"applied": True})


def _profile_path(ctx: ServiceContext) -> Path:
    return ctx.library.root / "profile.md"


def show_profile(ctx: ServiceContext) -> TextFile:
    p = _profile_path(ctx)
    return TextFile(name="profile.md", path=str(p), exists=p.is_file(), text=_read_text(p))


def plan_set_profile(ctx: ServiceContext, text: str) -> TextChange:
    return _plan_text("profile.md", _profile_path(ctx), text)


def apply_set_profile(ctx: ServiceContext, text: str) -> TextChange:
    with ctx.library.write_lock():
        return _apply_text(ctx, plan_set_profile(ctx, text), text)


def _vocab_name(name: str) -> str:
    base = name[: -len(".yaml")] if name.endswith(".yaml") else name
    if base not in VOCAB_FILES and base != DISCOVERY_NAME:
        raise _bad_arg(
            f"没有这个词表：{name!r}",
            name=name,
            allowed=[f"{n}.yaml" for n in (*VOCAB_FILES, DISCOVERY_NAME)],
        )
    return base


def _vocab_path(ctx: ServiceContext, base: str) -> Path:
    return ctx.library.root / "vocab" / f"{base}.yaml"


def show_vocab(ctx: ServiceContext, name: str) -> TextFile:
    base = _vocab_name(name)
    p = _vocab_path(ctx, base)
    text = _read_text(p)
    if base == DISCOVERY_NAME and not p.is_file():
        text = "fields: []\n"
    return TextFile(name=f"{base}.yaml", path=str(p), exists=p.is_file(), text=text)


def _validate_vocab(ctx: ServiceContext, base: str, text: str) -> None:
    """把候选内容连同另外两个现有词表放进临时目录，用 Vocab.load 走一遍现有校验。"""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        details: dict[str, Any] = {"name": base}
        mark = getattr(e, "problem_mark", None)
        if mark is not None:
            details["line"] = mark.line + 1  # 从 1 起，供前端定位
        raise PaperNestError(
            ErrorCode.CONFIG_INVALID, f"{base}.yaml 不是合法的 YAML：{e}", details
        ) from e
    if base == DISCOVERY_NAME:
        parse_discovery(data, f"{base}.yaml")
        return
    if data is not None:
        if not isinstance(data, dict):
            raise PaperNestError(
                ErrorCode.CONFIG_INVALID, f"{base}.yaml 顶层应为映射", {"name": base}
            )
        unknown = sorted(set(data) - VOCAB_FILES[base])
        if unknown:
            # 键名写错时 Vocab 会当作空表静默加载，这里先拦住
            raise PaperNestError(
                ErrorCode.CONFIG_INVALID,
                f"{base}.yaml 含未知的顶层键：{', '.join(map(str, unknown))}",
                {"name": base, "unknown": [str(k) for k in unknown]},
            )
    with tempfile.TemporaryDirectory(prefix="papernest-vocab-") as tmp:
        d = Path(tmp)
        for other in VOCAB_FILES:
            src = _vocab_path(ctx, other)
            if src.is_file():
                (d / f"{other}.yaml").write_bytes(src.read_bytes())
        (d / f"{base}.yaml").write_text(text, encoding="utf-8", newline="\n")
        Vocab.load(d)


def plan_set_vocab(ctx: ServiceContext, name: str, yaml_text: str) -> TextChange:
    base = _vocab_name(name)
    text = _lf(yaml_text)
    _validate_vocab(ctx, base, text)
    return _plan_text(f"{base}.yaml", _vocab_path(ctx, base), text)


def apply_set_vocab(ctx: ServiceContext, name: str, yaml_text: str) -> TextChange:
    """写词表；内容哈希变化后，下次 Index.sync 会据 vocab_hash 重解析全部笔记。"""
    with ctx.library.write_lock():
        change = plan_set_vocab(ctx, name, yaml_text)
        result = _apply_text(ctx, change, yaml_text)
        if change.changed:
            ctx.vocab = Vocab.load(ctx.library.root / "vocab")
        return result


# ---- 用量 ----


def usage_summary(ctx: ServiceContext, since: datetime | None = None) -> list[UsageSummaryRow]:
    return ctx.state.usage_summary(since)
