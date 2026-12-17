"""引文献（规格 07 第 2 节，P06、P07）。

流程：拆论点（P07）→ 在笔记全文索引里按字面短语检索候选 → 与选择器求交集并截断 →
每 10 篇一批让 P06 判断 → 每条论点内按 support → contradict → unclear 排序。
不对用户文字或 LLM 输出执行正则（`keyword_regex` 只被当作 `|` 分隔的字面短语）。
"""

from __future__ import annotations

import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import BaseModel, Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import PaperRow
from papernest.core.note_io import read_note
from papernest.prompts import cite_judge as P6
from papernest.prompts import cite_segment as P7
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobHandle, JobKind, register
from papernest.services.papers import PaperSelection, select_papers

CHUNK_CHARS = 6000
BATCH_SIZE = P6.BATCH_SIZE
# 快速路径（Word 选中引文献）单次请求超时：一批 5 篇关思考通常 2–5 s；卡住的请求等满默认超时
# 会把整次拖到 30 s 以上（10g ★ 验收实测），短超时后立刻重发
FAST_TIMEOUT = 12.0
MAX_TEXT_CHARS = 200_000  # 防止误传整本书：超过即拒绝，而不是悄悄花掉几十次调用
FTS_COLUMNS = ("title", "keywords", "body")  # 见 notes_fts：没有单独的 system / key_results 列
MISSING_REASON = "模型未给出判断"
_CREDENTIAL_CODES = frozenset({ErrorCode.CREDENTIALS_MISSING, ErrorCode.CREDENTIALS_INVALID})
_VERDICT_ORDER = {"support": 0, "contradict": 1, "unclear": 2}

Verdict = Literal["support", "contradict", "unclear"]


# ---- 参数与结果 ----


class CiteParams(BaseModel):
    text: str
    mode: Literal["sentence", "paragraph"] = "sentence"
    keywords: list[str] = Field(default_factory=list)
    selection: PaperSelection = Field(default_factory=PaperSelection)
    max_candidates: int = Field(default=30, ge=1, le=200)


class Judged(BaseModel):
    citekey: str
    title: str
    journal: str | None
    year: int | None
    verdict: Verdict
    reason: str
    contradicts_clause: str | None = None
    rank: int = 0  # 检索排名，从 1 起（1 = 最相关）
    note_basis: Literal["abstract", "metadata"] | None = None  # 非 None：笔记不是按全文写的


class ClaimResult(BaseModel):
    text: str
    needs_citation: bool
    reason_if_not: str | None = None
    keywords: list[str] = Field(default_factory=list)
    judged: list[Judged] = Field(default_factory=list)
    skipped_candidates: int = 0  # 检索到（且在选择范围内）但超过上限未送判的篇数


class CiteResult(BaseModel):
    claims: list[ClaimResult]
    llm_calls: int = 0  # 含重试与修正轮


class CitePlan(BaseModel):
    chunks: int
    segment_calls: int  # 拆论点的调用次数（句子模式且给了关键词时为 0）
    claims_known: int | None  # 论点数；需要 P07 才能知道时为 None
    judge_batches_per_claim: int  # 每条论点最多的判断批数
    estimated_calls_max: int  # 论点数未知时按句子数估
    selected_papers: int
    model: str


# ---- 切块与关键词 ----


