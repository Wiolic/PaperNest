"""单篇编辑：打星、改标签、研究笔记（10c 规格第 2.1 节）。

研究笔记是笔记正文里标题固定的用户小节（DATA_MODEL 3.1），本模块是唯一写它的服务。
修改库的操作成对提供 `plan_*`（预览，不写盘）与 `apply_*`（执行）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import (
    dump_note,
    read_note,
    research_note_text,
    with_research_note,
)
from papernest.services.context import ServiceContext


class Unset:
    """ "没有给这个字段"的哨兵，与 None（清空）区分。"""

    _instance: Unset | None = None

    def __new__(cls) -> Unset:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET = Unset()


@dataclass(frozen=True)
class PaperEdit:
    rating: int | None | Unset = UNSET  # 0 或 None 表示清空
    tags: list[str] | Unset = UNSET  # 整体替换，保序去重
    research_note: str | Unset = UNSET  # 整节替换；空串删除该节


class PaperEditPlan(BaseModel):
    citekey: str
    changed: list[str] = Field(default_factory=list)  # rating / tags / research_note
    rating_before: int | None = None
    rating_after: int | None = None
    tags_before: list[str] = Field(default_factory=list)
    tags_after: list[str] = Field(default_factory=list)
    new_tags: list[str] = Field(default_factory=list)  # 词表里没有、将以 unreviewed 新建
    research_note_before: str = ""
    research_note_after: str = ""
    warnings: list[str] = Field(default_factory=list)


class PaperEditResult(BaseModel):
    citekey: str
    changed: list[str]
    new_tags: list[str]
    warnings: list[str] = Field(default_factory=list)


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_H2_RE = re.compile(r"^## (?=\S)")


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _clean_note_text(text: str) -> tuple[str, list[str]]:
    """统一换行；围栏外的 `## ` 行降为 `### `（否则重读时会被当成新小节，笔记往返不一致）。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    fence: tuple[str, int] | None = None
    demoted = 0
    for line in lines:
        m = _FENCE_RE.match(line)
        if fence is None:
            if m:
                fence = (m.group(1)[0], len(m.group(1)))
            elif _H2_RE.match(line):
                line = "#" + line
                demoted += 1
        elif m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
            fence = None
        out.append(line)
    warnings = (
        [f"研究笔记里有 {demoted} 行二级标题（##），已降为三级标题（###）。"] if demoted else []
    )
    return "\n".join(out).strip("\n"), warnings


def _clean_tags(ctx: ServiceContext, raw: list[str]) -> tuple[list[str], list[str]]:
    """归一到词表里的规范名，保序去重；返回（标签, 词表里没有的新标签）。"""
    tags: list[str] = []
    new: list[str] = []
    seen: set[str] = set()
    for r in raw:
        name, known = ctx.vocab.normalize_tag(str(r))
        if not name or "\n" in name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        tags.append(name)
        if not known:
            new.append(name)
    return tags, new


def _clean_rating(value: int | None) -> int | None:
    if value is None or value == 0:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
        raise _bad(f"星级应为 0–5 的整数：{value!r}")
    return value


def _build(ctx: ServiceContext, citekey: str, edit: PaperEdit) -> PaperEditPlan:
    path = ctx.library.note_path(citekey)
    if not path.is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    note = read_note(path, ctx.library.config.note.sections)
    p = note.paper
    plan = PaperEditPlan(
        citekey=citekey,
        rating_before=p.rating,
        rating_after=p.rating,
        tags_before=list(p.tags),
        tags_after=list(p.tags),
        research_note_before=research_note_text(note),
    )
    plan.research_note_after = plan.research_note_before
    if not isinstance(edit.rating, Unset):
        plan.rating_after = _clean_rating(edit.rating)
        if plan.rating_after != p.rating:
            plan.changed.append("rating")
    if not isinstance(edit.tags, Unset):
        plan.tags_after, plan.new_tags = _clean_tags(ctx, edit.tags)
        if plan.tags_after != list(p.tags):
            plan.changed.append("tags")
        else:
            plan.new_tags = []
    if not isinstance(edit.research_note, Unset):
        text, plan.warnings = _clean_note_text(edit.research_note)
        plan.research_note_after = text if text.strip() else ""
        if plan.research_note_after != plan.research_note_before:
            plan.changed.append("research_note")
    return plan


def plan_edit_paper(ctx: ServiceContext, citekey: str, edit: PaperEdit) -> PaperEditPlan:
    return _build(ctx, citekey, edit)


def apply_edit_paper(ctx: ServiceContext, citekey: str, edit: PaperEdit) -> PaperEditResult:
    lib = ctx.library
    with lib.write_lock():
        plan = _build(ctx, citekey, edit)
        if not plan.changed:
            return PaperEditResult(citekey=citekey, changed=[], new_tags=[], warnings=plan.warnings)
        path = lib.note_path(citekey)
        note = read_note(path, lib.config.note.sections)
        updates: dict[str, Any] = {}
        if "rating" in plan.changed:
            updates["rating"] = plan.rating_after
        if "tags" in plan.changed:
            updates["tags"] = plan.tags_after
        if updates:
            note = note.model_copy(update={"paper": note.paper.model_copy(update=updates)})
        if "research_note" in plan.changed:
            note = with_research_note(note, plan.research_note_after)
        if plan.new_tags:  # 先写词表再写笔记：笔记里的标签永远在词表里
            for t in plan.new_tags:
                ctx.vocab.add_tag(t, unreviewed=True)
            ctx.vocab.save()
            ctx._vocab_sig = ctx._vocab_signature()
        lib.atomic_write(path, dump_note(note))
        if "research_note" in plan.changed:
            if plan.research_note_after:
                ctx.state.research_meta_touch(citekey)
            else:
                ctx.state.research_meta_delete([citekey])
    ctx.index.sync()
    return PaperEditResult(
        citekey=citekey,
        changed=plan.changed,
        new_tags=plan.new_tags,
        warnings=plan.warnings,
    )


# ---- 去掉"仅据摘要"标记（10e 第 7.3 节） ----


class ClearBasisPlan(BaseModel):
    citekey: str
    note_basis_before: str | None = None  # None：本来就是全文笔记，没有标记可去
    changed: bool = False


class ClearBasisResult(BaseModel):
    citekey: str
    changed: bool


def plan_clear_note_basis(ctx: ServiceContext, citekey: str) -> ClearBasisPlan:
    """用户自己读完全文、手改过笔记时，去掉 frontmatter 的 `note_basis`。只预览，不写盘。"""
    path = ctx.library.note_path(citekey)
    if not path.is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    basis = read_note(path, ctx.library.config.note.sections).paper.note_basis
    return ClearBasisPlan(citekey=citekey, note_basis_before=basis, changed=basis is not None)


def apply_clear_note_basis(ctx: ServiceContext, citekey: str) -> ClearBasisResult:
    lib = ctx.library
    with lib.write_lock():
        plan = plan_clear_note_basis(ctx, citekey)
        if not plan.changed:
            return ClearBasisResult(citekey=citekey, changed=False)
        path = lib.note_path(citekey)
        note = read_note(path, lib.config.note.sections)
        cleared = note.model_copy(
            update={"paper": note.paper.model_copy(update={"note_basis": None})}
        )
        lib.atomic_write(path, dump_note(cleared))
    ctx.index.sync()
    return ClearBasisResult(citekey=citekey, changed=True)


clear_note_basis = apply_clear_note_basis
