"""维护操作（规格 07 第 7 节，无 LLM，全部 plan/apply）。

本模块 A 段：删除（7.1）、清理 inbox（7.6）、回收区（7.7）。
B 段（改名 7.2、换期刊缩写 7.3、合并 7.4、表征方法归一 7.5）在文件末尾的标记处追加，
共用下面"共用积木"里的函数：全库笔记读取、`[[ck]]` 引用改写、性能 CSV 读写、台账钩子、
确认规则、事务收尾。

约定：apply 在写锁内先重新生成一次计划并与传入的计划比对，库变了就拒绝（不按过期预览动手）；
所有库内变更（文件、性能 CSV、台账）一次 `Library.commit_files` 事务完成或全部回滚。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from papernest.core import citekey as citekey_rules
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    CommitItem,
    HookItem,
    Library,
    MoveItem,
    TrashItem,
    TrashWriteItem,
    WriteItem,
)
from papernest.core.models import Note, is_valid_doi
from papernest.core.note_io import dump_note, read_note
from papernest.core.state import LedgerEntry
from papernest.core.vocab import Vocab
from papernest.core.wikilinks import finditer_outside_code
from papernest.services import doctor, si_pairing
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection, select_papers
from papernest.services.performance import parse_perf_csv, read_perf_table, render_perf_csv

_log = logging.getLogger(__name__)

CONFIRM_THRESHOLD = 5  # 一次超过这个数量需要确认（R17）
EXCLUDED_DETAIL = "excluded_by_user"
PERF_REMOVED_REL = "data/performance_removed.csv"

# [[citekey]]、[[citekey|别名]]、[[citekey#小节]]；与 doctor 的 _TOPIC_REF_RE 同口径
_WIKILINK_RE = re.compile(r"\[\[([^\[\]|#]+?)(\s*(?:[|#][^\[\]]*)?)\]\]")
_TRASH_STAMP_RE = re.compile(r"^(\d{8}-\d{6})-(.+?)(?:-(\d+))?$")


# ==== 共用积木（A、B 段共用） ====


def need_confirmation(count: int) -> bool:
    return count > CONFIRM_THRESHOLD


def require_confirm(plan_needs: bool, confirm: bool, what: str) -> None:
    if plan_needs and not confirm:
        raise PaperNestError(
            ErrorCode.CONFIRMATION_REQUIRED,
            f"{what}超过 {CONFIRM_THRESHOLD} 项，需要明确确认（confirm=true / --yes）。",
            {"threshold": CONFIRM_THRESHOLD},
        )


def rewrite_wikilinks(text: str, mapping: Mapping[str, str]) -> str:
    """把 `[[old]]`、`[[old|别名]]`、`[[old#小节]]` 的目标按 mapping 改成新 citekey。

    目标必须整体等于 mapping 的键才改，所以 `[[X-2]]` 不会被 `X` 的改名波及。
    """

    def sub(m: re.Match[str]) -> str:
        target = m.group(1)
        new = mapping.get(target.strip())
        if new is None:
            return m.group(0)
        lead = target[: len(target) - len(target.lstrip())]
        return f"[[{lead}{new}{m.group(2)}]]"

    return _WIKILINK_RE.sub(sub, text)


def wikilink_targets(text: str) -> set[str]:
    return {m.group(1).strip() for m in finditer_outside_code(_WIKILINK_RE, text)}


def load_notes(ctx: ServiceContext) -> tuple[dict[str, Note], list[str]]:
    """读全库笔记；读不进来的跳过并给出警告（交给 doctor 修，维护操作不碰它们）。"""
    lib = ctx.library
    notes: dict[str, Note] = {}
    warnings: list[str] = []
    for ck in lib.list_citekeys():
        try:
            notes[ck] = read_note(lib.note_path(ck), lib.config.note.sections)
        except PaperNestError as e:
            warnings.append(f"笔记无法解析，已跳过：{ck}（{e.message}）")
    return notes, warnings


def topic_files(lib: Library) -> list[Path]:
    topics = lib.root / "topics"
    return sorted(topics.rglob("*.md")) if topics.is_dir() else []


def rel_posix(lib: Library, path: Path) -> str:
    return path.resolve().relative_to(lib.root.resolve()).as_posix()


def note_bytes_with(note: Note, **paper_updates: object) -> bytes:
    updated = note.model_copy(update={"paper": note.paper.model_copy(update=paper_updates)})
    return dump_note(updated).encode("utf-8")


def ledger_hook(
    ctx: ServiceContext,
    rows: list[LedgerEntry],
    change: Callable[[LedgerEntry], tuple[str, str | None, str | None]],
    label: str,
) -> HookItem:
    """台账改写步骤：change(旧行) → (outcome, citekey, detail)；回滚时按原样写回旧行。"""
    before = [r.model_copy() for r in rows]

    def do() -> None:
        for r in before:
            outcome, citekey, detail = change(r)
            ctx.state.ledger_put(
                r.sha256,
                r.original_name,
                outcome,  # type: ignore[arg-type]
                citekey=citekey,
                detail=detail,
            )

    def undo() -> None:
        for r in before:
            ctx.state.ledger_restore(r)

    return HookItem(label, do, undo)


def word_cites_hook(ctx: ServiceContext, mapping: Mapping[str, str]) -> HookItem:
    """同步改写 state.word_cites 里的 citekey；回滚时按快照写回。"""
    before = ctx.state.word_cites_touching(mapping)

    def do() -> None:
        ctx.state.replace_citekey_in_word_cites(dict(mapping))

    def undo() -> None:
        ctx.state.restore_word_cites(before)

    return HookItem("Word 引用登记 citekey 改名", do, undo)


def run_txn(ctx: ServiceContext, steps: list[CommitItem], operation: str) -> Path | None:
    """调用方已持有写锁；提交事务并同步索引。返回回收目录。"""
    trash_dir = ctx.library.commit_files(steps, operation)
    ctx.index.sync()
    return trash_dir


def trash_id_of(lib: Library, trash_dir: Path | None) -> str | None:
    return trash_dir.name if trash_dir is not None else None


# ==== 7.1 删除 ====


class DeleteItem(BaseModel):
    citekey: str
    files: list[str]  # 相对库根，正斜杠
    ledger_sha256: list[str] = Field(default_factory=list)
    performance_row_ids: list[str] = Field(default_factory=list)


class RelatedEdit(BaseModel):
    citekey: str  # 被改 related 的笔记
    removed: list[str]


class DeletePlan(BaseModel):
    citekeys: list[str]
    items: list[DeleteItem]
    related_edits: list[RelatedEdit]
    topic_refs: dict[str, list[str]]  # 被删 citekey → 仍引用它的 topics 文件（不改，只列出）
    needs_confirmation: bool
    warnings: list[str] = Field(default_factory=list)


class DeleteResult(BaseModel):
    deleted: list[str]
    trash_id: str
    topic_refs: dict[str, list[str]]
    related_edited: list[str]
    performance_rows_moved: int


def _clean_citekeys(citekeys: list[str]) -> list[str]:
    out = list(dict.fromkeys(citekeys))
    if not out:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "没有指定要删除的文献")
    return out


def _build_delete(ctx: ServiceContext, citekeys: list[str]) -> DeletePlan:
    lib = ctx.library
    cks = _clean_citekeys(citekeys)
    gone = set(cks)
    ledger = ctx.state.ledger_list()
    _, perf_rows = read_perf_table(lib)
    items: list[DeleteItem] = []
    for ck in cks:
        files = lib.files_of(ck)  # 精确匹配，X 不会连带 X-2
        if not files:
            raise PaperNestError(ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{ck}", {"citekey": ck})
        items.append(
            DeleteItem(
                citekey=ck,
                files=[rel_posix(lib, f) for f in files],
                ledger_sha256=[r.sha256 for r in ledger if r.citekey == ck],
                performance_row_ids=[r["row_id"] for r in perf_rows if r.get("citekey") == ck],
            )
        )

    notes, warnings = load_notes(ctx)
    edits = [
        RelatedEdit(citekey=ck, removed=[r for r in n.paper.related if r in gone])
        for ck, n in notes.items()
        if ck not in gone and any(r in gone for r in n.paper.related)
    ]
    topic_refs: dict[str, list[str]] = {}
    for tp in topic_files(lib):
        targets = wikilink_targets(tp.read_text(encoding="utf-8", errors="replace"))
        for ck in cks:
            if ck in targets:
                topic_refs.setdefault(ck, []).append(rel_posix(lib, tp))
    return DeletePlan(
        citekeys=cks,
        items=items,
        related_edits=edits,
        topic_refs=topic_refs,
        needs_confirmation=need_confirmation(len(cks)),
        warnings=warnings,
    )


def plan_delete(ctx: ServiceContext, citekeys: list[str]) -> DeletePlan:
    return _build_delete(ctx, citekeys)


def apply_delete(ctx: ServiceContext, plan: DeletePlan, confirm: bool = False) -> DeleteResult:
    require_confirm(plan.needs_confirmation, confirm, "一次删除的文献")
    lib = ctx.library
    with lib.write_lock():
        fresh = _build_delete(ctx, plan.citekeys)
        if fresh != plan:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "库在预览之后发生了变化，请重新预览后再执行。"
            )
        gone = set(plan.citekeys)
        steps: list[CommitItem] = []

        fields, perf_rows = read_perf_table(lib)
        removed = [r for r in perf_rows if r.get("citekey") in gone]
        if removed:
            steps.append(TrashWriteItem(PERF_REMOVED_REL, render_perf_csv(fields, removed)))
            kept = [r for r in perf_rows if r.get("citekey") not in gone]
            steps.append(
                WriteItem(
                    lib.root / "data" / "performance.csv", render_perf_csv(fields, kept), True
                )
            )

        notes, _ = load_notes(ctx)
        for edit in plan.related_edits:
            n = notes[edit.citekey]
            related = [r for r in n.paper.related if r not in gone]
            steps.append(
                WriteItem(lib.note_path(edit.citekey), note_bytes_with(n, related=related), True)
            )

        for item in plan.items:  # 笔记在每篇的 files 里排最前，整体顺序不影响回滚
            for rel in item.files:
                steps.append(TrashItem(lib.root / rel))

        rows = [r for r in ctx.state.ledger_list() if r.citekey in gone]
        if rows:
            steps.append(
                ledger_hook(
                    ctx,
                    rows,
                    lambda r: ("excluded", r.citekey, EXCLUDED_DETAIL),
                    "台账改为 excluded",
                )
            )
        trash_dir = run_txn(ctx, steps, "delete")
        ctx.state.triage_delete(gone)  # 收件待过目与研究笔记时间戳随文献一起走
        ctx.state.research_meta_delete(gone)
    assert trash_dir is not None
    return DeleteResult(
        deleted=plan.citekeys,
        trash_id=trash_dir.name,
        topic_refs=plan.topic_refs,
        related_edited=[e.citekey for e in plan.related_edits],
        performance_rows_moved=len(removed),
    )


# ==== 7.6 清理 inbox ====


class ClearInboxPlan(BaseModel):
    entries: list[str]  # inbox 下的顶层文件与子目录（相对库根）
    files: list[str]  # 其中全部文件（含子目录内的）
    needs_confirmation: bool


class ClearInboxResult(BaseModel):
    trash_id: str | None
    moved: list[str]


def _build_clear_inbox(ctx: ServiceContext) -> ClearInboxPlan:
    lib = ctx.library
    inbox = lib.root / "inbox"
    if not inbox.is_dir():
        return ClearInboxPlan(entries=[], files=[], needs_confirmation=False)
    entries = sorted(inbox.iterdir(), key=lambda p: p.name)
    files = [
        f for e in entries for f in ([e] if e.is_file() else sorted(e.rglob("*"))) if f.is_file()
    ]
    return ClearInboxPlan(
        entries=[rel_posix(lib, e) for e in entries],
        files=[rel_posix(lib, f) for f in files],
        needs_confirmation=need_confirmation(len(files)),  # 按文件数计，与 7.1 同一阈值
    )


def plan_clear_inbox(ctx: ServiceContext) -> ClearInboxPlan:
    return _build_clear_inbox(ctx)


def apply_clear_inbox(
    ctx: ServiceContext, plan: ClearInboxPlan, confirm: bool = False
) -> ClearInboxResult:
    require_confirm(plan.needs_confirmation, confirm, "一次清理的 inbox 文件")
    lib = ctx.library
    with lib.write_lock():
        fresh = _build_clear_inbox(ctx)
        if fresh != plan:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "inbox 在预览之后发生了变化，请重新预览后再执行。"
            )
        if not plan.entries:
            return ClearInboxResult(trash_id=None, moved=[])
        steps: list[CommitItem] = [TrashItem(lib.root / e) for e in plan.entries]
        trash_dir = lib.commit_files(steps, "inbox-clear")
    return ClearInboxResult(trash_id=trash_id_of(lib, trash_dir), moved=plan.entries)


# ==== 7.7 回收区 ====


class TrashEntry(BaseModel):
    trash_id: str
    operation: str
    created: str | None  # ISO 时间，来自目录名里的时间戳
    files: list[str]  # 还原后的相对路径


class RestorePlan(BaseModel):
    trash_id: str
    files: list[str]
    conflicts: list[str]  # 原位置已有同名文件；非空时 apply 报 file_exists
    performance_rows: int  # 将并回 performance.csv 的行数


class RestoreResult(BaseModel):
    trash_id: str
    restored: list[str]
    performance_rows_restored: int
    notes: list[str] = Field(default_factory=list)


def _trash_root(lib: Library) -> Path:
    return lib.state_dir / "trash"


def _entry_files(d: Path) -> list[Path]:
    return sorted(f for f in d.rglob("*") if f.is_file())


def list_trash(ctx: ServiceContext) -> list[TrashEntry]:
    lib = ctx.library
    root = _trash_root(lib)
    if not root.is_dir():
        return []
    out: list[TrashEntry] = []
    for d in root.iterdir():
        if not d.is_dir():
            continue
        m = _TRASH_STAMP_RE.match(d.name)
        created: str | None = None
        operation = d.name
        if m:
            operation = m.group(2)
            try:
                created = datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").isoformat()
            except ValueError:
                created = None
        out.append(
            TrashEntry(
                trash_id=d.name,
                operation=operation,
                created=created,
                files=[f.relative_to(d).as_posix() for f in _entry_files(d)],
            )
        )
    out.sort(key=lambda e: e.trash_id, reverse=True)
    return out


def _trash_dir(lib: Library, trash_id: str) -> Path:
    if not trash_id or trash_id in {".", ".."} or "/" in trash_id or "\\" in trash_id:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"回收项编号不合法：{trash_id!r}", {"trash_id": trash_id}
        )
    d = _trash_root(lib) / trash_id
    if not d.is_dir():
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"回收区里没有：{trash_id}", {"trash_id": trash_id}
        )
    return d


def _build_restore(ctx: ServiceContext, trash_id: str) -> tuple[RestorePlan, Path]:
    lib = ctx.library
    d = _trash_dir(lib, trash_id)
    files = [f.relative_to(d).as_posix() for f in _entry_files(d)]
    plain = [f for f in files if f != PERF_REMOVED_REL]
    conflicts = [f for f in plain if (lib.root / f).exists()]
    perf = 0
    side = d / PERF_REMOVED_REL
    if side.is_file():
        _, have = read_perf_table(lib)
        known = {r.get("row_id") for r in have}
        _, back = parse_perf_csv(side.read_bytes(), side)
        perf = sum(1 for r in back if r.get("row_id") not in known)
    return (
        RestorePlan(trash_id=trash_id, files=plain, conflicts=conflicts, performance_rows=perf),
        d,
    )


def plan_restore(ctx: ServiceContext, trash_id: str) -> RestorePlan:
    return _build_restore(ctx, trash_id)[0]


def apply_restore(ctx: ServiceContext, plan: RestorePlan) -> RestoreResult:
    """放回原相对路径；任何目标已存在即整体拒绝，绝不覆盖。

    删除时挪进回收区的性能行（`data/performance_removed.csv`）并回 performance.csv，
    该侧车文件本身不还原。入库台账里的 excluded 痕迹不改：
    文献回到库里后，同一来源本来也不该重新入库。
    """
    lib = ctx.library
    with lib.write_lock():
        fresh, d = _build_restore(ctx, plan.trash_id)
        if fresh.conflicts:
            raise PaperNestError(
                ErrorCode.FILE_EXISTS,
                "原位置已有同名文件，无法还原。",
                {"paths": fresh.conflicts},
            )
        side = d / PERF_REMOVED_REL
        side_bytes = side.read_bytes() if side.is_file() else None
        perf_path = lib.root / "data" / "performance.csv"
        perf_before = perf_path.read_bytes() if perf_path.is_file() else None
        merged = 0
        if side_bytes is not None:
            fields, have = read_perf_table(lib)
            _, back = parse_perf_csv(side_bytes, side)
            known = {r.get("row_id") for r in have}
            add = [r for r in back if r.get("row_id") not in known]
            merged = len(add)
            if add:
                lib.atomic_write(perf_path, render_perf_csv(fields, have + add))
            side.unlink()
        try:
            restored = lib.restore(d)
        except BaseException:
            # 还原失败：撤销性能行合并并把侧车文件放回回收区，保持"回收区里什么都没少"
            if side_bytes is not None:
                if perf_before is not None:
                    lib.atomic_write(perf_path, perf_before)
                lib.atomic_write(side, side_bytes)
            raise
        ctx.index.sync()
    return RestoreResult(
        trash_id=plan.trash_id,
        restored=[rel_posix(lib, p) for p in restored],
        performance_rows_restored=merged,
        notes=["入库台账中的 excluded 记录保持不变。"]
        if any(
            p.parts and p.parts[0] == "notes"
            for p in map(Path, [rel_posix(lib, r) for r in restored])
        )
        else [],
    )


# ==== B 段共用：引用改写 ====


class MoveRec(BaseModel):
    src: str  # 相对库根，正斜杠
    dest: str


class RenamePair(BaseModel):
    old: str
    new: str


class RenameItem(BaseModel):
    old: str
    new: str
    moves: list[MoveRec]  # 笔记、主文件、SI、全文缓存
    ledger_sha256: list[str] = Field(default_factory=list)
    performance_row_ids: list[str] = Field(default_factory=list)


class VocabChange(BaseModel):
    journal: str
    old_abbr: str
    new_abbr: str


def _dedup(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _swap_stem(rel: str, old: str, new: str) -> str:
    """`papers/<old>_SI2.pdf` → `papers/<new>_SI2.pdf`；文件名都以 citekey 起头。"""
    head, _, name = rel.rpartition("/")
    return (head + "/" if head else "") + new + name[len(old) :]


def _map_si_names(names: list[str], old: str, new: str) -> list[str]:
    return [new + n[len(old) :] if n.startswith(f"{old}_SI") else n for n in names]


def _topic_texts(lib: Library) -> dict[str, str]:
    return {
        rel_posix(lib, p): p.read_bytes().decode("utf-8", errors="replace")
        for p in topic_files(lib)
    }


def _revise_note(
    note: Note,
    mapping: Mapping[str, str],
    *,
    own: str | None = None,
    si_files: list[str] | None = None,
    **paper_updates: object,
) -> Note:
    """按 mapping 改 related 与正文 `[[ck]]`（整词匹配）；own 为本篇新 citekey，related 去掉它。"""
    related = _dedup([mapping.get(r, r) for r in note.paper.related])
    if own is not None:
        related = [r for r in related if r != own]
    updates: dict[str, object] = {"related": related, **paper_updates}
    if own is not None:
        updates["citekey"] = own
    if si_files is not None:
        updates["si_files"] = si_files
    sections = [
        sec.model_copy(update={"content": rewrite_wikilinks(sec.content, mapping)})
        for sec in note.sections
    ]
    return Note(paper=note.paper.model_copy(update=updates), sections=sections)


def _perf_rename(rows: list[dict[str, str]], mapping: Mapping[str, str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for r in rows:
        r = dict(r)
        ck = r.get("citekey", "")
        if ck in mapping:
            new = mapping[ck]
            r["citekey"] = new
            rid = r.get("row_id", "")
            if rid.startswith(f"{ck}#"):
                r["row_id"] = new + rid[len(ck) :]
        out.append(r)
    return out


def _need_note(ctx: ServiceContext, notes: dict[str, Note], ck: str) -> Note:
    lib = ctx.library
    if not lib.note_path(ck).is_file():
        raise PaperNestError(ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{ck}", {"citekey": ck})
    if ck not in notes:  # 笔记存在但读不进来：直接把原因抛出去，不对它动手
        read_note(lib.note_path(ck), lib.config.note.sections)
    return notes[ck]


def _stale() -> PaperNestError:
    return PaperNestError(
        ErrorCode.INVALID_ARGUMENT, "库在预览之后发生了变化，请重新预览后再执行。"
    )


# ==== 7.2 改名、7.3 换期刊缩写 ====


class RenamePlan(BaseModel):
    renames: list[RenameItem]
    note_edits: list[str]  # 内容要改（related / 正文引用）的其他笔记
    topic_edits: list[str]  # 正文里 [[old]] 要改的 topics 文件
    word_cites: int = 0  # state word_cites 里要改写的登记行数
    vocab: VocabChange | None = None
    warnings: list[str] = Field(default_factory=list)


class RenameResult(BaseModel):
    renamed: list[RenamePair]
    notes_edited: list[str]
    topics_edited: list[str]
    performance_rows: int
    ledger_rows: int
    vocab_changed: bool = False
    word_cites: int = 0


def _build_rename(
    ctx: ServiceContext, pairs: list[tuple[str, str]], vocab: VocabChange | None = None
) -> RenamePlan:
    lib = ctx.library
    mapping = dict(pairs)
    notes, warnings = load_notes(ctx)
    taken = {k.casefold() for k in lib.list_citekeys()}
    fresh_new: set[str] = set()
    _, perf_rows = read_perf_table(lib)
    ledger = ctx.state.ledger_list()
    items: list[RenameItem] = []
    for old, new in pairs:
        citekey_rules.validate(old)
        citekey_rules.validate(new)
        if old == new:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "新旧 citekey 相同", {"citekey": old})
        _need_note(ctx, notes, old)
        # 只改大小写（如 Ruo2 → RuO2）时，大小写不敏感的比较会撞上它自己，放行
        case_only = new.casefold() == old.casefold()
        if new.casefold() in fresh_new or (
            not case_only and (new.casefold() in taken or lib.files_of(new))
        ):
            raise PaperNestError(
                ErrorCode.CITEKEY_EXISTS, f"citekey 已存在（不区分大小写）：{new}", {"citekey": new}
            )
        fresh_new.add(new.casefold())
        items.append(
            RenameItem(
                old=old,
                new=new,
                moves=[
                    MoveRec(src=rel_posix(lib, f), dest=_swap_stem(rel_posix(lib, f), old, new))
                    for f in lib.files_of(old)
                ],
                ledger_sha256=[r.sha256 for r in ledger if r.citekey == old],
                performance_row_ids=[r["row_id"] for r in perf_rows if r.get("citekey") == old],
            )
        )
    note_edits = [
        ck for ck, n in notes.items() if ck not in mapping and _revise_note(n, mapping) != n
    ]
    topic_edits = [
        rel for rel, text in _topic_texts(lib).items() if rewrite_wikilinks(text, mapping) != text
    ]
    return RenamePlan(
        renames=items,
        note_edits=note_edits,
        topic_edits=topic_edits,
        word_cites=len(ctx.state.word_cites_touching(mapping)),
        vocab=vocab,
        warnings=warnings,
    )


def _rename_steps(ctx: ServiceContext, plan: RenamePlan) -> list[CommitItem]:
    lib = ctx.library
    mapping = {i.old: i.new for i in plan.renames}
    steps: list[CommitItem] = []

    fields, perf_rows = read_perf_table(lib)
    renamed_rows = _perf_rename(perf_rows, mapping)
    if renamed_rows != perf_rows:
        steps.append(
            WriteItem(
                lib.root / "data" / "performance.csv", render_perf_csv(fields, renamed_rows), True
            )
        )
    for rel in plan.topic_edits:
        path = lib.root / rel
        text = path.read_bytes().decode("utf-8", errors="replace")
        steps.append(WriteItem(path, rewrite_wikilinks(text, mapping).encode("utf-8"), True))

    notes, _ = load_notes(ctx)
    for ck in plan.note_edits:
        steps.append(
            WriteItem(lib.note_path(ck), dump_note(_revise_note(notes[ck], mapping)).encode(), True)
        )
    for item in plan.renames:
        for mv in item.moves:  # 笔记排在每篇最前：先挪附件，笔记最后改写并改名
            if not mv.src.startswith("notes/"):
                steps.append(MoveItem(lib.root / mv.src, lib.root / mv.dest))
        note = notes[item.old]
        revised = _revise_note(
            note,
            mapping,
            own=item.new,
            si_files=_map_si_names(note.paper.si_files, item.old, item.new),
        )
        steps.append(WriteItem(lib.note_path(item.old), dump_note(revised).encode(), True))
        steps.append(MoveItem(lib.note_path(item.old), lib.note_path(item.new)))

    rows = [r for r in ctx.state.ledger_list() if r.citekey in mapping]
    if rows:
        steps.append(
            ledger_hook(
                ctx,
                rows,
                lambda r: (r.outcome, mapping.get(r.citekey or "", r.citekey), r.detail),
                "台账 citekey 改名",
            )
        )
    steps.append(word_cites_hook(ctx, mapping))  # 笔记与文件步骤之后
    if plan.vocab is not None:
        steps.extend(_vocab_steps(ctx, plan.vocab))
    return steps


def _vocab_steps(ctx: ServiceContext, change: VocabChange) -> list[CommitItem]:
    old_vocab = ctx.vocab
    new_vocab = old_vocab.clone()
    new_vocab.rename_journal_abbr(change.old_abbr, change.new_abbr)
    path = ctx.library.root / "vocab" / "journals.yaml"
    return [
        WriteItem(path, new_vocab.render_journals().encode("utf-8"), path.is_file()),
        vocab_memory_hook(ctx, old_vocab, new_vocab),
    ]


def vocab_memory_hook(ctx: ServiceContext, old: Vocab, new: Vocab) -> HookItem:
    def do() -> None:
        ctx.vocab = new

    def undo() -> None:
        ctx.vocab = old

    return HookItem("词表载入内存", do, undo)


def _rename_result(ctx: ServiceContext, plan: RenamePlan) -> RenameResult:
    return RenameResult(
        renamed=[RenamePair(old=i.old, new=i.new) for i in plan.renames],
        notes_edited=plan.note_edits,
        topics_edited=plan.topic_edits,
        word_cites=plan.word_cites,
        performance_rows=sum(len(i.performance_row_ids) for i in plan.renames),
        ledger_rows=sum(len(i.ledger_sha256) for i in plan.renames),
        vocab_changed=plan.vocab is not None,
    )


def plan_rename(ctx: ServiceContext, old: str, new: str) -> RenamePlan:
    return _build_rename(ctx, [(old, new)])


def apply_rename(ctx: ServiceContext, plan: RenamePlan) -> RenameResult:
    return _apply_rename_plan(
        ctx, plan, lambda: _build_rename(ctx, _pairs(plan), plan.vocab), "rename"
    )


def _pairs(plan: RenamePlan) -> list[tuple[str, str]]:
    return [(i.old, i.new) for i in plan.renames]


def _apply_rename_plan(
    ctx: ServiceContext, plan: RenamePlan, rebuild: Callable[[], RenamePlan], operation: str
) -> RenameResult:
    with ctx.library.write_lock():
        if rebuild() != plan:
            raise _stale()
        run_txn(ctx, _rename_steps(ctx, plan), operation)
        ctx.state.rename_citekeys_aux({i.old: i.new for i in plan.renames})
    return _rename_result(ctx, plan)


def _journal_papers(lib: Library, old_abbr: str) -> list[str]:
    rx = re.compile(rf"^(\d{{4}})-{re.escape(old_abbr)}-(.+)$")  # 只认第二段，不碰标题片段
    return [ck for ck in lib.list_citekeys() if rx.match(ck)]


def _build_rename_journal(ctx: ServiceContext, old_abbr: str, new_abbr: str) -> RenamePlan:
    old_abbr, new_abbr = old_abbr.strip(), new_abbr.strip()
    if old_abbr == new_abbr:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "新旧缩写相同", {"abbr": old_abbr})
    journal = ctx.vocab.clone().rename_journal_abbr(old_abbr, new_abbr)  # 在副本上校验
    pairs = [
        (ck, ck.replace(f"-{old_abbr}-", f"-{new_abbr}-", 1))
        for ck in _journal_papers(ctx.library, old_abbr)
    ]
    return _build_rename(
        ctx, pairs, VocabChange(journal=journal, old_abbr=old_abbr, new_abbr=new_abbr)
    )


def plan_rename_journal_abbr(ctx: ServiceContext, old_abbr: str, new_abbr: str) -> RenamePlan:
    return _build_rename_journal(ctx, old_abbr, new_abbr)


def apply_rename_journal_abbr(ctx: ServiceContext, plan: RenamePlan) -> RenameResult:
    if plan.vocab is None:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "这不是换期刊缩写的预览")
    v = plan.vocab
    return _apply_rename_plan(
        ctx, plan, lambda: _build_rename_journal(ctx, v.old_abbr, v.new_abbr), "rename-journal-abbr"
    )


# ==== 7.4 合并 ====

_VERIFY_CODES = frozenset({"si_mismatch", "dangling_related", "dangling_topic_ref"})
_SI_NAME_RE = re.compile(r"^(?P<ck>.+)_SI(?P<n>\d*)\.[A-Za-z0-9]+$")


class MergePlan(BaseModel):
    winner: str
    loser: str
    doi_from_loser: str | None = None
    keywords_from_loser: list[str] | None = None
    si_moves: list[MoveRec]  # loser 的 SI → winner 的下一个 SI 名
    si_files_after: list[str]  # 合并后 winner 的 si_files
    trash_files: list[str]  # loser 其余文件，进回收区
    note_edits: list[str]
    topic_edits: list[str]
    ledger_sha256: list[str] = Field(default_factory=list)
    word_cites: int = 0  # state word_cites 里要改写的登记行数
    performance_row_map: dict[str, str] = Field(default_factory=dict)  # 旧 row_id → 新 row_id
    warnings: list[str] = Field(default_factory=list)


class MergeResult(BaseModel):
    winner: str
    loser: str
    trash_id: str
    si_files: list[str]
    doi_taken: bool
    keywords_taken: bool
    notes_edited: list[str]
    topics_edited: list[str]
    word_cites: int = 0


def _row_seq(row_id: str, ck: str) -> int:
    head, _, tail = row_id.rpartition("#")
    return int(tail) if head == ck and tail.isdigit() else 0


def _build_merge(ctx: ServiceContext, winner: str, loser: str) -> MergePlan:
    lib = ctx.library
    citekey_rules.validate(winner)
    citekey_rules.validate(loser)
    if winner == loser:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "winner 与 loser 不能是同一篇")
    notes, warnings = load_notes(ctx)
    w = _need_note(ctx, notes, winner).paper
    l_ = _need_note(ctx, notes, loser).paper

    doi = l_.doi if (not is_valid_doi(w.doi) and is_valid_doi(l_.doi)) else None
    kws = list(l_.keywords) if (not w.keywords and l_.keywords) else None

    # loser 的 SI 以磁盘为准；笔记里列出但不存在的名字无从搬，丢弃并提醒
    loser_si = lib.si_files(loser)
    for name in l_.si_files:
        if name not in {p.name for p in loser_si}:
            warnings.append(f"{loser} 的 si_files 列出 {name}，但文件不存在，已忽略")
    seqs = [
        int(m.group("n") or 1)
        for n in [*(p.name for p in lib.si_files(winner)), *w.si_files]
        if (m := _SI_NAME_RE.match(n)) and m.group("ck") == winner
    ]
    nxt = max(seqs, default=0) + 1
    si_moves: list[MoveRec] = []
    new_names: list[str] = []
    for i, f in enumerate(loser_si):
        dest = si_pairing.si_name(winner, nxt + i, f.suffix)
        si_moves.append(MoveRec(src=rel_posix(lib, f), dest=f"papers/{dest}"))
        new_names.append(dest)
    moved_src = {m.src for m in si_moves}
    trash_files = [
        rel_posix(lib, f) for f in lib.files_of(loser) if rel_posix(lib, f) not in moved_src
    ]

    mapping = {loser: winner}
    note_edits = [
        ck for ck, n in notes.items() if ck not in (winner, loser) and _revise_note(n, mapping) != n
    ]
    topic_edits = [
        rel for rel, text in _topic_texts(lib).items() if rewrite_wikilinks(text, mapping) != text
    ]
    _, perf_rows = read_perf_table(lib)
    top = max(
        (_row_seq(r.get("row_id", ""), winner) for r in perf_rows if r.get("citekey") == winner),
        default=0,
    )
    perf_map: dict[str, str] = {}
    for r in perf_rows:
        if r.get("citekey") == loser:
            top += 1
            perf_map[r["row_id"]] = f"{winner}#{top}"
    return MergePlan(
        winner=winner,
        loser=loser,
        doi_from_loser=doi,
        keywords_from_loser=kws,
        si_moves=si_moves,
        si_files_after=_dedup([*w.si_files, *new_names]),
        trash_files=trash_files,
        note_edits=note_edits,
        topic_edits=topic_edits,
        ledger_sha256=[r.sha256 for r in ctx.state.ledger_list() if r.citekey == loser],
        word_cites=len(ctx.state.word_cites_touching([loser])),
        performance_row_map=perf_map,
        warnings=warnings,
    )


def plan_merge(ctx: ServiceContext, winner: str, loser: str) -> MergePlan:
    return _build_merge(ctx, winner, loser)


def _issue_keys(ctx: ServiceContext) -> set[tuple[str, tuple[str, ...], str]]:
    return {
        (i.code, tuple(i.citekeys), i.message)
        for i in doctor.check(ctx).issues
        if i.code in _VERIFY_CODES
    }


def _verify_hook(ctx: ServiceContext, baseline: set[tuple[str, tuple[str, ...], str]]) -> HookItem:
    """合并后的 SI 与引用检查：只看这次新冒出来的问题；有就抛错，让事务整体回滚。"""

    def do() -> None:
        fresh = sorted(_issue_keys(ctx) - baseline)
        if fresh:
            raise PaperNestError(
                ErrorCode.INTERNAL,
                "合并后检查发现新问题，已回滚：" + "；".join(m for _, _, m in fresh),
                {"issues": [{"code": c, "citekeys": list(k), "message": m} for c, k, m in fresh]},
            )

    return HookItem("合并后检查 SI 与引用", do, lambda: None)


def apply_merge(ctx: ServiceContext, plan: MergePlan) -> MergeResult:
    lib = ctx.library
    winner, loser = plan.winner, plan.loser
    mapping = {loser: winner}
    with lib.write_lock():
        if _build_merge(ctx, winner, loser) != plan:
            raise _stale()
        baseline = _issue_keys(ctx)
        steps: list[CommitItem] = []

        fields, perf_rows = read_perf_table(lib)
        if plan.performance_row_map:
            moved = [
                {**r, "citekey": winner, "row_id": plan.performance_row_map[r["row_id"]]}
                if r["row_id"] in plan.performance_row_map and r.get("citekey") == loser
                else r
                for r in perf_rows
            ]
            steps.append(
                WriteItem(
                    lib.root / "data" / "performance.csv", render_perf_csv(fields, moved), True
                )
            )
        for rel in plan.topic_edits:
            path = lib.root / rel
            text = path.read_bytes().decode("utf-8", errors="replace")
            steps.append(WriteItem(path, rewrite_wikilinks(text, mapping).encode("utf-8"), True))
        notes, _ = load_notes(ctx)
        for ck in plan.note_edits:
            steps.append(
                WriteItem(
                    lib.note_path(ck), dump_note(_revise_note(notes[ck], mapping)).encode(), True
                )
            )
        for mv in plan.si_moves:
            steps.append(MoveItem(lib.root / mv.src, lib.root / mv.dest))
        for rel in plan.trash_files:
            steps.append(TrashItem(lib.root / rel))

        extra: dict[str, object] = {}
        if plan.doi_from_loser is not None:
            extra["doi"] = plan.doi_from_loser
        if plan.keywords_from_loser is not None:
            extra["keywords"] = plan.keywords_from_loser
        revised = _revise_note(
            notes[winner], mapping, own=winner, si_files=plan.si_files_after, **extra
        )
        steps.append(WriteItem(lib.note_path(winner), dump_note(revised).encode(), True))

        rows = [r for r in ctx.state.ledger_list() if r.citekey == loser]
        if rows:
            steps.append(
                ledger_hook(ctx, rows, lambda r: (r.outcome, winner, r.detail), "台账改指 winner")
            )
        steps.append(word_cites_hook(ctx, mapping))
        steps.append(_verify_hook(ctx, baseline))
        trash_dir = run_txn(ctx, steps, "merge")
        ctx.state.rename_citekeys_aux(mapping)
    assert trash_dir is not None
    return MergeResult(
        winner=winner,
        loser=loser,
        trash_id=trash_dir.name,
        si_files=plan.si_files_after,
        doi_taken=plan.doi_from_loser is not None,
        keywords_taken=plan.keywords_from_loser is not None,
        notes_edited=plan.note_edits,
        topics_edited=plan.topic_edits,
        word_cites=plan.word_cites,
    )


# ==== 7.5 表征方法归一 ====


class NormalizeEdit(BaseModel):
    citekey: str
    characterization: list[str]  # 归一后
    characterization_unmapped: list[str]
    mapped: list[str]  # 「原写法 → 规范写法」，只列真有变化的


class NormalizePlan(BaseModel):
    selection: PaperSelection
    edits: list[NormalizeEdit]
    unmapped: dict[str, list[str]]  # 映射不上的写法 → 出现它的 citekey
    new_candidates: list[str]  # 将以 unreviewed 进词表的方法名
    warnings: list[str] = Field(default_factory=list)


class NormalizeResult(BaseModel):
    changed: list[str]
    unmapped: dict[str, list[str]]
    candidates_added: list[str]


def _build_normalize(ctx: ServiceContext, sel: PaperSelection) -> NormalizePlan:
    notes, warnings = load_notes(ctx)
    vocab = ctx.vocab.clone()  # 候选先加进副本，同一写法在多篇里只登记一次
    edits: list[NormalizeEdit] = []
    unmapped: dict[str, list[str]] = {}
    for row in select_papers(ctx, sel):
        note = notes.get(row.citekey)
        if note is None:
            continue
        chars: list[str] = []
        leftovers: list[str] = []
        mapped: list[str] = []

        def put(target: list[str], value: str) -> None:
            if value not in target:
                target.append(value)

        for raw in note.paper.characterization:
            name, ok = vocab.normalize_characterization(raw)
            if ok:
                put(chars, name)
                if name != raw:
                    mapped.append(f"{raw} → {name}")
            else:  # 能不能映射都不挪位置：只改能映射的项
                put(chars, raw)
                unmapped.setdefault(raw, []).append(row.citekey)
        for raw in note.paper.characterization_unmapped:
            name, ok = vocab.normalize_characterization(raw)
            if ok:
                put(chars, name)
                mapped.append(f"{raw} → {name}")
            else:  # name 已去掉旧库遗留的 unmapped: 前缀，其余原文保留
                put(leftovers, name)
                unmapped.setdefault(name, []).append(row.citekey)
        if (
            chars != note.paper.characterization
            or leftovers != note.paper.characterization_unmapped
        ):
            edits.append(
                NormalizeEdit(
                    citekey=row.citekey,
                    characterization=chars,
                    characterization_unmapped=leftovers,
                    mapped=mapped,
                )
            )
    # 前缀不进词表方法名；同一方法名在多篇里只登记一次
    _, _, candidates = vocab.absorb_characterization(sorted(unmapped))
    return NormalizePlan(
        selection=sel,
        edits=edits,
        unmapped={k: sorted(set(v)) for k, v in sorted(unmapped.items())},
        new_candidates=candidates,
        warnings=warnings,
    )


def plan_normalize_characterization(ctx: ServiceContext, sel: PaperSelection) -> NormalizePlan:
    """空选择器表示全库。"""
    return _build_normalize(ctx, sel)


def apply_normalize_characterization(ctx: ServiceContext, plan: NormalizePlan) -> NormalizeResult:
    lib = ctx.library
    with lib.write_lock():
        if _build_normalize(ctx, plan.selection) != plan:
            raise _stale()
        steps: list[CommitItem] = []
        if plan.new_candidates:
            old_vocab = ctx.vocab
            new_vocab = old_vocab.clone()
            for name in plan.new_candidates:
                new_vocab.add_method(name, unreviewed=True)
            path = lib.root / "vocab" / "characterization.yaml"
            steps.append(
                WriteItem(path, new_vocab.render_characterization().encode("utf-8"), path.is_file())
            )
            steps.append(vocab_memory_hook(ctx, old_vocab, new_vocab))
        notes, _ = load_notes(ctx)
        for e in plan.edits:
            steps.append(
                WriteItem(
                    lib.note_path(e.citekey),
                    note_bytes_with(
                        notes[e.citekey],
                        characterization=e.characterization,
                        characterization_unmapped=e.characterization_unmapped,
                    ),
                    True,
                )
            )
        if steps:
            run_txn(ctx, steps, "normalize-characterization")
    return NormalizeResult(
        changed=[e.citekey for e in plan.edits],
        unmapped=plan.unmapped,
        candidates_added=plan.new_candidates,
    )
