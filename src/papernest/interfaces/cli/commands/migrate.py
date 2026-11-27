"""migrate-legacy：旧库迁移。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, _emit, _guard
from papernest.migrate import legacy as legacy_migrate
from papernest.migrate import report as migrate_report
from papernest.migrate import verify as migrate_verify


def migrate_legacy(
    old: Annotated[Path, typer.Argument(help="旧库目录（只读）")],
    new: Annotated[Path, typer.Argument(help="新库目录（必须不存在或为空）")],
    apply: Annotated[bool, typer.Option("--apply", help="真正执行迁移；缺省只分析")] = False,
    report: Annotated[
        Path | None, typer.Option("--report", help="把 Markdown 报告写到此路径")
    ] = None,
    verify_only: Annotated[
        bool, typer.Option("--verify", help="只校验：对比旧库与已迁移的新库")
    ] = False,
    as_json: JsonOpt = False,
) -> None:
    """把旧 PaperTrail 库迁移到新库（先分析，--apply 才写；结束后自动校验）。"""
    with _guard(as_json):
        if verify_only:
            vr = migrate_verify.verify(old, new)
            _emit(vr, as_json, lambda: migrate_report.render_verify(vr))
            if not vr.ok:
                raise typer.Exit(1)
            return
        plan = legacy_migrate.analyze(old)
        vr = None
        if apply and plan.ok:
            legacy_migrate.apply(plan, new, progress=lambda m: typer.echo(m, err=True))
            vr = migrate_verify.verify(old, new)
        md = migrate_report.render_markdown(plan, vr)
        if report is not None:
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_bytes(md.encode("utf-8"))
        _emit(migrate_report.render_json(plan, vr), as_json, lambda: md)
        if not plan.ok:
            if apply:
                typer.echo("存在阻断级问题，未执行迁移。", err=True)
            raise typer.Exit(1)
        if vr is not None and not vr.ok:
            raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    app.command("migrate-legacy")(migrate_legacy)
