"""paper edit：打星、改标签、写研究笔记（10c 第 0 段）。挂在 `paper` 命令组下。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import (
    JsonOpt,
    LibraryOpt,
    _context,
    _emit,
    _guard,
    _read_input_file,
)
from papernest.interfaces.cli.commands.paper import paper_app
from papernest.services import paper_edit as pe


def _basis_lines(
    citekey: str, plan: pe.ClearBasisPlan | None, result: pe.ClearBasisResult | None
) -> list[str]:
    if plan is None or not plan.changed:
        return [f"{citekey}：笔记没有“仅据摘要”标记，无需去掉。"]
    if result is None:
        return [f"{citekey}：将去掉标记（{plan.note_basis_before}）（预览；去掉 --dry-run 写入）"]
    return [f"{citekey}：已去掉“仅据摘要”标记（原为 {plan.note_basis_before}）。"]


@paper_app.command("edit")
def paper_edit_cmd(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument(help="文献 citekey")],
    rating: Annotated[int | None, typer.Option("--rating", help="星级 1–5；0 清空")] = None,
    tags: Annotated[
        list[str] | None,
        typer.Option("--tag", help="整体替换标签，可多次；与 --no-tags 互斥"),
    ] = None,
    no_tags: Annotated[bool, typer.Option("--no-tags", help="清空全部标签")] = False,
    note: Annotated[str | None, typer.Option("--note", help="研究笔记全文（整节替换）")] = None,
    note_file: Annotated[
        Path | None, typer.Option("--note-file", help="从 UTF-8 文本文件读研究笔记")
    ] = None,
    clear_note: Annotated[bool, typer.Option("--clear-note", help="删除研究笔记")] = False,
    clear_basis: Annotated[
        bool, typer.Option("--clear-basis", help="去掉“仅据摘要”标记（笔记已按全文改好时用）")
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只预览，不写入")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """修改一篇文献的星级、标签或研究笔记（立即写入；--dry-run 只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        if tags and no_tags:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "--tag 与 --no-tags 不能同时用")
        if sum([note is not None, note_file is not None, clear_note]) > 1:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "--note、--note-file、--clear-note 只能给一个"
            )
        edit = pe.PaperEdit(
            rating=rating if rating is not None else pe.UNSET,
            tags=[] if no_tags else (list(tags) if tags else pe.UNSET),
            research_note=(
                ""
                if clear_note
                else note
                if note is not None
                else _read_input_file(note_file)
                if note_file is not None
                else pe.UNSET
            ),
        )
        plan = pe.plan_edit_paper(sc, citekey, edit)
        result = None if dry_run or not plan.changed else pe.apply_edit_paper(sc, citekey, edit)
        basis_plan = pe.plan_clear_note_basis(sc, citekey) if clear_basis else None
        basis_result = (
            pe.apply_clear_note_basis(sc, citekey)
            if basis_plan is not None and basis_plan.changed and not dry_run
            else None
        )

        def render() -> str:
            if not plan.changed and basis_plan is None:
                return "没有需要修改的内容。"
            if not plan.changed:
                return "\n".join(_basis_lines(citekey, basis_plan, basis_result))
            lines = [f"{citekey}：将修改 {', '.join(plan.changed)}"]
            if "rating" in plan.changed:
                lines.append(f"  星级：{plan.rating_before or '无'} → {plan.rating_after or '无'}")
            if "tags" in plan.changed:
                lines.append(
                    f"  标签：{', '.join(plan.tags_before)} → {', '.join(plan.tags_after)}"
                )
                if plan.new_tags:
                    lines.append(f"  新建标签（待确认）：{', '.join(plan.new_tags)}")
            if "research_note" in plan.changed:
                lines.append(
                    f"  研究笔记：{len(plan.research_note_before)} 字 → "
                    f"{len(plan.research_note_after)} 字"
                )
            lines += [f"  提示：{w}" for w in plan.warnings]
            lines.append("已写入。" if result is not None else "（预览；去掉 --dry-run 写入）")
            if basis_plan is not None:
                lines += _basis_lines(citekey, basis_plan, basis_result)
            return "\n".join(lines)

        payload = {"plan": plan.model_dump(mode="json")}
        if result is not None:
            payload["result"] = result.model_dump(mode="json")
        if basis_plan is not None:
            payload["clear_basis"] = {
                "plan": basis_plan.model_dump(mode="json"),
                "result": basis_result.model_dump(mode="json") if basis_result else None,
            }
        _emit(payload, as_json, render)


def register(app: typer.Typer) -> None:
    """命令已在导入时挂到 paper_app 上；这里留空以便与其他命令模块同一形态注册。"""
