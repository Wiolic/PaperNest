"""主题综述（规格 07 第 3 节）：digest、P08 起草、检查、保存、docx、列出与读取。

综述正文在 `topics/<slug>.md`（真源，用户的文字）；起草稿与 docx 在 `exports/topics/`
（可随时删除，不算改库）。LLM 只产出结构化 JSON，Markdown 由本模块渲染。
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.core.textsim import find_similar_titles
from papernest.core.wikilinks import finditer_outside_code
from papernest.prompts import topic_draft
from papernest.prompts.topic_draft import DigestPaper, TopicDraft
from papernest.services import topics_docx
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, register
from papernest.services.papers import PaperSelection, select_papers

__all__ = [
    "Digest",
    "DocxResult",
    "DraftParams",
    "DraftResult",
    "TopicCheck",
    "TopicInfo",
    "TopicSavePlan",
    "apply_save_topic",
    "build_digest",
    "check_topic",
    "export_topic_docx",
    "list_topics",
    "plan_save_topic",
    "read_topic",
    "render_draft_markdown",
    "run_draft_topic",
    "topic_slug",
]

MAX_SLUG_LEN = 80
# 单次起草送进 LLM 的文献数上限：再多就应当缩小筛选范围，而不是静默截断
MAX_DRAFT_PAPERS = 80
MAX_DIFF_LINES = 200

_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CLOCK$"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\n|#]+?)\s*(?:[|#][^\[\]\n]*)?\]\]")


# ---- slug 与路径 ----


def topic_slug(name: str) -> str:
    """主题名 → 安全文件名主干。

    中文等保留；去掉 Windows 非法字符与路径分隔符；空白折成 `-`；去掉首尾的点、空格、`-`。
    拒绝空结果、保留设备名（CON、NUL、COM1…，含 `CON.txt` 形态）与过长的名字。
    """
    s = unicodedata.normalize("NFC", name)
    s = _ILLEGAL_RE.sub("", s)
    s = re.sub(r"\s+", "-", s.strip())
    s = s.strip(". -")
    if not s:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "主题名不能为空（或只含不能用作文件名的字符）",
            {"name": name},
        )
    if s.split(".")[0].upper() in _RESERVED:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"主题名不能用系统保留名：{s}", {"name": name}
        )
    if len(s) > MAX_SLUG_LEN:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"主题名过长（上限 {MAX_SLUG_LEN} 字符）",
            {"name": name, "length": len(s)},
        )
    return s


def _topic_path(ctx: ServiceContext, slug: str) -> Path:
    return ctx.library.root / "topics" / f"{slug}.md"


def _export_dir(ctx: ServiceContext) -> Path:
    return ctx.library.root / "exports" / "topics"


def _normalize_markdown(markdown: str) -> str:
    """统一 LF，去 BOM，结尾恰好一个换行。"""
    text = markdown.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    return text.rstrip("\n") + "\n" if text.strip() else ""


# ---- digest ----


class DuplicatePair(BaseModel):
    a: str
    b: str
    similarity: float


class Digest(BaseModel):
    selection: PaperSelection
    papers: list[DigestPaper]
    duplicates: list[DuplicatePair] = Field(default_factory=list)  # 只提示，不处理
    warnings: list[str] = Field(default_factory=list)


def _section_text(raw: str) -> str:
    """空节或只有 HTML 注释（模板占位）的节视为空。"""
    s = raw.strip()
    return "" if (not s or s.startswith("<!--")) else s


def _require_condition(sel: PaperSelection) -> None:
    # 旧行为：tags、title_regex、keyword_regex 至少一个；
    # citekeys 单独给也算（第 11 节真实对比用 --citekey 列表）
    if not (sel.tags or sel.title_regex or sel.keyword_regex or sel.citekeys):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "请至少给出标签、标题正则、关键词正则或 citekey 之一，不能直接取全库。",
        )


def build_digest(ctx: ServiceContext, sel: PaperSelection) -> Digest:
    """无 LLM。每篇取标题、年份、期刊、体系与两节正文；组内标题相似度达阈值的列为疑似重复。"""
    _require_condition(sel)
    lib = ctx.library
    rows = select_papers(ctx, sel)
    papers: list[DigestPaper] = []
    warnings: list[str] = []
    for r in rows:
        try:
            note = read_note(lib.note_path(r.citekey), lib.config.note.sections)
        except PaperNestError as e:
            warnings.append(f"笔记无法解析，已跳过：{r.citekey}（{e.message}）")
            continue
        papers.append(
            DigestPaper(
                citekey=r.citekey,
                title=r.title,
                year=r.year,
                journal=r.journal,
                system=r.system,
                method_points=_section_text(note.section("method_points")),
                key_results=_section_text(note.section("key_results")),
            )
        )
    threshold = lib.config.ingest.title_duplicate_threshold
    dups = find_similar_titles([(p.citekey, p.title) for p in papers], threshold)
    return Digest(
        selection=sel,
        papers=papers,
        duplicates=[DuplicatePair(a=a, b=b, similarity=s) for a, b, s in dups],
        warnings=warnings,
    )


# ---- P08 起草 ----


class DraftParams(BaseModel):
    name: str
    selection: PaperSelection = Field(default_factory=PaperSelection)


class DraftResult(BaseModel):
    slug: str
    draft_path: str  # 绝对路径：exports/topics/<slug>.draft.md
    markdown: str
    draft: TopicDraft
    citekeys: list[str]  # 送进 digest 的全部文献
    duplicates: list[DuplicatePair] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _point_line(p: topic_draft.Point) -> str:
    refs = " ".join(f"[[{c}]]" for c in p.citekeys)
    return f"- {_line(p.text)} {refs}"


def render_draft_markdown(name: str, draft: TopicDraft) -> str:
    """结构化初稿 → Markdown：`##` 分组、`###` 小标题、要点后缀 `[[ck]]`。"""
    out: list[str] = [f"# {_line(name)}", ""]

    def block(heading: str, summary: str, points: list[topic_draft.Point]) -> None:
        out.append(f"## {_line(heading)}")
        out.append("")
        if summary.strip():
            out.extend([summary.strip(), ""])
        out.extend(["### 要点", ""])
        if points:
            out.extend(_point_line(p) for p in points)
        else:
            out.append(f"- {topic_draft.INSUFFICIENT}")
        out.append("")

    for g in draft.groups:
        block(g.heading, g.summary, g.points)
    block(topic_draft.TRENDS_HEADING, draft.trends.summary, draft.trends.points)
    out.extend(["## 资料不足、观点分歧与数据缺口", ""])
    if draft.gaps:
        out.extend(f"- {_line(g)}" for g in draft.gaps)
    else:
        out.append("- （模型未指出）")
    out.append("")
    return "\n".join(out)


def run_draft_topic(ctx: ServiceContext, params: DraftParams, job: JobHandle) -> DraftResult:
    slug = topic_slug(params.name)
    llm = ctx.require_llm()  # 没有密钥：在做任何事之前就失败
    digest = build_digest(ctx, params.selection)
    if not digest.papers:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "筛选结果为空，没有可起草的文献。")
    if len(digest.papers) > MAX_DRAFT_PAPERS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"筛选到 {len(digest.papers)} 篇，超过单次起草上限 {MAX_DRAFT_PAPERS} 篇，请缩小范围。",
            {"count": len(digest.papers), "limit": MAX_DRAFT_PAPERS},
        )
    job.check_cancelled()
    job.progress(0, 1, "起草")
    citekeys = [p.citekey for p in digest.papers]
    user = topic_draft.render_user(
        params.name, digest.papers, [(d.a, d.b, d.similarity) for d in digest.duplicates]
    )
    draft = llm.complete_json(
        "summarize",
        topic_draft.render_system(),
        user,
        topic_draft.schema_for(citekeys),
        job_id=job.job_id,
        on_event=job.log,
    )
    markdown = render_draft_markdown(params.name, draft)
    path = _export_dir(ctx) / f"{slug}.draft.md"
    with ctx.library.write_lock():
        ctx.library.atomic_write(path, markdown)
    job.progress(1, 1, slug)
    return DraftResult(
        slug=slug,
        draft_path=str(path),
        markdown=markdown,
        draft=draft,
        citekeys=citekeys,
        duplicates=digest.duplicates,
        warnings=digest.warnings,
    )


register(JobKind(name="topic_draft", params_model=DraftParams, fn=run_draft_topic, resumable=False))


# ---- 检查、保存 ----


class TopicCheck(BaseModel):
    citekeys: list[str]  # 文中出现的 [[…]]，去重、按出现顺序
    missing: list[str]  # 其中库里没有的
    ok: bool


def check_topic(ctx: ServiceContext, markdown: str) -> TopicCheck:
    """`[[citekey]]` 是否都在库里。找不到的只告警，不阻止保存。"""
    seen: list[str] = []
    for m in finditer_outside_code(_WIKILINK_RE, markdown):
        ck = m.group(1).strip()
        if ck not in seen:
            seen.append(ck)
    known = set(ctx.library.list_citekeys())
    missing = [c for c in seen if c not in known]
    return TopicCheck(citekeys=seen, missing=missing, ok=not missing)


class TopicSavePlan(BaseModel):
    slug: str
    name: str
    path: str  # 相对库根，正斜杠
    exists: bool
    old_sha256: str | None = None
    new_sha256: str
    markdown: str  # 归一后将要写入的内容
    added_lines: int = 0
    removed_lines: int = 0
    diff: list[str] = Field(default_factory=list)  # unified diff 行，截断到 MAX_DIFF_LINES
    check: TopicCheck
    warnings: list[str] = Field(default_factory=list)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _build_save_plan(ctx: ServiceContext, name: str, markdown: str) -> TopicSavePlan:
    slug = topic_slug(name)
    text = _normalize_markdown(markdown)
    if not text:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "综述内容为空，不保存。")
    path = _topic_path(ctx, slug)
    exists = path.is_file()
    old = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n") if exists else None
    added = removed = 0
    diff: list[str] = []
    # 新文件也算一次 diff（旧内容为空，全部是新增），否则界面显示"新增 0 行"
    ud = list(
        difflib.unified_diff(
            (old or "").splitlines(), text.splitlines(), "旧", "新", lineterm="", n=1
        )
    )
    added = sum(1 for ln in ud if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in ud if ln.startswith("-") and not ln.startswith("---"))
    diff = ud[:MAX_DIFF_LINES]
    check = check_topic(ctx, text)
    warnings = [f"[[{c}]] 在库里找不到" for c in check.missing]
    if exists:
        warnings.append(f"将覆盖已有综述 topics/{slug}.md（+{added} 行，-{removed} 行）")
    return TopicSavePlan(
        slug=slug,
        name=name,
        path=f"topics/{slug}.md",
        exists=exists,
        old_sha256=_sha(old) if old is not None else None,
        new_sha256=_sha(text),
        markdown=text,
        added_lines=added,
        removed_lines=removed,
        diff=diff,
        check=check,
        warnings=warnings,
    )


def plan_save_topic(ctx: ServiceContext, name: str, markdown: str) -> TopicSavePlan:
    return _build_save_plan(ctx, name, markdown)


def apply_save_topic(ctx: ServiceContext, plan: TopicSavePlan) -> Path:
    """写 `topics/<slug>.md`。写锁内重做 plan 与传入的比对，不一致说明预览后库变了。"""
    lib = ctx.library
    with lib.write_lock():
        ctx.index.sync()
        fresh = _build_save_plan(ctx, plan.name, plan.markdown)
        if fresh != plan:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "库在预览之后发生了变化，请重新预览后再执行。"
            )
        path = _topic_path(ctx, plan.slug)
        lib.atomic_write(path, plan.markdown)
    return path


# ---- 列出、读取 ----


class TopicInfo(BaseModel):
    slug: str
    path: str  # 相对库根
    size: int
    modified: str  # ISO 8601 UTC
    citekeys: int  # 引用的篇数
    missing: int  # 其中库里没有的
    has_docx: bool
    has_draft: bool


def list_topics(ctx: ServiceContext) -> list[TopicInfo]:
    topics_dir = ctx.library.root / "topics"
    if not topics_dir.is_dir():
        return []
    known = set(ctx.library.list_citekeys())
    out: list[TopicInfo] = []
    for p in sorted(topics_dir.glob("*.md")):
        if p.name.startswith("."):
            continue
        text = p.read_bytes().decode("utf-8-sig", errors="replace")
        refs = {m.group(1).strip() for m in finditer_outside_code(_WIKILINK_RE, text)}
        st = p.stat()
        out.append(
            TopicInfo(
                slug=p.stem,
                path=f"topics/{p.name}",
                size=st.st_size,
                modified=datetime.fromtimestamp(st.st_mtime, UTC).isoformat(timespec="seconds"),
                citekeys=len(refs),
                missing=len(refs - known),
                has_docx=(_export_dir(ctx) / f"{p.stem}.docx").is_file(),
                has_draft=(_export_dir(ctx) / f"{p.stem}.draft.md").is_file(),
            )
        )
    return out


def read_topic(ctx: ServiceContext, name: str) -> str:
    slug = topic_slug(name)
    path = _topic_path(ctx, slug)
    if not path.is_file():
        raise PaperNestError(ErrorCode.SOURCE_MISSING, f"找不到主题综述：{slug}", {"slug": slug})
    return path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")


# ---- docx ----


class DocxResult(BaseModel):
    path: str  # 绝对路径：exports/topics/<slug>.docx
    paragraphs: int
    tables: int
    missing_citekeys: list[str] = Field(default_factory=list)  # 仍然生成，但在这里列出
    warnings: list[str] = Field(default_factory=list)  # 不支持的语法等


def export_topic_docx(ctx: ServiceContext, name: str) -> DocxResult:
    """把 `topics/<slug>.md` 转成 docx；缺失的 citekey 照样生成并列出。"""
    markdown = read_topic(ctx, name)
    check = check_topic(ctx, markdown)
    built = topics_docx.build_docx(markdown)  # 读回校验在里面，不符报 internal，不落盘
    slug = topic_slug(name)
    path = _export_dir(ctx) / f"{slug}.docx"
    with ctx.library.write_lock():
        ctx.library.atomic_write(path, built.data)
    warnings = list(built.warnings)
    return DocxResult(
        path=str(path),
        paragraphs=built.paragraphs,
        tables=built.tables,
        missing_citekeys=check.missing,
        warnings=warnings,
    )
