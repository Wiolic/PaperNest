"""tag list / rename / merge / delete / color：标签管理（10c 第 0 段）。"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import tag_manage as tm

tag_app = typer.Typer(help="标签管理", no_args_is_help=True)
ApplyOpt = Annotated[bool, typer.Option("--apply", help="真正执行；缺省只输出预览")]


def _plan_lines(plan: tm.TagPlan) -> list[str]:
    verb = {"rename": f"改名为「{plan.new}」", "merge": f"合并到「{plan.new}」", "delete": "删除"}
    lines = [f"标签「{plan.old}」将{verb[plan.op]}，影响 {plan.affected} 篇"]
    lines += [f"  {ck}" for ck in plan.citekeys]
    if plan.affected > len(plan.citekeys):
        lines.append(f"  … 另有 {plan.affected - len(plan.citekeys)} 篇")
    return lines


def _run(
    ctx: typer.Context, plan_fn, apply_fn, args: tuple[str, ...], apply: bool, library, as_json
) -> None:  # type: ignore[no-untyped-def]
    with _guard(as_json), _context(ctx, library) as sc:
        plan = plan_fn(sc, *args)
        result = apply_fn(sc, *args) if apply else None

        def render() -> str:
            lines = _plan_lines(plan)
            if result is None:
                lines.append("（预览；加 --apply 执行）")
            else:
                lines.append(f"已写入 {len(result.written)} 篇，失败 {len(result.failed)} 篇")
                lines += [f"  [失败] {f['citekey']}：{f['reason']}" for f in result.failed]
                if result.failed:
                    lines.append(f"有失败：词表未收尾。{result.retry_hint}")
            return "\n".join(lines)

        payload = {"plan": plan.model_dump(mode="json")}
        if result is not None:
            payload["result"] = result.model_dump(mode="json")
        _emit(payload, as_json, render)


@tag_app.command("rename")
def tag_rename(
    ctx: typer.Context,
    old: Annotated[str, typer.Argument(help="原标签名")],
    new: Annotated[str, typer.Argument(help="新标签名")],
    apply: ApplyOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """改名：改词表与所有用它的笔记；新名已存在时请改用 merge。"""
    _run(ctx, tm.plan_rename_tag, tm.apply_rename_tag, (old, new), apply, library, as_json)


@tag_app.command("merge")
def tag_merge(
    ctx: typer.Context,
    src: Annotated[str, typer.Argument(help="被合并的标签（合并后消失，并入目标的别名）")],
    dst: Annotated[str, typer.Argument(help="合并到的目标标签")],
    apply: ApplyOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """合并：src 在笔记里换成 dst（去重），词表删 src 并记为 dst 的别名。"""
    _run(ctx, tm.plan_merge_tags, tm.apply_merge_tags, (src, dst), apply, library, as_json)


@tag_app.command("delete")
def tag_delete(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="要删除的标签")],
    apply: ApplyOpt = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """删除：从所有笔记与词表去掉这个标签（某篇因此没有标签也允许）。"""
    _run(ctx, tm.plan_delete_tag, tm.apply_delete_tag, (name,), apply, library, as_json)


@tag_app.command("color")
def tag_color(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="标签名")],
    color: Annotated[str | None, typer.Argument(help="#RRGGBB；省略则恢复默认")] = None,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """换色（即时生效）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        tm.set_tag_color(sc, name, color)
        _emit(
            {"tag": name, "color": color},
            as_json,
            lambda: f"「{name}」颜色已设为 {color}" if color else f"「{name}」已恢复默认颜色",
        )


@tag_app.command("colors")
def tag_colors(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出已设置的标签颜色。"""
    with _guard(as_json), _context(ctx, library) as sc:
        colors = tm.list_tag_colors(sc)
        _emit(
            colors,
            as_json,
            lambda: "\n".join(f"{t}  {c}" for t, c in sorted(colors.items())) or "没有自定义颜色。",
        )


def register(app: typer.Typer) -> None:
    app.add_typer(tag_app, name="tag")