def split_chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """按段落（空行）贪心打包成不超过 `limit` 字符的块；单个段落超长时在句末标点处硬切。"""
    text = text.replace("\r\n", "\n").strip()
    if len(text) <= limit:
        return [text] if text else []
    pieces: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while len(para) > limit:
            cut = max(para.rfind(c, 0, limit) for c in "。！？.!?;；\n")
            cut = cut + 1 if cut > limit // 2 else limit
            pieces.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            pieces.append(para)
    chunks: list[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + 2 + len(p) > limit:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


_CJK_END_RE = re.compile(r"[。！？]")
_LATIN_END_RE = re.compile(r"([A-Za-z]*)([.!?])(?=\s+[^\W\d_a-z]|\s*$|\s+[一-鿿])")
# 句点前是这些缩写时不算句末（e.g. / i.e. / et al. / Fig. 等）
_ABBREVS = frozenset({"e.g", "i.e", "al", "vs", "etc", "fig", "figs", "eq", "ref", "no", "cf"})


def count_sentences(text: str) -> int:
    """估计句子数，用于预估 P07 的论点数（P07 大致按句拆）。

    只求数量级可靠：宁可偏多，让确认门槛更早触发。小数（0.44）后面不是空白，
    缩写（e.g. / et al.）按词表排除；每个非空行至少算一句。
    """
    total = 0
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        n = len(_CJK_END_RE.findall(line))
        for m in _LATIN_END_RE.finditer(line):
            word = m.group(1).lower()
            prefix = line[: m.start(2)]
            if m.group(2) == "." and (
                word in _ABBREVS or prefix.lower().endswith(("e.g", "i.e", "et al"))
            ):
                continue
            n += 1
        if line[-1] not in "。！？.!?":
            n += 1  # 行末没有标点：这一行仍是一句
        total += max(n, 1)
    return total


def _clean_keywords(keywords: list[str]) -> list[str]:
    """用户给的关键词是字面短语：只去首尾空白、去空、去重。"""
    seen: set[str] = set()
    out: list[str] = []
    for k in keywords:
        k = re.sub(r"\s+", " ", k).strip()
        if k and re.search(r"\w", k) and k.casefold() not in seen:
            seen.add(k.casefold())
            out.append(k)
    return out[: P7.MAX_PHRASES]


# ---- 计划 ----


def _validate(params: CiteParams) -> str:
    text = params.text.strip()
    if not text:
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "要引用的文字不能为空")
    if len(text) > MAX_TEXT_CHARS:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"文字过长（{len(text)} 字符，上限 {MAX_TEXT_CHARS}）",
            {"length": len(text)},
        )
    return text


def plan_cite(ctx: ServiceContext, params: CiteParams) -> CitePlan:
    """预计调用次数，不调 LLM。选择器与文字在这里就校验。"""
    text = _validate(params)
    selected = select_papers(ctx, params.selection)
    chunks = split_chunks(text)
    batches = math.ceil(params.max_candidates / BATCH_SIZE)
    skip_p7 = params.mode == "sentence" and bool(_clean_keywords(params.keywords))
    seg = 0 if skip_p7 else len(chunks)
    if params.mode == "sentence":
        known: int | None = 1
        claims_max = 1
    else:
        known = None
        # P07 大致按句拆论点；按每块 5 条估会低估长段落而绕过确认门槛
        claims_max = max(count_sentences(text), len(chunks))
    return CitePlan(
        chunks=len(chunks),
        segment_calls=seg,
        claims_known=known,
        judge_batches_per_claim=batches,
        estimated_calls_max=seg + claims_max * batches,
        selected_papers=len(selected),
        model=ctx.library.config.llm.model_summarize,
    )


# ---- 执行 ----


class _Claim(BaseModel):
    text: str
    needs_citation: bool
    reason_if_not: str | None
    phrases: list[str]


def _segment(
    ctx: ServiceContext,
    mode: Literal["sentence", "paragraph"],
    text: str,
    job: JobHandle,
    calls: list[int],
    fast: bool = False,
) -> list[_Claim]:
    llm = ctx.require_llm()
    system = P7.render_system()
    chunks = split_chunks(text)

    def on_event(msg: str) -> None:
        calls[0] += 1
        job.log(f"P07 {msg}")

    claims: list[_Claim] = []
    union: list[str] = []
    first_reason: str | None = None
    for i, chunk in enumerate(chunks, start=1):
        job.check_cancelled()
        calls[0] += 1
        out = llm.complete_json(
            "summarize",
            system,
            P7.render_user(chunk, mode, (i, len(chunks))),
            P7.SegmentResult,
            job_id=job.job_id,
            on_event=on_event,
            thinking=False,
            timeout=FAST_TIMEOUT if fast else None,
        )
        for c in out.claims:
            phrases = P7.regex_to_phrases(c.keyword_regex) if c.needs_citation else []
            if mode == "sentence":
                union += phrases
                if not c.needs_citation:
                    first_reason = first_reason or c.reason_if_not
            else:
                if c.needs_citation and not phrases:
                    job.log(f"[P07] 论点的关键词无可用短语，未检索：{c.text[:40]}")
                claims.append(
                    _Claim(
                        text=c.text,
                        needs_citation=c.needs_citation,
                        reason_if_not=c.reason_if_not,
                        phrases=phrases,
                    )
                )
    if mode == "sentence":
        phrases = _clean_keywords(union)
        if phrases:
            return [_Claim(text=text, needs_citation=True, reason_if_not=None, phrases=phrases)]
        return [
            _Claim(
                text=text,
                needs_citation=False,
                reason_if_not=first_reason or "未能生成可用的检索关键词",
                phrases=[],
            )
        ]
    return claims


