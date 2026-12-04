"""维护类命令共用的输出与确认逻辑：预览 / 执行都输出 {"plan", "result"}，仿 paper enrich。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import _emit
from papernest.services.maintenance import (
    CONFIRM_THRESHOLD,
    ClearInboxPlan,
    ClearInboxResult,
    DeletePlan,
    DeleteResult,
    MergePlan,
    MergeResult,
    NormalizePlan,
    NormalizeResult,
    RenamePlan,
    RenameResult,
    RestorePlan,
    RestoreResult,
    TrashEntry,
)

PREVIEW_HINT = "（预览；加 --apply 执行）"


def emit_op(
    plan: BaseModel,
    result: BaseModel | None,
    as_json: bool,
    plan_lines: list[str],
    result_lines: list[str],
) -> None:
    payload: dict[str, Any] = {"plan": plan.model_dump(mode="json")}
    if result is not None:
        payload["result"] = result.model_dump(mode="json")
    lines = [*plan_lines, *(result_lines if result is not None else [PREVIEW_HINT])]
    _emit(payload, as_json, lambda: "\n".join(lines))


def need_yes_error(what: str) -> PaperNestError:
    return PaperNestError(
        ErrorCode.CONFIRMATION_REQUIRED,
        f"{what}超过 {CONFIRM_THRESHOLD} 项，需加 --yes 确认",
        {"threshold": CONFIRM_THRESHOLD},
    )


def _warnings(items: list[str]) -> list[str]:
    return [f"  [警告] {w}" for w in items]


def delete_lines(plan: DeletePlan) -> list[str]:
    lines = [f"将删除 {len(plan.items)} 篇文献（文件进回收区，可用 trash restore 恢复）"]
    for it in plan.items:
        lines.append(f"  {it.citekey}  {len(it.files)} 个文件")
        lines += [f"    {f}" for f in it.files]
        if it.performance_row_ids:
            lines.append(f"    性能数据 {len(it.performance_row_ids)} 行移入回收区")
    for e in plan.related_edits:
        lines.append(f"  将改笔记 {e.citekey} 的 related：去掉 {', '.join(e.removed)}")
    for ck, tops in plan.topic_refs.items():
        lines.append(f"  [注意] {ck} 仍被综述引用（不改动）：{', '.join(tops)}")
    lines += _warnings(plan.warnings)
    if plan.needs_confirmation:
        lines.append(f"  超过 {CONFIRM_THRESHOLD} 篇，执行时需加 --yes 确认")
    return lines


def delete_result_lines(res: DeleteResult) -> list[str]:
    lines = [f"已删除 {len(res.deleted)} 篇，回收区编号 {res.trash_id}"]
    if res.related_edited:
        lines.append(f"  已改 {len(res.related_edited)} 篇笔记的 related")
    for ck, tops in res.topic_refs.items():
        lines.append(f"  [注意] {ck} 仍被综述引用：{', '.join(tops)}")
    return lines


def rename_lines(plan: RenamePlan) -> list[str]:
    lines = [f"将改名 {len(plan.renames)} 篇"]
    for r in plan.renames:
        lines.append(f"  {r.old} → {r.new}")
        lines += [f"    {m.src} → {m.dest}" for m in r.moves]
    if plan.vocab is not None:
        v = plan.vocab
        lines.append(f"  词表：{v.journal} 的缩写 {v.old_abbr} → {v.new_abbr}")
    if plan.note_edits:
        lines.append(
            f"  将改 {len(plan.note_edits)} 篇其他笔记里的引用：{', '.join(plan.note_edits)}"
        )
    if plan.topic_edits:
        lines.append(f"  将改综述：{', '.join(plan.topic_edits)}")
    lines += _warnings(plan.warnings)
    return lines


def rename_result_lines(res: RenameResult) -> list[str]:
    lines = [f"已改名 {len(res.renamed)} 篇"]
    lines += [f"  {p.old} → {p.new}" for p in res.renamed]
    lines.append(
        f"  改了 {len(res.notes_edited)} 篇笔记、{len(res.topics_edited)} 个综述、"
        f"{res.performance_rows} 行性能数据、{res.ledger_rows} 行台账"
    )
    if res.vocab_changed:
        lines.append("  已更新期刊词表")
    return lines


def merge_lines(plan: MergePlan) -> list[str]:
    lines = [f"将把 {plan.loser} 合并进 {plan.winner}（以 {plan.winner} 为准）"]
    if plan.doi_from_loser:
        lines.append(f"  DOI 取自被合并方：{plan.doi_from_loser}")
    if plan.keywords_from_loser:
        lines.append(f"  关键词取自被合并方：{', '.join(plan.keywords_from_loser)}")
    for m in plan.si_moves:
        lines.append(f"  SI：{m.src} → {m.dest}")
    if plan.trash_files:
        lines.append(f"  进回收区的文件 {len(plan.trash_files)} 个：")
        lines += [f"    {f}" for f in plan.trash_files]
    if plan.note_edits:
        lines.append(f"  将改笔记里的引用：{', '.join(plan.note_edits)}")
    if plan.topic_edits:
        lines.append(f"  将改综述：{', '.join(plan.topic_edits)}")
    lines += _warnings(plan.warnings)
    return lines


def merge_result_lines(res: MergeResult) -> list[str]:
    return [
        f"已合并 {res.loser} → {res.winner}，回收区编号 {res.trash_id}",
        f"  SI：{', '.join(res.si_files) or '（无）'}",
    ]


def normalize_lines(plan: NormalizePlan) -> list[str]:
    lines = [f"将归一 {len(plan.edits)} 篇笔记的表征方法"]
    for e in plan.edits:
        lines.append(f"  {e.citekey}")
        lines += [f"    {m}" for m in e.mapped]
    if plan.unmapped:
        lines.append("  映射不上的写法（笔记保留原文）：")
        lines += [f"    {name}：{', '.join(cks)}" for name, cks in plan.unmapped.items()]
    if plan.new_candidates:
        lines.append(f"  将以 unreviewed 进词表候选：{', '.join(plan.new_candidates)}")
    lines += _warnings(plan.warnings)
    return lines


def normalize_result_lines(res: NormalizeResult) -> list[str]:
    lines = [f"已归一 {len(res.changed)} 篇笔记"]
    if res.candidates_added:
        lines.append(f"  已加入词表候选：{', '.join(res.candidates_added)}")
    if res.unmapped:
        lines.append(f"  仍有 {len(res.unmapped)} 种写法映射不上")
    return lines


def clear_inbox_lines(plan: ClearInboxPlan) -> list[str]:
    if not plan.entries:
        return ["inbox 是空的，无需清理"]
    lines = [f"将清理 inbox：{len(plan.entries)} 项、共 {len(plan.files)} 个文件（进回收区）"]
    lines += [f"  {f}" for f in plan.files]
    if plan.needs_confirmation:
        lines.append(f"  超过 {CONFIRM_THRESHOLD} 个文件，执行时需加 --yes 确认")
    return lines


def clear_inbox_result_lines(res: ClearInboxResult) -> list[str]:
    if res.trash_id is None:
        return ["inbox 是空的，未做任何事"]
    return [f"已清理 {len(res.moved)} 项，回收区编号 {res.trash_id}"]


def trash_lines(entries: list[TrashEntry]) -> str:
    if not entries:
        return "回收区是空的。"
    return "\n".join(
        f"{e.trash_id}  {e.operation}  {e.created or '-'}  {len(e.files)} 个文件" for e in entries
    )


def restore_lines(plan: RestorePlan) -> list[str]:
    lines = [f"将恢复回收项 {plan.trash_id}：{len(plan.files)} 个文件"]
    lines += [f"  {f}" for f in plan.files]
    if plan.performance_rows:
        lines.append(f"  并回性能数据 {plan.performance_rows} 行")
    if plan.conflicts:
        lines.append("  [冲突] 原位置已有同名文件，执行会失败（不覆盖）：")
        lines += [f"    {c}" for c in plan.conflicts]
    return lines


def restore_result_lines(res: RestoreResult) -> list[str]:
    lines = [f"已恢复 {len(res.restored)} 个文件"]
    lines += [f"  [提示] {n}" for n in res.notes]
    return lines
