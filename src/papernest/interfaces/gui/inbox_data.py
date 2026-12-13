"""收件页的数据（规格 10c 第 5.3 节，第 4 段约定）：只调服务，不 import PySide6。

一次在工作线程里读完列表、计数、标签颜色；详情按 kind 各读各的。界面上的中文说明
（决定项名称、失败原因）也放这里，测试与界面共用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.state import DiscoveryHit, LedgerEntry, ReviewItem, WantedItem
from papernest.interfaces.gui.library_data import (
    DetailData,
    TagInfo,
    journal_short,
    load_detail,
    load_tags,
)
from papernest.services import acquire, attach, inbox_errors, inbox_feed, review
from papernest.services.acquire import AcquireStatus
from papernest.services.context import ServiceContext
from papernest.services.inbox_feed import InboxCounts, InboxEntry

KIND_LABEL = {
    "new": "新入库",
    "review": "待审核",
    "hit": "查新",
    "want": "待下载",
    "error": "入库失败",
}
# 侧栏分类：(键, 名)；"all" 是全部
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("new", "新入库"),
    ("review", "待审核"),
    ("hit", "查新"),
    ("want", "待下载"),
    ("error", "入库失败"),
)

# ---- 相对时间 ----


def _parse(when: str) -> tuple[datetime, bool]:
    """返回 (时间, 是否带时刻)。只有日期的（查新候选的出版日期）按当天零点、不显示时分。"""
    s = when.strip()
    if len(s) <= 10:
        return datetime.combine(date.fromisoformat(s[:10]), datetime.min.time()), False
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt, True


def relative_time(when: str, now: datetime | None = None) -> str:
    """刚刚 / N 分钟前 / 今天 HH:MM / 昨天 / N 天前 / MM-DD / YY-MM-DD（第 4 段约定）。"""
    if not when:
        return ""
    try:
        dt, timed = _parse(when)
    except ValueError:
        return when[:10]
    now = now or datetime.now()
    days = (now.date() - dt.date()).days
    if timed and days == 0:
        secs = (now - dt).total_seconds()
        if 0 <= secs < 60:
            return "刚刚"
        if 0 <= secs < 3600:
            return f"{int(secs // 60)} 分钟前"
        return f"今天 {dt:%H:%M}"
    if days == 0:
        return "今天"
    if days == 1:
        return "昨天"
    if 1 < days < 7:
        return f"{days} 天前"
    if dt.year == now.year:
        return f"{dt:%m-%d}"
    return f"{dt:%y-%m-%d}"


# ---- 列表 ----


@dataclass
class InboxRow:
    kind: str
    key: str
    title: str
    source: str  # 来源说明（第二行右边的灰字）
    when: str
    tags: list[str] = field(default_factory=list)
    sub_kind: str | None = None  # 子类型色块（待审核的子类型、待下载的"下载失败"）

    @property
    def ident(self) -> tuple[str, str]:
        return (self.kind, self.key)


@dataclass
class InboxSnapshot:
    rows: list[InboxRow]
    counts: InboxCounts
    tags: list[TagInfo]


def _source_name(item: ReviewItem | None) -> str:
    if item is None:
        return ""
    src = item.payload.get("source") or {}
    name = src.get("original_name")
    return name if isinstance(name, str) else ""


def _review_source(item: ReviewItem | None, entry: InboxEntry) -> str:
    if item is not None and item.kind == "metadata_missing":
        reason = item.payload.get("reason")
        missing = {"year": "缺年份", "journal": "缺期刊", "title": "缺标题"}.get(str(reason))
        if missing:
            return missing
    name = _source_name(item)
    return f"新文件 {name}" if name else entry.subtitle


def _subtitle(ctx: ServiceContext, entry: InboxEntry) -> str:
    """期刊一律用简称（与文献页同一规则）；服务没给期刊原值时用它拼好的一句。"""
    if entry.journal is None and entry.year is None:
        return entry.subtitle
    journal = journal_short(ctx, entry.journal)
    return " · ".join(x for x in (journal, str(entry.year) if entry.year else "") if x)


def _row(ctx: ServiceContext, entry: InboxEntry, reviews: dict[str, ReviewItem]) -> InboxRow:
    entry = entry.model_copy(update={"subtitle": _subtitle(ctx, entry)})
    source = entry.subtitle
    sub: str | None = None
    if entry.kind == "review":
        source = _review_source(reviews.get(entry.key), entry)
        sub = entry.sub_kind
    elif entry.kind == "hit":
        if entry.sub_kind:
            source = " · ".join(x for x in (entry.subtitle, f"{entry.sub_kind} 领域") if x)
    elif entry.kind == "want":
        sub = entry.sub_kind
        if not sub:
            source = " · ".join(x for x in (entry.subtitle, "等你在浏览器里下载") if x)
    return InboxRow(
        kind=entry.kind,
        key=entry.key,
        title=entry.title,
        source=source,
        when=entry.when,
        tags=list(entry.tags),
        sub_kind=sub,
    )


def load_inbox(ctx: ServiceContext) -> InboxSnapshot:
    entries = inbox_feed.list_inbox(ctx)
    reviews = {it.id: it for it in ctx.state.review_list("open")}
    by: dict[str, int] = {k: 0 for k in KIND_LABEL}
    for e in entries:
        by[e.kind] = by.get(e.kind, 0) + 1
    counts = InboxCounts(total=len(entries), by_kind=by)
    return InboxSnapshot(
        rows=[_row(ctx, e, reviews) for e in entries], counts=counts, tags=load_tags(ctx)
    )


def next_same_kind(rows: list[InboxRow], current: tuple[str, str]) -> InboxRow | None:
    """处理完一条后跳到哪条：列表里它之后的第一条同类，没有就之前的（第 4 段约定）。

    rows 是处理前的列表（当前条还在里面）。
    """
    kind = current[0]
    idx = next((i for i, r in enumerate(rows) if r.ident == current), -1)
    if idx < 0:
        return next((r for r in rows if r.kind == kind), None)
    after = [r for r in rows[idx + 1 :] if r.kind == kind]
    if after:
        return after[0]
    before = [r for r in rows[:idx] if r.kind == kind]
    return before[-1] if before else None


# ---- 待审核 ----

# 决定项：(界面上的名字, 一句说明)；按 kind 区分措辞，未列出的用通用的
_ACTION_TEXT: dict[str, tuple[str, str]] = {
    "skip": ("跳过，不入库", "源文件在收件夹里的移到回收区"),
    "exclude": ("排除这个文件", "以后不再提示；源文件移到回收区"),
    "keep": ("保留文件，不入库", "关闭这条，源文件留在原处"),
    "ingest": ("照常入库", "按当前识别的结果入库"),
    "use_doi": ("用这个 DOI 入库", "尽量用 Crossref 核实元数据"),
    "no_doi": ("不用 DOI，按识别结果入库", ""),
    "bind": ("挂到这篇作为 SI", ""),
    "ingest_as_paper": ("当作独立文献入库", "会再调用一次 LLM 抽取"),
    "retry": ("重新识别归属", "重新做内容识别并尝试配对"),
}
_KIND_ACTION_TEXT: dict[tuple[str, str], tuple[str, str]] = {
    ("duplicate", "skip"): ("是同一篇，丢掉新文件", "新文件移到回收区，台账记为重复"),
    ("duplicate", "ingest"): ("不是同一篇，照常入库", ""),
    ("duplicate", "attach"): ("挂到这一篇", "库里这篇还没有 PDF：把新文件挂给它，citekey 不变"),
    ("metadata_missing", "ingest"): ("保存并入库", "用下面填的元数据补上缺的字段"),
    ("non_journal", "ingest"): ("按非期刊材料入库", "手册、幻灯片、报告等也收进库里"),
    ("needs_ocr", "skip"): ("跳过，不入库", "源文件移到回收区"),
}
# 头部的一句话
_HEADLINE = {
    "duplicate": "这份新文件可能已经在库里",
    "doi_unverified": "DOI 待核实：两个来源不一致",
    "si_pairing": "这份文件像是某篇的 SI",
    "metadata_missing": "元数据缺失，补上再入库",
    "non_journal": "看起来不是期刊论文",
    "needs_ocr": "疑似扫描件：没有可用的文字层",
    "fulltext_rewrite": "已挂上 PDF，要按全文重写笔记吗？",
}
_META_HEADLINE = {
    "doi_mismatch": "文件里的 DOI 与查到的记录对不上",
    "suspect_duplicate": "和库里的一篇很像，是同一篇吗？",
}
# 直接用按钮提交的决定（key → 决定体）；meta_check 与 fulltext_rewrite 不用选项卡
DIRECT_DECISIONS: dict[str, dict[str, Any]] = {
    "ingest_found": {"action": "ingest", "use": "found"},
    "ingest_candidate": {"action": "ingest", "use": "candidate"},
    "ingest": {"action": "ingest"},
    "skip": {"action": "skip"},
    "rewrite": {"action": "rewrite"},
    "keep": {"action": "keep"},
}
ButtonSpec = tuple[str, str, str, str]  # (键, 字, 快捷键提示, variant)
_META_BUTTONS: dict[str, list[ButtonSpec]] = {
    "doi_mismatch": [
        ("ingest_found", "按查到的入库", "Enter", "go"),
        ("ingest_candidate", "按文件的入库", "", "normal"),
        ("skip", "跳过", "", "normal"),
    ],
    "suspect_duplicate": [
        ("ingest", "仍然入库", "", "normal"),
        ("skip", "跳过", "Enter", "go"),
    ],
}
_REWRITE_BUTTONS: list[ButtonSpec] = [
    ("rewrite", "按全文重写", "Enter", "go"),
    ("keep", "保留现有笔记", "", "normal"),
]


def action_text(kind: str, action: str) -> tuple[str, str]:
    return _KIND_ACTION_TEXT.get((kind, action)) or _ACTION_TEXT.get(action, (action, ""))


@dataclass
class CompareCard:
    caption: str
    title: str
    journal: str
    year: str
    doi: str
    citekey: str | None = None


@dataclass
class ReviewView:
    item: ReviewItem
    kind: str
    sub_kind: str
    headline: str
    meta: str  # 来源说明一行
    message: str
    actions: list[str]
    new_card: CompareCard | None = None
    lib_card: CompareCard | None = None
    similarity: float | None = None
    dois: list[tuple[str, str, str]] = field(default_factory=list)  # (来源, DOI, Crossref 标题)
    candidates: list[tuple[str, float, str]] = field(default_factory=list)  # (citekey, 分数, 标题)
    current: dict[str, Any] = field(default_factory=dict)  # 元数据缺失：已识别的字段
    missing: str | None = None
    is_web: bool = False
    # 10e：meta_check 与 fulltext_rewrite 直接给按钮（不用选项卡）；空 = 沿用选项卡 + 提交
    buttons: list[ButtonSpec] = field(default_factory=list)
    rewrite_lines: list[str] = field(default_factory=list)  # fulltext_rewrite 的说明行
    meta_reason: str | None = None


def _card_from(caption: str, data: dict[str, Any], citekey: str | None = None) -> CompareCard:
    year = data.get("year")
    return CompareCard(
        caption=caption,
        title=str(data.get("title") or "（未识别标题）"),
        journal=str(data.get("journal") or ""),
        year=str(year) if year else "",
        doi=str(data.get("doi") or ""),
        citekey=citekey,
    )


def load_review(ctx: ServiceContext, item_id: str, when: str = "") -> ReviewView:
    item = review.get_item(ctx, item_id)
    p = item.payload
    resolved: dict[str, Any] = p.get("resolved") or {}
    name = _source_name(item)
    meta = " · ".join(x for x in (f"新文件 {name}" if name else "", relative_time(when)) if x)
    reason = str(p.get("reason") or "")
    view = ReviewView(
        item=item,
        kind=item.kind,
        sub_kind=inbox_feed.REVIEW_SUB_KIND.get(item.kind, item.kind),
        headline=(
            _META_HEADLINE.get(reason, "题录需要核对")
            if item.kind == "meta_check"
            else _HEADLINE.get(item.kind, "需要你决定")
        ),
        meta=meta,
        message=str(p.get("message") or ""),
        actions=list(review.ACTIONS.get(item.kind, [])),
        is_web=bool((p.get("source") or {}).get("web")),
    )
    if item.kind == "duplicate":
        view.new_card = _card_from("新文件", resolved)
        match = p.get("match")
        if isinstance(match, str) and match:
            paper = ctx.index.get(match)
            data: dict[str, Any] = {}
            if paper is not None:
                data = {
                    "title": paper.title,
                    "journal": paper.journal,
                    "year": paper.year,
                    "doi": paper.doi,
                }
            view.lib_card = _card_from(f"库内已有 · {match}", data, match)
        sim = p.get("similarity")
        view.similarity = float(sim) if isinstance(sim, int | float) else None
        if "attach" in view.actions and not (
            isinstance(match, str) and attach.attachable(ctx, match) == "attach"
        ):
            view.actions.remove("attach")  # 命中的条目已有主文件（或是网页）：不能挂
    elif item.kind == "meta_check":
        _fill_meta_check(ctx, view, p, reason)
    elif item.kind == "fulltext_rewrite":
        basis = {"abstract": "仅据摘要，未读全文", "metadata": "只有题录，还没有笔记"}
        pages = p.get("pages")
        view.rewrite_lines = [
            str(p.get("title") or p.get("citekey") or ""),
            f"PDF：{p.get('pdf_name', '')}" + (f"（{pages} 页）" if pages else ""),
            f"现有笔记：{basis.get(str(p.get('note_basis')), '不是按全文写的')}",
            "按全文重写会调用 LLM；研究笔记、星级与标签保留，“摘要”小节也保留。",
        ]
        view.buttons = list(_REWRITE_BUTTONS)
    elif item.kind == "doi_unverified":
        ex = p.get("extracted_doi") or resolved.get("extracted_doi")
        found = p.get("found_doi") or resolved.get("found_doi")
        if ex:
            view.dois.append(("论文里写的", str(ex), str(p.get("extracted_crossref_title") or "")))
        if found:
            view.dois.append(("按标题查到的", str(found), str(p.get("found_crossref_title") or "")))
    elif item.kind == "si_pairing":
        for pair in p.get("candidates") or []:
            ck, score = str(pair[0]), float(pair[1])
            paper = ctx.index.get(ck)
            view.candidates.append((ck, score, paper.title if paper is not None else ""))
    elif item.kind == "metadata_missing":
        view.current = dict(p.get("current") or {})
        for k in ("title", "year", "journal"):
            view.current.setdefault(k, resolved.get(k))
        view.missing = str(p.get("reason") or "") or None
    return view


def _fill_meta_check(ctx: ServiceContext, view: ReviewView, p: dict[str, Any], reason: str) -> None:
    """题录入库要人判断的两种：DOI 与查到的记录对不上、与库内条目疑似重复。"""
    view.meta_reason = reason
    view.buttons = list(_META_BUTTONS.get(reason, [("skip", "跳过", "", "normal")]))
    cand = p.get("candidate") or {}
    if reason == "doi_mismatch":
        view.new_card = _card_from("文件里的题录", cand)
        view.lib_card = _card_from("按 DOI 查到的题录", p.get("found") or {})
    else:
        view.new_card = _card_from("来源题录", cand)
        match = p.get("match") or {}
        ck = match.get("citekey") if isinstance(match, dict) else None
        if isinstance(ck, str) and ck:
            paper = ctx.index.get(ck)
            data: dict[str, Any] = {}
            if paper is not None:
                data = {
                    "title": paper.title,
                    "journal": paper.journal,
                    "year": paper.year,
                    "doi": paper.doi,
                }
            view.lib_card = _card_from(f"库内已有 · {ck}", data, ck)
        sim = p.get("similarity")
        view.similarity = float(sim) if isinstance(sim, int | float) else None


# ---- 查新、待下载、入库失败 ----


def load_hit(ctx: ServiceContext, key: str) -> DiscoveryHit:
    run_id, hit_key = key.split("|", 1)
    for h in ctx.state.discovery_hits_list(run_id):
        if h.key == hit_key:
            return h
    raise PaperNestError(ErrorCode.NOT_FOUND, "这条查新候选已不存在", {"key": key})


def hit_url(hit: DiscoveryHit) -> str | None:
    """打开原文：按 DOI 拼 doi.org 地址（不是不可信文本里的链接）；没有 DOI 用落地页。"""
    if hit.doi:
        return f"https://doi.org/{hit.doi}"
    url = hit.landing_url or ""
    return url if url.startswith(("https://", "http://")) else None


FAILURE_TEXT = {
    "not_pdf": "取到的不是 PDF",
    "challenge": "需要人机验证",
    "login_required": "需要登录",
    "no_access": "无权访问",
    "no_pdf_link": "页面上没有 PDF 链接",
    "timeout": "超时",
    "network": "网络错误",
    "mismatch": "文件与条目不符",
    "no_oa": "没有开放获取版本",
}
WANT_STATUS = {
    "wanted": "想要",
    "downloading": "下载中",
    "downloaded": "已下载",
    "ingested": "已入库",
    "failed": "下载失败",
    "dismissed": "已忽略",
}


@dataclass
class WantView:
    item: WantedItem
    status: AcquireStatus
    wanted_total: int  # 清单里状态为"想要"的篇数（"协助下载全部想要的"用）


def load_want(ctx: ServiceContext, wanted_id: str) -> WantView:
    item = ctx.state.wanted_get(wanted_id)
    if item is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, "这条待下载已不存在", {"id": wanted_id})
    status = acquire.acquire_status(ctx)
    total = len(ctx.state.wanted_list(["wanted"]))
    return WantView(item=item, status=status, wanted_total=total)


@dataclass
class ErrorView:
    entry: LedgerEntry
    source_found: bool


def load_error(ctx: ServiceContext, sha256: str) -> ErrorView:
    row = ctx.state.ledger_get(sha256)
    if row is None:
        raise PaperNestError(ErrorCode.NOT_FOUND, "这条入库失败记录已不存在", {"sha256": sha256})
    found = row.outcome == "error" and inbox_errors.find_error_source(ctx, sha256) is not None
    return ErrorView(entry=row, source_found=found)


def load_new(ctx: ServiceContext, citekey: str) -> DetailData:
    return load_detail(ctx, citekey)


def timedelta_text(seconds: float) -> str:
    """协助下载面板的倒计时：M:SS。"""
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


# ---- 多选批量处理（10c 第 7 段验收时用户要求） ----

# 每类可批量做的操作：(键, 按钮字)。待审核要逐条看裁决，不给批量。
BATCH_ACTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "new": (("approve", "全部通过"),),
    "hit": (
        ("meta", "只入题录（无 PDF）"),
        ("want", "下载 PDF 入库"),
        ("export", "导出 RIS/BibTeX…"),
        ("dismiss", "忽略"),
    ),
    "want": (("assist", "协助下载"), ("dismiss", "忽略")),
    "error": (("discard", "移到回收区"),),
    "review": (),
}
BATCH_NOTE = {"review": "待审核要逐条看，不能批量处理"}


def group_by_kind(rows: list[InboxRow]) -> dict[str, list[InboxRow]]:
    """按 KIND_LABEL 的顺序分组，组内保持列表顺序。"""
    out: dict[str, list[InboxRow]] = {}
    for kind in KIND_LABEL:
        picked = [r for r in rows if r.kind == kind]
        if picked:
            out[kind] = picked
    return out


def hits_by_run(rows: list[InboxRow]) -> dict[str, list[str]]:
    """查新行的键是 `run_id|hit_key`：按运行分组，批量服务一次只收一个运行。"""
    out: dict[str, list[str]] = {}
    for r in rows:
        run_id, key = r.key.split("|", 1)
        out.setdefault(run_id, []).append(key)
    return out
