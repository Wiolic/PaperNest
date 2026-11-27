"""doctor：库体检。"""

from __future__ import annotations

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import doctor as doctor_service


def doctor(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """检查库的完整性与一致性（只读）；有 error 级问题时退出码为 1。"""
    with _guard(as_json), _context(ctx, library) as sc:
        report = doctor_service.check(sc)

        def render() -> str:
            s = report.summary
            lines = [f"体检结果：{s['error']} 个错误，{s['warning']} 个警告，{s['info']} 条提示"]
            for i in report.issues:
                lines.append(f"[{i.severity}] {i.code}：{i.message}")
                if i.citekeys:
                    lines.append(f"    涉及：{', '.join(i.citekeys)}")
            return "\n".join(lines)

        _emit(report, as_json, render)
        if not report.ok:
            raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    app.command("doctor")(doctor)
