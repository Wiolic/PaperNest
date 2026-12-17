"""Word 引用（阶段 10）：服务函数（规格 10 第 5 节）。

算法写在纯模块里（`refresh`、`render`、`store`），COM 只在 `com.py`；本文件把它们接到端口上，
并负责 Word 全进程锁、撤销记录与警告。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError, word_unavailable
from papernest.core.note_io import read_note
from papernest.services.context import ServiceContext
from papernest.services.word._lock import word_lock
from papernest.services.word.csl import paper_to_csl
from papernest.services.word.port import (
    BIB_TAG,
    CITE_PREFIX,
    ControlRef,
    DocInfo,
    DocPort,
    ParagraphText,
    WordPort,
)
from papernest.services.word.refresh import (
    LibItem,
    LibraryView,
    RefreshPlan,
    RefreshResult,
    UnknownCite,
    cite_id_of,
    compute_refresh,
    new_cite_id,
)
from papernest.services.word.render import Run, StyleInfo, list_styles, render, runs_text
from papernest.services.word.store import CiteEntry, DocStore, parse, pick_part

MAX_CITE_KEYS = 20
REVISION_WARNING = "修订模式开着：引用编号与参考文献表由软件生成，这些改动不记为修订"
_PLACEHOLDER = [Run("[…]")]

__all__ = [
    "REVISION_WARNING",
    "DocReference",
    "DocStatus",
    "InsertResult",
    "RefreshResult",
    "RevealFolderResult",
    "StyleInfo",
    "UnknownCite",
    "document_references",
    "document_status",
    "format_reference",
    "insert_citation",
    "list_documents",
    "list_word_styles",
    "move_bibliography_here",
    "refresh_document",
    "resolve_document",
    "reveal_document_folder",
    "select_citation",
    "set_style",
]


class InsertResult(BaseModel):
    cite_id: str
    merged: bool
    rendered_text: str
    refresh: RefreshResult


class RevealFolderResult(BaseModel):
    folder: str


class DocStatus(BaseModel):
    document: DocInfo
    style: str | None  # 部件里没有样式 = 尚未使用
    citations: int
    references: int
    unknown: list[UnknownCite] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # 库里已无的 citekey（含按快照渲染与占位）
    other_story_citations: int
    bibliographies: int
    track_revisions: bool
    legacy_citemap: bool  # 旁边有旧系统的 <名>.citemap.json
    warnings: list[str] = Field(default_factory=list)


# ---- 端口与文档 ----


def _get_port(ctx: ServiceContext) -> WordPort:
    if ctx.word is not None:
        return ctx.word()
    from papernest.services.word.com import get_word_port

    return get_word_port()


def resolve_document(word: WordPort, doc: str | None) -> DocPort:
    """规格 5.1：不传 doc 取唯一或活动文档；传了按 key、name、name 子串（唯一）依次匹配。"""
    docs = word.documents()
    if not docs:
        raise word_unavailable("no_document")
    if not doc:
        pick = docs[0] if len(docs) == 1 else next((d for d in docs if d.active), docs[0])
        return word.open_document(pick.key)
    hit = [d for d in docs if d.key == doc]
    if not hit:
        hit = [d for d in docs if d.name.lower() == doc.lower()]
    if not hit:
        hit = [d for d in docs if doc.lower() in d.name.lower()]
    if not hit:
        raise PaperNestError(ErrorCode.NOT_FOUND, f"找不到文档：{doc}", {"doc": doc})
    if len(hit) > 1:
        raise word_unavailable("ambiguous", documents=[{"key": d.key, "name": d.name} for d in hit])
    return word.open_document(hit[0].key)


@contextmanager
def _com(ctx: ServiceContext) -> Iterator[None]:
    """真实 Word 路径下在当前线程初始化 COM；注入了替身（测试）时什么都不做。"""
    if ctx.word is not None:
        yield
        return
    from papernest.services.word.com import com_session

    with com_session():
        yield


@contextmanager
def _session(ctx: ServiceContext, doc: str | None, *, write: bool) -> Iterator[DocPort]:
    with word_lock(), _com(ctx):
        d = resolve_document(_get_port(ctx), doc)
        if write and (d.info.read_only or d.info.protected):
            raise word_unavailable("protected")
        yield d


def _csl_dir(ctx: ServiceContext) -> Path | None:
    raw = ctx.library.config.word.csl_dir.strip()
    if not raw:
        return None
    p = Path(raw)
    # 相对路径按库根解析（规格未写，取保守）
    return p if p.is_absolute() else ctx.library.root / p


def _lib_view(ctx: ServiceContext) -> LibraryView:
    cfg = ctx.library.config.note.sections

    def get_item(key: str) -> LibItem | None:
        try:
            path = ctx.library.note_path(key)
        except PaperNestError:
            return None
        if not path.is_file():
            return None
        paper = read_note(path, cfg).paper
        return LibItem(paper_to_csl(paper, ctx.vocab), paper.doi)

    return LibraryView(
        get_item=get_item,
        find_by_doi=ctx.index.find_by_doi,
        word_cite=ctx.state.get_word_cite,
    )


def _load_store(d: DocPort) -> tuple[DocStore, list[str]]:
    xml, warnings = pick_part(d.read_store())
    return parse(xml), warnings


# ---- 刷新的执行 ----


def _paragraphs_for(d: DocPort, controls: list[ControlRef]) -> list[ParagraphText]:
    """刷新只看引用所在的段落：只取这几段，其余占空位，序号不变。

    逐段读整篇在四千段的论文上要一分钟（10c 第 7 段验收实测），而状态与刷新都要走这里。"""
    picked = d.paragraphs_at({c.para_index for c in controls if c.para_index >= 0})
    return [picked.get(i) or ParagraphText(index=i, text="") for i in range(d.paragraph_count())]


def _plan(
    ctx: ServiceContext,
    d: DocPort,
    store: DocStore,
    style: str,
    make_cite_id: Callable[[], str] = new_cite_id,
) -> RefreshPlan:
    controls = d.controls()
    return compute_refresh(
        controls,
        _paragraphs_for(d, controls),
        store,
        _lib_view(ctx),
        style=style,
        csl_dir=_csl_dir(ctx),
        make_cite_id=make_cite_id,
    )


def _apply(ctx: ServiceContext, d: DocPort, plan: RefreshPlan, extra: list[str]) -> RefreshResult:
    for cid, keys in plan.new_word_cites:
        ctx.state.add_word_cite(cid, keys)
    for handle, tag in plan.tag_updates:
        d.set_control_tag(handle, tag)
    for handle, runs in plan.run_updates:
        d.set_control_runs(handle, runs)
    handle = plan.bib_handle
    if plan.create_bib:
        handle = d.create_bibliography_at_end(ctx.library.config.word.bibliography_heading)
    if handle is not None and plan.bib_changed:
        d.set_bibliography(handle, plan.bib_entries)
    old, _ = pick_part(d.read_store())
    if old != plan.store_xml and (plan.store.cites or old is not None):
        d.write_store(plan.store_xml)
    result = plan.result
    result.warnings = [*extra, *result.warnings]
    if d.track_revisions:
        result.warnings.append(REVISION_WARNING)
    result.document = d.info.name
    return result


def _register_cite(ctx: ServiceContext, store: DocStore, keys: list[str]) -> str:
    """新建一处引用的身份：生成 cite_id，登记 state 的 word_cites 与文档部件的 cite。

    插入与旧文档升级共用，保证两条路径登记的内容一致。
    """
    cite_id = new_cite_id()
    ctx.state.add_word_cite(cite_id, keys)
    store.cites.append(CiteEntry(cite_id, tuple(keys)))
    return cite_id


def _style_of(ctx: ServiceContext, store: DocStore) -> str:
    return store.style or ctx.library.config.word.default_style


def _refresh(
    ctx: ServiceContext, d: DocPort, store: DocStore, style: str, extra: list[str]
) -> RefreshResult:
    return _apply(ctx, d, _plan(ctx, d, store, style), extra)


# ---- 公开函数 ----


def list_documents(ctx: ServiceContext) -> list[DocInfo]:
    with word_lock(), _com(ctx):
        return _get_port(ctx).documents()


def list_word_styles(ctx: ServiceContext) -> list[StyleInfo]:
    return list_styles(_csl_dir(ctx))


def refresh_document(ctx: ServiceContext, doc: str | None = None) -> RefreshResult:
    with _session(ctx, doc, write=True) as d:
        store, warns = _load_store(d)
        with d.undo_record("PaperNest：刷新引用"):
            return _refresh(ctx, d, store, _style_of(ctx, store), warns)


def set_style(ctx: ServiceContext, doc: str | None, style: str) -> RefreshResult:
    usable = [s.id for s in list_word_styles(ctx) if s.available]
    if style not in usable:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"没有这个样式：{style}", {"available": usable}
        )
    with _session(ctx, doc, write=True) as d:
        store, warns = _load_store(d)
        with d.undo_record("PaperNest：换样式"):
            return _refresh(ctx, d, store, style, warns)


def insert_citation(
    ctx: ServiceContext,
    doc: str | None,
    citekeys: list[str],
    merge_adjacent: bool = True,
) -> InsertResult:
    keys = list(dict.fromkeys(citekeys))
    if not keys:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请至少选择一篇文献")
    if len(keys) > MAX_CITE_KEYS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"一处引用最多 {MAX_CITE_KEYS} 篇，当前 {len(keys)} 篇",
            {"max": MAX_CITE_KEYS},
        )
    view = _lib_view(ctx)
    missing = [k for k in keys if view.get_item(k) is None]
    if missing:
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND,
            f"库里没有这些文献：{', '.join(missing)}",
            {"missing": missing},
        )
    with _session(ctx, doc, write=True) as d:
        store, warns = _load_store(d)
        style = _style_of(ctx, store)
        with d.undo_record("PaperNest：插入引用"):
            controls = d.controls()
            sel = d.selection()
            target = (sel.in_control or sel.after_control) if merge_adjacent else None
            old = next(
                (c for c in controls if c.handle == target and c.story == "main"),
                None,
            )
            old_keys: list[str] | None = None
            if old is not None and (cid := cite_id_of(old.tag)) is not None:
                entry = next((c for c in store.cites if c.id == cid), None)
                old_keys = list(entry.keys) if entry else view.word_cite(cid)
            all_keys = list(dict.fromkeys([*old_keys, *keys])) if old_keys else keys
            new_id = _register_cite(ctx, store, all_keys)
            tag = CITE_PREFIX + new_id
            if old is not None and old_keys:
                handle = d.replace_control(old.handle, tag, _PLACEHOLDER)
                store.cites = [c for c in store.cites if c.id != cite_id_of(old.tag)]
                merged = True
            else:
                if old is not None:
                    warns.append("光标所在的引用无法识别，没有合并，已在原处另插一处")
                handle = d.insert_control_at_selection(tag, _PLACEHOLDER)
                merged = False
            result = _refresh(ctx, d, store, style, warns)
            text = next((c.text for c in d.controls() if c.handle == handle), "")
            if not text:  # 刷新可能因 DOI 修复等原因换过 tag，按新 tag 再找一次
                text = next((c.text for c in d.controls() if c.tag.endswith(new_id)), "")
            return InsertResult(cite_id=new_id, merged=merged, rendered_text=text, refresh=result)


def move_bibliography_here(ctx: ServiceContext, doc: str | None = None) -> RefreshResult:
    with _session(ctx, doc, write=True) as d:
        store, warns = _load_store(d)
        with d.undo_record("PaperNest：移动参考文献表"):
            bibs = d.bibliography()
            # 没有表时在光标处新建、不加标题：先在文末建（无标题）再移过来
            handle = bibs[0] if bibs else d.create_bibliography_at_end("")
            d.move_bibliography_to_selection(handle)
            return _refresh(ctx, d, store, _style_of(ctx, store), warns)


def document_status(ctx: ServiceContext, doc: str | None = None) -> DocStatus:
    with _session(ctx, doc, write=False) as d:
        store, warns = _load_store(d)
        plan = _plan(ctx, d, store, _style_of(ctx, store))
        res = plan.result
        controls = d.controls()
        legacy = False
        if d.info.path:  # 只读检查旁边有没有旧系统的 citemap，不打开
            p = Path(d.info.path)
            legacy = p.with_name(p.stem + ".citemap.json").is_file()
        return DocStatus(
            document=d.info,
            style=store.style,
            citations=res.citations,
            references=res.references,
            unknown=res.unknown,
            missing=[*res.from_snapshot, *res.missing],
            other_story_citations=sum(
                1 for c in controls if c.tag.startswith(CITE_PREFIX) and c.story != "main"
            ),
            bibliographies=sum(1 for c in controls if c.tag == BIB_TAG and c.story == "main"),
            track_revisions=d.track_revisions,
            legacy_citemap=legacy,
            warnings=[*warns, *res.warnings],
        )


class DocReference(BaseModel):
    """文档里引到的一篇文献（写作页"文档里的参考文献"，规格 10c 第 5.4 节第 5 段约定）。"""

    citekey: str
    number: int | None  # 编号类样式的编号（首次出现序）；其余样式为空
    title: str
    meta: str  # 期刊（缩写优先）· 年份
    count: int  # 出现在几处引用里
    in_library: bool  # 库里已没有时为假（显示文档快照里的题录）


def _csl_meta(csl: dict[str, object]) -> tuple[str, str]:
    title = str(csl.get("title") or "")
    journal = str(csl.get("container-title-short") or csl.get("container-title") or "")
    year = ""
    issued = csl.get("issued")
    if isinstance(issued, dict):
        parts = issued.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            year = str(parts[0][0])
    return title, " · ".join(p for p in (journal, year) if p)


def _cited_keys(ctx: ServiceContext, d: DocPort, store: DocStore) -> list[tuple[str, list[str]]]:
    """主文引用控件按文档顺序 → (控件 handle, citekey 列表)；解析口径同刷新（部件 → state 登记）。

    不做 DOI 修复（那是刷新的事）；解析不到的控件跳过。
    """
    by_id = {c.id: list(c.keys) for c in store.cites}
    out: list[tuple[str, list[str]]] = []
    for c in d.controls():
        cid = cite_id_of(c.tag)
        if cid is None or c.story != "main":
            continue
        keys = by_id.get(cid) or ctx.state.get_word_cite(cid)
        if keys:
            out.append((c.handle, list(dict.fromkeys(keys))))
    return out


def document_references(ctx: ServiceContext, doc: str | None = None) -> list[DocReference]:
    """只读：文档引到的文献，按首次出现排序（不写文档）。"""
    with _session(ctx, doc, write=False) as d:
        store, _ = _load_store(d)
        cited = _cited_keys(ctx, d, store)
        style = _style_of(ctx, store)
    order: list[str] = []
    counts: dict[str, int] = {}
    for _, keys in cited:
        for k in keys:
            if k not in counts:
                order.append(k)
                counts[k] = 0
            counts[k] += 1
    kinds = {s.id: s.kind for s in list_word_styles(ctx)}
    numeric = kinds.get(style) == "numeric"
    view = _lib_view(ctx)
    out: list[DocReference] = []
    for i, key in enumerate(order, 1):
        item = view.get_item(key)
        snap = store.items.get(key)
        csl = item.csl if item is not None else (snap.csl if snap is not None else {})
        title, meta = _csl_meta(csl)
        out.append(
            DocReference(
                citekey=key,
                number=i if numeric else None,
                title=title or key,
                meta=meta,
                count=counts[key],
                in_library=item is not None,
            )
        )
    return out


def select_citation(ctx: ServiceContext, doc: str | None, citekey: str) -> bool:
    """把 Word 的光标移到这篇文献第一次被引的地方（只选中控件，不改文档）。找不到返回假。"""
    with _session(ctx, doc, write=False) as d:
        store, _ = _load_store(d)
        for handle, keys in _cited_keys(ctx, d, store):
            if citekey in keys:
                d.select_control(handle)
                return True
    return False


def reveal_document_folder(ctx: ServiceContext, doc: str | None = None) -> RevealFolderResult:
    """在系统文件管理器里打开 Word 已打开文档所在的文件夹。

    只接受文档标识、不接受路径：只能打开 Word 里已打开文档的目录（纯文本副本与原文件同目录）。
    """
    with _session(ctx, doc, write=False) as d:
        path = d.info.path
    if not path:
        raise word_unavailable("unsaved")
    folder = Path(path).parent
    ctx.opener(folder)
    return RevealFolderResult(folder=str(folder))


_LABEL_RE = re.compile(r"^\s*(?:\[\d+\]|\(\d+\)|\d+[.)])\s*")


def format_reference(ctx: ServiceContext, citekey: str, style: str | None = None) -> str:
    """一篇文献按样式排成参考文献表的一条纯文本（界面"复制引用"用；不连 Word）。

    样式缺省取库配置 `[word] default_style`；编号类样式的序号（[1]、1.）去掉。
    """
    item = _lib_view(ctx).get_item(citekey)
    if item is None:
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND, f"找不到文献：{citekey}", {"citekey": citekey}
        )
    out = render(
        style or ctx.library.config.word.default_style,
        {citekey: item.csl},
        [[citekey]],
        csl_dir=_csl_dir(ctx),
    )
    text = runs_text(out.bibliography[0]) if out.bibliography else ""
    return _LABEL_RE.sub("", text.replace("\t", " ")).strip()


# 自动建议（autocite.py 依赖本文件里的内部函数，所以再导出放在最后）
from papernest.services.word.autocite import (  # noqa: E402
    AutociteApplyResult,
    AutociteChoice,
    AutociteEstimate,
    AutociteParams,
    AutociteResult,
    Suggestion,
    apply_autocite,
    estimate_autocite,
    prepare_autocite,
    run_autocite,
)

__all__ += [
    "AutociteApplyResult",
    "AutociteChoice",
    "AutociteEstimate",
    "AutociteParams",
    "AutociteResult",
    "Suggestion",
    "apply_autocite",
    "estimate_autocite",
    "prepare_autocite",
    "run_autocite",
]

# 选中文字引文献（10g；同样依赖本文件的内部函数）
from papernest.services.word.selcite import (  # noqa: E402
    SelCiteApplyResult,
    SelCiteParams,
    SelCitePart,
    SelCitePartResult,
    SelCiteResult,
    SelCiteTarget,
    activate_document,
    apply_cite_selection,
    apply_cite_selection_job,
    apply_cite_selection_parts,
    prepare_cite_selection,
    read_selection_target,
    run_cite_selection,
)

__all__ += [
    "SelCiteApplyResult",
    "SelCiteParams",
    "SelCitePart",
    "SelCitePartResult",
    "SelCiteResult",
    "SelCiteTarget",
    "activate_document",
    "apply_cite_selection",
    "apply_cite_selection_job",
    "apply_cite_selection_parts",
    "prepare_cite_selection",
    "read_selection_target",
    "run_cite_selection",
]

# ---- 第 3 段：纯文本副本、旧文档升级（放文件末尾：这两个模块要从本文件取内部函数） ----
from papernest.services.word.headings import is_heading_style, is_references_heading  # noqa: E402
from papernest.services.word.legacy import (  # noqa: E402
    LegacyApplyResult,
    LegacyPlan,
    apply_upgrade_legacy,
    plan_upgrade_legacy,
)
from papernest.services.word.plain import (  # noqa: E402
    PlainCopyPlan,
    PlainCopyResult,
    apply_plain_copy,
    plan_plain_copy,
)

__all__ += [
    "LegacyApplyResult",
    "LegacyPlan",
    "PlainCopyPlan",
    "PlainCopyResult",
    "apply_plain_copy",
    "apply_upgrade_legacy",
    "is_heading_style",
    "is_references_heading",
    "plan_plain_copy",
    "plan_upgrade_legacy",
]