def _candidate_view(ctx: ServiceContext, row: PaperRow) -> P6.Candidate:
    cfg = ctx.library.config.note.sections
    path = ctx.library.note_path(row.citekey)
    method = results = ""
    if path.is_file():
        note = read_note(path, cfg)
        method, results = note.section("method_points"), note.section("key_results")
    return P6.Candidate(
        citekey=row.citekey,
        year=row.year,
        journal=row.journal,
        title=row.title,
        system=row.system,
        method_points=method,
        key_results=results,
    )


def _judge_claim(
    ctx: ServiceContext,
    claim: _Claim,
    selected: dict[str, PaperRow],
    max_candidates: int,
    job: JobHandle,
    calls: list[int],
    fast: bool = False,
) -> ClaimResult:
    result = ClaimResult(text=claim.text, needs_citation=claim.needs_citation)
    if not claim.needs_citation:
        result.reason_if_not = claim.reason_if_not or "未说明原因"
        return result
    result.keywords = claim.phrases
    if not claim.phrases:
        return result
    hits = [ck for ck, _, _ in ctx.index.phrase_hits(claim.phrases, FTS_COLUMNS) if ck in selected]
    result.skipped_candidates = max(0, len(hits) - max_candidates)
    ranked = hits[:max_candidates]
    if not ranked:
        return result

    llm = ctx.require_llm()
    system = P6.render_system()
    sec = {s.id: s.heading for s in ctx.library.config.note.sections}
    headings = (sec.get("method_points", "方法要点"), sec.get("key_results", "关键图表与数据"))

    lock = threading.Lock()  # 各批并发：计数器与日志顺序要护住

    def on_event(msg: str) -> None:
        with lock:
            calls[0] += 1
        job.log(f"P06 {msg}")

    # fast（Word 选中引文献）：各批同时送判，批大小按并发上限摊开，让最慢的一批尽量短
    # （10g ★ 验收：顺序跑 3 批要 60–85 s）。其余入口仍按每批 BATCH_SIZE 顺序送判。
    workers = max(1, ctx.library.config.llm.max_concurrency) if fast else 1
    size = max(1, min(BATCH_SIZE, math.ceil(len(ranked) / workers))) if fast else BATCH_SIZE
    batches = [(i, ranked[i : i + size]) for i in range(0, len(ranked), size)]

    def judge_batch(batch: list[str]) -> tuple[dict[str, P6.JudgeItem], str]:
        job.check_cancelled()
        cands = [_candidate_view(ctx, selected[ck]) for ck in batch]
        got: dict[str, P6.JudgeItem] = {}
        try:
            with lock:
                calls[0] += 1
            out = llm.complete_json(
                "summarize",
                system,
                P6.render_user(claim.text, cands, headings),
                P6.schema_for(batch),
                job_id=job.job_id,
                on_event=on_event,
                thinking=False,
                timeout=FAST_TIMEOUT if fast else None,
            )
        except PaperNestError as e:
            if e.code in _CREDENTIAL_CODES or e.code == ErrorCode.CANCELLED:
                raise
            job.log(f"[P06] 一批判断失败，该批补 unclear：{e.message[:200]}")
            return got, f"判断失败：{e.message[:100]}"
        for item in out.judgments:
            got.setdefault(item.citekey, item)  # 重复条目取第一条
        return got, MISSING_REASON

    if workers == 1 or len(batches) == 1:
        outcomes = [judge_batch(b) for _, b in batches]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(batches))) as pool:
            futures = [pool.submit(judge_batch, b) for _, b in batches]
            outcomes = [f.result() for f in futures]  # 按批次顺序取，异常原样抛出

    judged: dict[str, Judged] = {}
    for (start, batch), (got, fail) in zip(batches, outcomes, strict=True):
        missing: list[str] = []
        for offset, ck in enumerate(batch):
            row = selected[ck]
            item = got.get(ck)
            if item is None:
                missing.append(ck)
            judged[ck] = Judged(
                citekey=ck,
                title=row.title,
                journal=row.journal,
                year=row.year,
                verdict=item.verdict if item else "unclear",
                reason=item.reason if item else fail,
                contradicts_clause=item.contradicts_clause if item else None,
                rank=start + offset + 1,
                note_basis=row.note_basis,
            )
        if missing and fail == MISSING_REASON:
            job.log(f"[P06] 模型漏判 {len(missing)} 篇，已补 unclear：{', '.join(missing)}")
    result.judged = sorted(judged.values(), key=lambda j: (_VERDICT_ORDER[j.verdict], j.rank))
    return result


