"""导出的统一请求模型与分发（规格 07 第 6、8 节）：不写新规则，只把三入口的请求交给 exports.py。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import exports
from papernest.services.context import ServiceContext
from papernest.services.exports import ExportFolderPlan
from papernest.services.papers import PaperSelection


class ExportKind(StrEnum):
    BIB = "bib"
    RIS = "ris"
    FOLDER = "folder"
    READABLE = "readable"
    INDEX = "index"
    KEYWORDS = "keywords"
    XLSX = "xlsx"


class DestPolicy(StrEnum):
    """folder 导出的 dest 规则；由入口层选择，服务层执行。"""

    ANY = "any"  # CLI：相对路径按 cwd
    ABSOLUTE = "absolute"  # REST：必须是绝对路径
    EXPORTS_ONLY = "exports_only"  # MCP：缺省用 exports/folder-<时间戳>，给了必须在 exports/ 内


class ExportRequest(BaseModel):
    selection: PaperSelection = Field(default_factory=PaperSelection)
    name: str | None = None  # bib / ris / xlsx 的文件名（不含扩展名）
    dest: str | None = None  # folder 必填
    apply: bool = False  # 只对 folder 有意义：false 只返回预览


class ExportResult(BaseModel):
    kind: ExportKind
    applied: bool
    paths: list[str] = Field(default_factory=list)
    folder_plan: ExportFolderPlan | None = None


def _display(ctx: ServiceContext, path: Path) -> str:
    """库内给相对库根的正斜杠路径，库外给绝对路径。"""
    try:
        return path.resolve().relative_to(ctx.library.root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _is_absolute_any(dest: str) -> bool:
    """Windows 与 POSIX 口径都判；`C:foo`（盘符相对）与 `\foo`（无盘符根）都不算绝对。"""
    win = PureWindowsPath(dest)
    return win.is_absolute() or PurePosixPath(dest).is_absolute()


def _resolve_dest(ctx: ServiceContext, dest: str | None, policy: DestPolicy) -> Path:
    if policy is DestPolicy.EXPORTS_ONLY:
        ex = exports.exports_dir(ctx).resolve()
        if not dest:
            return ex / f"folder-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        if not _is_absolute_any(dest) or "\x00" in dest:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"dest 必须是绝对路径，且位于该库的 exports 目录内：{ex}",
                {"dest": dest, "exports": str(ex)},
            )
        d = Path(dest).resolve()
        if d != ex and ex not in d.parents:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT,
                f"dest 必须位于该库的 exports 目录内：{ex}",
                {"dest": dest, "exports": str(ex)},
            )
        return d
    if not dest:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "导出文件夹需要指定 dest")
    if policy is DestPolicy.ABSOLUTE and (not _is_absolute_any(dest) or "\x00" in dest):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "dest 必须是绝对路径（例如 D:/exports/batch1）",
            {"dest": dest},
        )
    return Path(dest)


def run_export(
    ctx: ServiceContext,
    kind: ExportKind,
    req: ExportRequest,
    *,
    dest_policy: DestPolicy = DestPolicy.ANY,
) -> ExportResult:
    sel = req.selection
    if kind is ExportKind.FOLDER:
        plan = exports.plan_export_folder(ctx, sel, _resolve_dest(ctx, req.dest, dest_policy))
        if not req.apply:
            return ExportResult(kind=kind, applied=False, folder_plan=plan)
        written = exports.apply_export_folder(ctx, plan)
        return ExportResult(
            kind=kind,
            applied=True,
            paths=[_display(ctx, p) for p in written],
            folder_plan=plan,
        )
    paths: list[Path]
    match kind:
        case ExportKind.BIB:
            paths = [exports.export_bib(ctx, sel, req.name)]
        case ExportKind.RIS:
            paths = [exports.export_ris(ctx, sel, req.name)]
        case ExportKind.XLSX:
            paths = [exports.export_xlsx(ctx, sel, req.name)]
        case ExportKind.READABLE:
            paths = exports.export_readable(ctx, sel)
        case ExportKind.INDEX:
            paths = [exports.export_index(ctx)]
        case ExportKind.KEYWORDS:
            paths = [exports.export_keywords(ctx)]
    return ExportResult(kind=kind, applied=True, paths=[_display(ctx, p) for p in paths])


def _not_found() -> PaperNestError:
    # 不存在与越界用同一个错误，不泄露库外路径是否存在
    return PaperNestError(ErrorCode.SOURCE_MISSING, "导出文件不存在")


def resolve_export_file(ctx: ServiceContext, rel: str) -> Path:
    """把 `GET /exports/{path}` 的相对路径解析成 exports/ 内已存在的文件，否则 404 类错误。"""
    if not rel or "\x00" in rel:
        raise _not_found()
    # 按 Windows 与 POSIX 两种口径都拒绝绝对路径、盘符、前导分隔符
    win = PureWindowsPath(rel)
    posix = PurePosixPath(rel)
    if win.is_absolute() or win.drive or win.root or posix.is_absolute() or rel[0] in "/\\":
        raise _not_found()
    base = exports.exports_dir(ctx).resolve()
    try:
        target = (base / rel).resolve()
        target.relative_to(base)
    except (ValueError, OSError):
        raise _not_found() from None
    if not target.is_file():
        raise _not_found()
    return target
