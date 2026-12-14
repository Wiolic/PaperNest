"""写作页的数据读取（不 import PySide6，规格 10c 第 5.4 节第 5 段约定）。

Word 的读取一律在写作页的 Word 单线程里调用；其余在普通工作线程。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery
from papernest.core.state import JobRecord
from papernest.interfaces.gui.inbox_data import relative_time
from papernest.interfaces.gui.library_data import doi_in, journal_short
from papernest.services import jobs, word
from papernest.services.citations import CiteResult
from papernest.services.context import ServiceContext
from papernest.services.word import REVISION_WARNING, DocReference, DocStatus, StyleInfo
from papernest.services.word.port import DocInfo
from papernest.services.word.selcite import SelCiteResult, SelCiteTarget

# 规格 10 第 9 节的文案；Word 不在时整块显示它
OFFLINE_TEXT = {
    "not_running": "没有检测到正在运行的 Word，请先打开要编辑的文档",
    "no_document": "Word 里没有打开的文档",
    "not_supported": "这台电脑上不能连接 Word（需要 Windows 与 Microsoft Word）",
}


def offline_reason(e: BaseException) -> str | None:
    """Word 不可用而应整块显示说明的错误 → 说明文字；其他错误（忙、受保护…）返回 None。"""
    if not isinstance(e, PaperNestError):
        return None
    if e.code == ErrorCode.NOT_SUPPORTED:
        return OFFLINE_TEXT["not_supported"]
    if e.code == ErrorCode.WORD_UNAVAILABLE:
        reason = str((e.details or {}).get("reason", ""))
        if reason in ("not_running", "no_document"):
            return OFFLINE_TEXT[reason]
    return None


@dataclass
class WordSnapshot:
    documents: list[DocInfo]
    doc: str | None  # 实际传给服务的文档 key；None = 活动文档
    current: DocInfo
    status: DocStatus
    references: list[DocReference]
    styles: list[StyleInfo]

    @property
    def style_id(self) -> str:
        return self.status.style or ""


def pick_doc(documents: list[DocInfo], remembered: str | None) -> str | None:
    """记住的文档还开着就用它，否则不传（活动文档）。"""
    if remembered and any(d.key == remembered for d in documents):
        return remembered
    return None


def load_word(ctx: ServiceContext, remembered: str | None) -> WordSnapshot:
    docs = word.list_documents(ctx)
    doc = pick_doc(docs, remembered)
    status = word.document_status(ctx, doc)
    refs = word.document_references(ctx, doc)
    styles = [s for s in word.list_word_styles(ctx) if s.available]
    return WordSnapshot(docs, doc, status.document, status, refs, styles)


def style_name(styles: list[StyleInfo], style_id: str | None) -> str:
    for s in styles:
        if s.id == style_id:
            return s.name
    return style_id or ""


def status_alerts(st: DocStatus) -> list[str]:
    """状态四格下面的提醒条：修订模式、未识别引用、脚注里的引用、库里已没有的、其他警告。"""
    out: list[str] = []
    if st.track_revisions:
        out.append("文档开着修订模式：" + REVISION_WARNING.split("：", 1)[-1])
    if st.unknown:
        out.append(f"有 {len(st.unknown)} 处引用无法识别（刷新时保留原文字）")
    if st.other_story_citations:
        out.append(f"脚注或文本框里有 {st.other_story_citations} 处引用，不参与编号")
    if st.missing:
        out.append(f"有 {len(st.missing)} 篇文献库里已没有，刷新时按文档里的快照保留")
    if st.bibliographies > 1:
        out.append(f"文档里有 {st.bibliographies} 个参考文献表，只更新第一个")
    for w in st.warnings:
        if w not in out and w != REVISION_WARNING and "参考文献表，只更新第一个" not in w:
            out.append(w)
    return out


# ---- 插入引用的检索 ----


@dataclass(frozen=True)
class PaperHit:
    citekey: str
    title: str
    meta: str  # 期刊（缩写）· 年份 · citekey


def search_papers(ctx: ServiceContext, text: str, limit: int = 20) -> list[PaperHit]:
    text = text.strip()
    if not text:
        return []
    doi = doi_in(text)
    if doi:
        keys = ctx.index.find_by_doi(doi)
        rows = [r for k in keys if (r := ctx.index.get(k)) is not None]
    else:
        rows = ctx.index.search(SearchQuery(text=text, limit=limit)).items
        exact = ctx.index.get(text)  # 直接输入 citekey 也能找到
        if exact is not None and all(r.citekey != exact.citekey for r in rows):
            rows = [exact, *rows]
    out: list[PaperHit] = []
    for r in rows[:limit]:
        bits = [b for b in (journal_short(ctx, r.journal), str(r.year or "")) if b]
        out.append(PaperHit(r.citekey, r.title, " · ".join(bits)))
    return out


# ---- 引文献 ----


@dataclass(frozen=True)
class RecentCite:
    job_id: str
    label: str  # 正文前 12 字 · 相对日期
    status: str


SELCITE_KIND = "word_cite_selection"
SELCITE_TAG = "Word 选中"  # 快捷键与卡片"取 Word 选中"产生的记录在"最近"里的标记


def _cite_text(rec: JobRecord) -> str:
    """任务的正文：`cite` 在参数里；`word_cite_selection` 的句子在结果的 target 里。"""
    if rec.kind == SELCITE_KIND:
        target = (rec.result or {}).get("target") or {}
        return str(target.get("sentence", ""))
    return str(rec.params.get("text", ""))


def recent_label(rec: JobRecord, now: datetime | None = None) -> str:
    text = " ".join(_cite_text(rec).split())
    head = (text[:12] + ("…" if len(text) > 12 else "")) or "（无正文）"
    if rec.kind == SELCITE_KIND:
        head = f"{SELCITE_TAG} · {head}"
    when = relative_time(rec.created_at, now)
    return f"{head} · {when}" if when else head


def recent_cites(ctx: ServiceContext, limit: int = 5) -> list[RecentCite]:
    # `cite` 与 Word 选中（10g）两种记录混排，按创建时间取最近的 limit 条
    recs = [
        *jobs.list_jobs(ctx, kind="cite", limit=limit),
        *jobs.list_jobs(ctx, kind=SELCITE_KIND, limit=limit),
    ]
    recs.sort(key=lambda r: r.created_at, reverse=True)
    return [RecentCite(r.id, recent_label(r), r.status) for r in recs[:limit]]


@dataclass
class CiteView:
    job: JobRecord
    text: str
    result: CiteResult | None
    meta: dict[str, str] = field(default_factory=dict)  # citekey → 期刊 · 年份
    target: SelCiteTarget | None = None  # Word 选中任务：来源句（插入时插到它的句末）


def load_cite_job(ctx: ServiceContext, job_id: str) -> CiteView:
    rec = jobs.get_job(ctx, job_id)
    result: CiteResult | None = None
    target: SelCiteTarget | None = None
    if rec.result and rec.kind == SELCITE_KIND:
        # 展开成与卡片同形的结果：一条论点（contradict 等照 claim.judged 原样）
        sel = SelCiteResult.model_validate(rec.result)
        result = CiteResult(claims=[sel.claim], llm_calls=sel.llm_calls)
        target = sel.target
    elif rec.result:
        result = CiteResult.model_validate(rec.result)
    meta: dict[str, str] = {}
    if result is not None:
        for c in result.claims:
            for j in c.judged:
                bits = [b for b in (journal_short(ctx, j.journal), str(j.year or "")) if b]
                meta[j.citekey] = " · ".join(bits)
    return CiteView(rec, _cite_text(rec), result, meta, target)


def default_picks(result: CiteResult) -> list[str | None]:
    """每条论点默认勾的 citekey（第一条"支持"，与自动建议一致）；按论点下标，没有为 None。"""
    out: list[str | None] = []
    for c in result.claims:
        first = next((j for j in c.judged if j.verdict == "support"), None)
        out.append(first.citekey if first is not None and c.needs_citation else None)
    return out


def split_list(text: str) -> list[str]:
    """逗号（中英文）、顿号、分号分隔的输入 → 去空去重保序。"""
    out: list[str] = []
    for part in re.split(r"[,，、;；]", text):
        s = part.strip()
        if s and s not in out:
            out.append(s)
    return out


__all__ = [
    "OFFLINE_TEXT",
    "CiteView",
    "PaperHit",
    "RecentCite",
    "WordSnapshot",
    "VERDICT_TEXT",
    "cite_markdown",
    "default_picks",
    "load_cite_job",
    "load_word",
    "offline_reason",
    "pick_doc",
    "recent_cites",
    "search_papers",
    "split_list",
    "status_alerts",
    "style_name",
]


VERDICT_TEXT = {"support": "支持", "contradict": "相反", "unclear": "不确定"}


def cite_markdown(result: CiteResult, meta: dict[str, str] | None = None) -> str:
    """复制为 Markdown：每条论点一段引用块，候选一行
    `- [[citekey]] 标题（期刊 · 年份）— 判断：理由`。"""
    meta = meta or {}
    blocks: list[str] = []
    for c in result.claims:
        lines = [f"> {c.text}", ""]
        if not c.needs_citation:
            lines.append(f"无需引用：{c.reason_if_not or '未说明原因'}")
        elif not c.judged:
            lines.append("（没有检索到候选文献）")
        for j in c.judged:
            m = meta.get(j.citekey, "")
            head = f"- [[{j.citekey}]] {j.title}" + (f"（{m}）" if m else "")
            lines.append(f"{head} — {VERDICT_TEXT.get(j.verdict, j.verdict)}：{j.reason}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"