def analyze_text(
    ctx: ServiceContext,
    text: str,
    selection: PaperSelection,
    max_candidates: int,
    job: JobHandle,
    *,
    mode: Literal["sentence", "paragraph"] = "paragraph",
    keywords: list[str] | None = None,
    calls: list[int] | None = None,
    selected: dict[str, PaperRow] | None = None,
    report_progress: bool = True,
    fast: bool = False,
) -> list[ClaimResult]:
    """对一段文字做"拆论点（P07）→ 检索 → 判断（P06）"，`run_cite` 与 Word 自动建议共用。

    `calls` 是调用计数器（单元素列表，由调用方持有以便跨多段文字累计）；`selected` 给了就不再
    按 `selection` 重新解析文献范围（自动建议对每个块都调用，范围只需解析一次）；
    `report_progress=False` 时不写进度，由调用方自己报。`text` 由调用方校验长度。
    """
    ctx.require_llm()  # 没有密钥：在任何处理之前就失败
    text = text.strip()
    if selected is None:
        selected = {r.citekey: r for r in select_papers(ctx, selection)}
    if calls is None:
        calls = [0]
    user_kw = _clean_keywords(keywords or [])
    if mode == "paragraph" and user_kw:
        job.log("整段模式忽略 keywords，由 P07 为每条论点生成关键词")
    if mode == "sentence" and user_kw:
        claims = [_Claim(text=text, needs_citation=True, reason_if_not=None, phrases=user_kw)]
    else:
        claims = _segment(ctx, mode, text, job, calls, fast)
    total = len(claims)
    if report_progress:
        job.progress(0, total, "")
    results: list[ClaimResult] = []
    for i, claim in enumerate(claims):
        if report_progress:
            job.progress(i, total, claim.text[:30])
        results.append(_judge_claim(ctx, claim, selected, max_candidates, job, calls, fast))
    if report_progress:
        job.progress(total, total, "")
    return results


def run_cite(ctx: ServiceContext, params: CiteParams, job: JobHandle) -> CiteResult:
    ctx.require_llm()  # 没有密钥：在任何处理之前就失败
    text = _validate(params)
    calls = [0]
    results = analyze_text(
        ctx,
        text,
        params.selection,
        params.max_candidates,
        job,
        mode=params.mode,
        keywords=params.keywords,
        calls=calls,
    )
    return CiteResult(claims=results, llm_calls=calls[0])


register(JobKind(name="cite", params_model=CiteParams, fn=run_cite, resumable=False))


# ---- 文本输出（规格 07 第 2.4 节，旧格式） ----


def format_cite_text(result: CiteResult) -> str:
    """CLI 非 JSON 输出：每条论点一段；不需引用的写"无需引用：<原因>"。"""
    blocks: list[str] = []
    for i, c in enumerate(result.claims, start=1):
        lines = [f"论点 {i}：{c.text}"]
        if not c.needs_citation:
            lines.append(f"无需引用：{c.reason_if_not or '未说明原因'}")
        else:
            if c.keywords:
                lines.append(f"关键词：{' | '.join(c.keywords)}")
            if not c.judged:
                lines.append("（没有检索到候选文献）")
            for j in c.judged:
                venue = f"{j.journal or '未知期刊'}, {j.year if j.year is not None else '年份未知'}"
                line = f"{j.citekey} — 《{j.title}》({venue}) [{j.verdict}]: {j.reason}"
                if j.contradicts_clause:
                    line += f"（矛盾分句：{j.contradicts_clause}）"
                lines.append(line)
            if c.skipped_candidates:
                lines.append(f"（另有 {c.skipped_candidates} 篇候选超过上限，未送判）")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
