"""维护操作（规格 07 第 7 节，无 LLM，全部 plan/apply）。

本模块 A 段：删除（7.1）、清理 inbox（7.6）、回收区（7.7）。
B 段（改名 7.2、换期刊缩写 7.3、合并 7.4、表征方法归一 7.5）在文件末尾的标记处追加，
共用下面"共用积木"里的函数：全库笔记读取、`[[ck]]` 引用改写、性能 CSV 读写、台账钩子、
确认规则、事务收尾。

约定：apply 在写锁内先重新生成一次计划并与传入的计划比对，库变了就拒绝（不按过期预览动手）；
所有库内变更（文件、性能 CSV、台账）一次 `Library.commit_files` 事务完成或全部回滚。
"""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    CommitItem,
    HookItem,
    Library,
    TrashItem,
    TrashWriteItem,
    WriteItem,
)
from papernest.core.models import PERFORMANCE_COLUMNS, Note
from papernest.core.note_io import dump_note, read_note
from papernest.core.state import LedgerEntry
from papernest.services.context import ServiceContext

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
            ErrorCode.INVALID_ARGUMENT,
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
    return {m.group(1).strip() for m in _WIKILINK_RE.finditer(text)}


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


def read_performance(lib: Library) -> tuple[list[str], list[dict[str, str]]]:
    """data/performance.csv → (列名, 行)。文件不存在时返回标准列名与空行。"""
    path = lib.root / "data" / "performance.csv"
    if not path.is_file():
        return list(PERFORMANCE_COLUMNS), []
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or PERFORMANCE_COLUMNS)
        rows = [{k: (v or "") for k, v in r.items() if k is not None} for r in reader]
    return fields, rows


def render_csv(fields: list[str], rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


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
    _, perf_rows = read_performance(lib)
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

        fields, perf_rows = read_performance(lib)
        removed = [r for r in perf_rows if r.get("citekey") in gone]
        if removed:
            steps.append(TrashWriteItem(PERF_REMOVED_REL, render_csv(fields, removed)))
            kept = [r for r in perf_rows if r.get("citekey") not in gone]
            steps.append(
                WriteItem(lib.root / "data" / "performance.csv", render_csv(fields, kept), True)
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
        _, have = read_performance(lib)
        known = {r.get("row_id") for r in have}
        _, back = _read_csv_text(side.read_bytes())
        perf = sum(1 for r in back if r.get("row_id") not in known)
    return (
        RestorePlan(trash_id=trash_id, files=plain, conflicts=conflicts, performance_rows=perf),
        d,
    )


def _read_csv_text(data: bytes) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    fields = list(reader.fieldnames or PERFORMANCE_COLUMNS)
    return fields, [{k: (v or "") for k, v in r.items() if k is not None} for r in reader]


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
            fields, have = read_performance(lib)
            _, back = _read_csv_text(side_bytes)
            known = {r.get("row_id") for r in have}
            add = [r for r in back if r.get("row_id") not in known]
            merged = len(add)
            if add:
                lib.atomic_write(perf_path, render_csv(fields, have + add))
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


# ==== 7.2–7.5 由 B 段在此之后追加 ====
