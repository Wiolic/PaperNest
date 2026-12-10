"""标签管理：改名、合并、删除、换色（10c 规格第 2.2 节）。

改名/合并/删除成对提供 `plan_*`/`apply_*`；换色是即时操作。逐篇原子写笔记，
中途失败的已写文件保持一致，未完成的列在结果的 `failed` 里，重跑同一操作即可补完。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import dump_note, read_note
from papernest.services.context import ServiceContext
from papernest.services.maintenance import load_notes

PREVIEW_LIMIT = 20
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

TagOp = Literal["rename", "merge", "delete"]


class TagPlan(BaseModel):
    op: TagOp
    old: str
    new: str | None = None  # rename 的新名 / merge 的目标
    affected: int  # 受影响的笔记篇数
    citekeys: list[str]  # 前 20 个
    in_vocab: bool  # 词表里是否有这个标签
    color_moves: bool = False  # 颜色记录是否会跟着改键


class TagResult(BaseModel):
    op: TagOp
    old: str
    new: str | None = None
    written: list[str] = Field(default_factory=list)
    failed: list[dict[str, str]] = Field(default_factory=list)  # {citekey, reason}
    vocab_changed: bool = False
    # 有失败时怎样补完（给 CLI 与界面原样显示）；全部成功时为空
    retry_hint: str = ""


def _bad(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.INVALID_ARGUMENT, message, details)


def _clean_name(name: str, what: str) -> str:
    name = (name or "").strip()
    if not name or "\n" in name:
        raise _bad(f"{what}不能为空，也不能含换行")
    return name


def _build(ctx: ServiceContext, op: TagOp, old: str, new: str | None) -> TagPlan:
    old = _clean_name(old, "标签名")
    notes, _ = load_notes(ctx)
    users = sorted(ck for ck, n in notes.items() if old in n.paper.tags)
    entry = ctx.vocab.tag_entry(old)
    if not users and entry is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, f"找不到标签：{old}", {"tag": old})
    if op in ("rename", "merge"):
        new = _clean_name(new or "", "新标签名" if op == "rename" else "合并目标")
        if new == old:
            raise _bad("新旧名字相同", tag=old)
    else:
        new = None
    if op == "rename":
        assert new is not None
        hit = ctx.vocab.tag_entry(new)
        # 只有大小写不同的改名允许（撞上的就是它自己）；撞上别的条目要走合并
        if hit is not None and hit is not entry:
            raise _bad(f"标签「{new}」已存在，请改用合并", tag=new)
        if any(new in n.paper.tags for n in notes.values()):
            raise _bad(f"标签「{new}」已有文献在用，请改用合并", tag=new)
    colors = ctx.state.tag_colors()
    return TagPlan(
        op=op,
        old=old,
        new=new,
        affected=len(users),
        citekeys=users[:PREVIEW_LIMIT],
        in_vocab=entry is not None,
        color_moves=old in colors,
    )


def plan_rename_tag(ctx: ServiceContext, old: str, new: str) -> TagPlan:
    return _build(ctx, "rename", old, new)


def plan_merge_tags(ctx: ServiceContext, src: str, dst: str) -> TagPlan:
    return _build(ctx, "merge", src, dst)


def plan_delete_tag(ctx: ServiceContext, name: str) -> TagPlan:
    return _build(ctx, "delete", name, None)


def _new_tags(tags: list[str], op: TagOp, old: str, new: str | None) -> list[str]:
    if op == "delete":
        return [t for t in tags if t != old]
    assert new is not None
    return list(dict.fromkeys(new if t == old else t for t in tags))


def _apply(ctx: ServiceContext, op: TagOp, old: str, new: str | None) -> TagResult:
    lib = ctx.library
    res = TagResult(op=op, old=old.strip(), new=new.strip() if new else None)
    with lib.write_lock():
        plan = _build(ctx, op, old, new)
        old, new = plan.old, plan.new
        notes, _ = load_notes(ctx)
        for ck in sorted(ck for ck, n in notes.items() if old in n.paper.tags):
            try:
                note = read_note(lib.note_path(ck), lib.config.note.sections)
                tags = _new_tags(list(note.paper.tags), op, old, new)
                paper = note.paper.model_copy(update={"tags": tags})
                lib.atomic_write(
                    lib.note_path(ck), dump_note(note.model_copy(update={"paper": paper}))
                )
                res.written.append(ck)
            except Exception as e:  # noqa: BLE001 - 一篇失败不拦其他篇，列出来供重跑
                res.failed.append({"citekey": ck, "reason": str(e)})

        # 词表与颜色：全部成功才收尾；有失败时只保证已写笔记里的新名在词表里
        if not res.failed:
            _finish_vocab(ctx, op, old, new)
            res.vocab_changed = True
        else:
            res.retry_hint = _retry_hint(op, old, new)
            if op != "delete" and new is not None and ctx.vocab.tag_entry(new) is None:
                # 改名半途失败：新名沿用旧条目的"待确认"状态，之后用合并补完时不降级
                src = ctx.vocab.tag_entry(old) if op == "rename" else None
                ctx.vocab.add_tag(new, unreviewed=src.unreviewed if src is not None else True)
                ctx.vocab.save()
                ctx._vocab_sig = ctx._vocab_signature()
                res.vocab_changed = True
    ctx.index.sync()
    return res


def _retry_hint(op: TagOp, old: str, new: str | None) -> str:
    # 改名半途失败后新名已在词表，再改名会被判撞名；剩下的工作恰好就是"合并"
    if op == "rename":
        return f"修复原因后，把「{old}」合并到「{new}」即可补完（tag merge）。"
    return "修复原因后重跑同一操作即可补完。"


def _finish_vocab(ctx: ServiceContext, op: TagOp, old: str, new: str | None) -> None:
    vocab = ctx.vocab
    colors = ctx.state.tag_colors()
    if op == "rename":
        assert new is not None
        vocab.rename_tag(old, new)
        if old in colors:
            ctx.state.tag_color_set(new, colors[old])
            ctx.state.tag_color_set(old, None)
    elif op == "merge":
        assert new is not None
        vocab.merge_tag(old, new)
        if old in colors:
            if new not in colors:
                ctx.state.tag_color_set(new, colors[old])
            ctx.state.tag_color_set(old, None)
    else:
        vocab.remove_tag(old)
        ctx.state.tag_color_set(old, None)
    vocab.save()
    ctx._vocab_sig = ctx._vocab_signature()


def apply_rename_tag(ctx: ServiceContext, old: str, new: str) -> TagResult:
    return _apply(ctx, "rename", old, new)


def apply_merge_tags(ctx: ServiceContext, src: str, dst: str) -> TagResult:
    return _apply(ctx, "merge", src, dst)


def apply_delete_tag(ctx: ServiceContext, name: str) -> TagResult:
    return _apply(ctx, "delete", name, None)


# ---- 颜色 ----


def set_tag_color(ctx: ServiceContext, name: str, color: str | None) -> None:
    """即时换色；color 为 None 恢复默认。颜色写 `#RRGGBB`。"""
    name = _clean_name(name, "标签名")
    if color is not None:
        if not _COLOR_RE.match(color):
            raise _bad(f"颜色应为 #RRGGBB：{color}", color=color)
        color = color.upper()
    ctx.state.tag_color_set(name, color)


def list_tag_colors(ctx: ServiceContext) -> dict[str, str]:
    return ctx.state.tag_colors()


def default_color_index(name: str, palette_size: int) -> int:
    """没设颜色的标签按名字哈希落到调色板的第几格；同名永远同一格（界面传入调色板大小）。"""
    if palette_size <= 0:
        raise _bad("调色板大小应为正数")
    digest = hashlib.sha1(name.strip().casefold().encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % palette_size
