"""转纯文本副本（规格 10 第 7 节）：plan/apply，只在副本上改，原文档不碰。

所见即所得：去掉内容控件与引文域代码，保留当前显示的文字和字符格式。
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError, word_unavailable
from papernest.services.context import ServiceContext
from papernest.services.word import _com, _get_port, _session, resolve_document
from papernest.services.word._expired import plan_expired
from papernest.services.word._lock import word_lock
from papernest.services.word.port import BIB_TAG, CITE_PREFIX, DocPort

COPY_SUFFIX = "-纯文本"

# 域代码前缀（去首尾空白、不区分大小写）。规格 0.2 节列的是 4 个软件各"引文 + 参考文献表"两类，
# 这里按这 8 个细类分别计数；"六类"的说法以此为准（保守取更细的口径，汇总由调用方自己加）。
# CITATION / BIBLIOGRAPHY 是 Word 自带域，只写前缀会把 CITATIONxyz 之类误认，故统一要求整词边界。
_WORD_END = r"(?![A-Za-z0-9_])"
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pat + _WORD_END, re.IGNORECASE))
    for name, pat in (
        ("endnote_cite", r"ADDIN\s+EN\.CITE"),  # 也匹配 ADDIN EN.CITE.DATA（'.' 不属词字符）
        ("endnote_bibliography", r"ADDIN\s+EN\.REFLIST"),
        ("zotero_cite", r"ADDIN\s+ZOTERO_ITEM"),
        ("zotero_bibliography", r"ADDIN\s+ZOTERO_BIBL"),
        ("mendeley_cite", r"ADDIN\s+CSL_CITATION"),
        ("mendeley_bibliography", r"ADDIN\s+MENDELEY\s+BIBLIOGRAPHY\s+CSL_BIBLIOGRAPHY"),
        ("word_cite", r"CITATION"),
        ("word_bibliography", r"BIBLIOGRAPHY"),
    )
)
FIELD_KINDS: tuple[str, ...] = tuple(k for k, _ in _KINDS)


def classify_field(code: str) -> str | None:
    """域代码 → 引文域类别（FIELD_KINDS 之一）；不是引文域返回 None。"""
    text = code.strip()
    for name, pat in _KINDS:
        if pat.match(text):
            return name
    return None


class PlainCounts(BaseModel):
    cites: int = 0  # 本软件的引用控件（含脚注等其他文字流里的）
    bibliographies: int = 0  # 本软件的参考文献表控件
    fields: dict[str, int] = Field(default_factory=lambda: dict.fromkeys(FIELD_KINDS, 0))
    other_fields: int = 0  # 其他域（页码、目录、交叉引用…），不动

    @property
    def citation_fields(self) -> int:
        return sum(self.fields.values())


class PlainCopyPlan(BaseModel):
    doc_key: str
    doc_name: str
    source_path: str
    copy_path: str
    counts: PlainCounts
    source_size: int  # 预览时原文件的大小与修改时间；apply 时变了就判过期
    source_mtime_ns: int


class PlainCopyResult(BaseModel):
    path: str
    counts: PlainCounts  # 副本里实际处理的数量
    warnings: list[str] = Field(default_factory=list)


@dataclass
class _Scan:
    counts: PlainCounts
    cite_handles: list[str] = field(default_factory=list)
    bib_handles: list[str] = field(default_factory=list)
    field_handles: list[str] = field(default_factory=list)


def _scan(d: DocPort) -> _Scan:
    out = _Scan(PlainCounts())
    for c in d.controls():  # 含主文与其他文字流
        if c.tag.startswith(CITE_PREFIX):
            out.cite_handles.append(c.handle)
        elif c.tag == BIB_TAG:
            out.bib_handles.append(c.handle)
    for f in d.fields():
        kind = classify_field(f.code)
        if kind is None:
            out.counts.other_fields += 1
        else:
            out.counts.fields[kind] += 1
            out.field_handles.append(f.handle)
    out.counts.cites = len(out.cite_handles)
    out.counts.bibliographies = len(out.bib_handles)
    return out


def _require_saved(d: DocPort) -> Path:
    # 副本取的是磁盘上的文件，必须与屏幕上一致
    if d.info.path is None or not d.info.saved:
        raise word_unavailable("unsaved")
    return Path(d.info.path)


def _candidate(src: Path, n: int) -> Path:
    # 重名时 -2、-3 加在"-纯文本"之后；扩展名沿用原文件（规格写 .docx，原文件是 .doc/.docm 时
    # 字节照抄再改名会打不开，取保守）
    tail = "" if n == 1 else f"-{n}"
    return src.with_name(f"{src.stem}{COPY_SUFFIX}{tail}{src.suffix}")


def _missing_source(src: Path, e: OSError) -> PaperNestError:
    return PaperNestError(ErrorCode.NOT_FOUND, f"原文件不见了：{src}", {"path": str(src)})


def _copy_no_overwrite(src: Path, first: Path) -> Path:
    """把 src 复制到 first，已存在则依次换 -2、-3…，用独占创建保证不覆盖。

    用户文档不在库里，不属于 Library.atomic_write 管辖，直接用标准库复制。
    """
    n = 1
    dest = first
    while True:
        try:
            with src.open("rb") as fin, dest.open("xb") as fout:
                shutil.copyfileobj(fin, fout)
        except FileExistsError:
            n += 1
            dest = _candidate(src, n)
            continue
        except FileNotFoundError as e:
            raise _missing_source(src, e) from e
        except OSError as e:
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                "复制原文件失败（可能被占用或没有权限）",
                {"path": str(src), "error": str(e)[:200]},
            ) from e
        shutil.copystat(src, dest)
        return dest


def _free_copy_path(src: Path) -> Path:
    n = 1
    while _candidate(src, n).exists():
        n += 1
    return _candidate(src, n)


def plan_plain_copy(ctx: ServiceContext, doc: str | None = None) -> PlainCopyPlan:
    with _session(ctx, doc, write=False) as d:
        src = _require_saved(d)
        scan = _scan(d)
        try:
            st = src.stat()
        except OSError as e:
            raise _missing_source(src, e) from e
        return PlainCopyPlan(
            doc_key=d.info.key,
            doc_name=d.info.name,
            source_path=str(src),
            copy_path=str(_free_copy_path(src)),
            counts=scan.counts,
            source_size=st.st_size,
            source_mtime_ns=st.st_mtime_ns,
        )


def apply_plain_copy(ctx: ServiceContext, plan: PlainCopyPlan) -> PlainCopyResult:
    with word_lock(), _com(ctx):
        port = _get_port(ctx)
        d = resolve_document(port, plan.doc_key)
        src = _require_saved(d)
        if d.info.key != plan.doc_key or str(src) != plan.source_path:
            raise plan_expired("文档已不是预览时的那一份", doc=plan.doc_key)
        try:
            st = src.stat()
        except OSError as e:
            raise _missing_source(src, e) from e
        if (st.st_size, st.st_mtime_ns) != (plan.source_size, plan.source_mtime_ns):
            raise plan_expired("原文件在预览之后改动过", path=plan.source_path)
        if _scan(d).counts != plan.counts:
            raise plan_expired("文档里的引用或域数量变了", doc=plan.doc_key)

        dest = _copy_no_overwrite(src, Path(plan.copy_path))
        cd = port.open_file(str(dest))
        scan = _scan(cd)
        warnings: list[str] = []
        if scan.counts != plan.counts:
            warnings.append("副本里的引用或域数量与预览不一致，请在副本里核对")
        if cd.track_revisions:
            # 修订开着时删控件、解除域会在副本里留成修订记号，纯文本副本就不"纯"了；
            # 只关副本的开关，原文档不碰
            cd.stop_tracking_revisions()
            warnings.append("原文档开着修订，副本里已关闭修订后再转换")
        for h in [*scan.cite_handles, *scan.bib_handles]:
            cd.delete_control(h, keep_text=True)  # 删控件留文字
        if scan.field_handles:
            cd.unlink_fields(scan.field_handles)  # 留显示结果
        cd.delete_store()
        cd.save()  # 副本留着打开给用户看；原文档不碰
        return PlainCopyResult(path=str(dest), counts=scan.counts, warnings=warnings)
