"""知识类命令（cite、topic、paper regenerate、perf）共用的文字渲染与参数辅助。"""

from __future__ import annotations

import re
from pathlib import Path

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import PerformanceRow
from papernest.interfaces.cli.commands._common import _read_input_file
from papernest.services.cite_ops import CitePlanView
from papernest.services.knowledge_ops import (
    PerfPreview,
    RegenPreview,
    TopicSaveOutcome,
)
from papernest.services.performance import PerfResult
from papernest.services.regenerate import RegenResult
from papernest.services.topics import DraftResult, TopicCheck, TopicInfo

PREVIEW_HINT = "（预览；加 --apply 执行）"
_KEYWORD_SPLIT = re.compile(r"[,，;；]")


def split_keywords(values: list[str] | None) -> list[str]:
    """`--keywords` 可多次给，每个值里也可以用逗号或分号分隔多个短语。"""
    out: list[str] = []
    for v in values or []:
        out += [p.strip() for p in _KEYWORD_SPLIT.split(v) if p.strip()]
    return out


def read_text_arg(text: str | None, file: Path | None, what: str) -> str:
    """参数里的文字与 `--file` 二选一。"""
    if (text is None) == (file is None):
        raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"{what}请二选一：直接给文字，或用 --file")
    return text if text is not None else _read_input_file(file)  # type: ignore[arg-type]


def notice_line(notice: str | None) -> list[str]:
    """预计调用次数超过阈值时单独一行醒目提示。"""
    return [f"【注意】{notice}"] if notice else []


# ---- cite ----


def cite_plan_lines(view: CitePlanView) -> list[str]:
    p = view.plan
    claims = "1 条" if p.claims_known is not None else "若干条（需先拆论点）"
    return [
        f"文字 {p.chunks} 块，论点 {claims}，候选范围 {p.selected_papers} 篇，"
        f"预计最多调用 LLM {p.estimated_calls_max} 次"
    ]


# ---- topic ----


def check_lines(check: TopicCheck) -> list[str]:
    lines = [f"引用 {len(check.citekeys)} 篇，库里缺 {len(check.missing)} 篇"]
    lines += [f"  [缺失] {c}" for c in check.missing]
    return lines


def topic_info_line(t: TopicInfo) -> str:
    extra = []
    if t.has_docx:
        extra.append("docx")
    if t.has_draft:
        extra.append("草稿")
    tail = f"  [{'、'.join(extra)}]" if extra else ""
    return f"{t.slug}  引用 {t.citekeys} 篇（缺 {t.missing}）  {t.size} 字节  {t.modified}{tail}"


def draft_lines(res: DraftResult) -> list[str]:
    lines = [f"草稿已写入：{res.draft_path}", f"送入综述的文献 {len(res.citekeys)} 篇"]
    lines += [f"  [疑似重复] {d.a} ~ {d.b}（相似度 {d.similarity:.2f}）" for d in res.duplicates]
    lines += [f"  [警告] {w}" for w in res.warnings]
    return lines


def save_lines(out: TopicSaveOutcome) -> list[str]:
    plan = out.plan
    head = "将覆盖" if plan.exists else "将新建"
    lines = [f"{head} {plan.path}"]
    if plan.exists:
        lines.append(f"  +{plan.added_lines} -{plan.removed_lines} 行")
        lines += [f"  {ln}" for ln in plan.diff]
    lines += check_lines(plan.check)
    lines += [f"  [警告] {w}" for w in plan.warnings]
    lines.append(f"已写入 {out.path}" if out.applied else PREVIEW_HINT)
    return lines


# ---- regenerate ----


def regen_preview_lines(pv: RegenPreview) -> list[str]:
    plan = pv.plan
    lines = notice_line(pv.notice)
    lines.append(f"将重新生成 {len(plan.targets)} 篇笔记，预计调用 LLM {pv.estimated_calls} 次")
    for t in plan.targets:
        si = f"，SI {t.si_count} 个" if t.si_count else ""
        lines.append(f"  {t.citekey}  [{t.status}]  文字来自 {t.text_source}{si}")
    if plan.skipped:
        lines.append(f"跳过 {len(plan.skipped)} 篇：")
        lines += [f"  {s.citekey}  {s.reason} {s.detail}".rstrip() for s in plan.skipped]
    if plan.not_considered:
        lines.append(f"另有 {plan.not_considered} 篇候选已超过 --limit，未检查")
    lines += [f"  [警告] {w}" for w in plan.warnings]
    return lines


def regen_result_lines(res: RegenResult) -> list[str]:
    lines = [
        f"已重新生成 {len(res.regenerated)} 篇，跳过 {len(res.skipped)}，"
        f"出错 {len(res.errors)}，LLM 调用 {res.llm_calls} 次"
    ]
    lines += [f"  [完成] {c}" for c in res.regenerated]
    lines += [f"  [跳过] {s.citekey}  {s.reason} {s.detail}".rstrip() for s in res.skipped]
    lines += [f"  [出错] {e.citekey}：{e.code} {e.message}" for e in res.errors]
    if res.stale_readable:
        lines.append("可读导出已过期（重新导出即可覆盖）：" + ", ".join(res.stale_readable))
    if res.candidates_added:
        lines.append("新增待审核的表征方法词条：" + ", ".join(res.candidates_added))
    lines += [f"  [警告] {w}" for w in res.warnings]
    return lines


# ---- performance ----


def perf_preview_lines(pv: PerfPreview) -> list[str]:
    plan = pv.plan
    lines = notice_line(pv.notice)
    lines.append(
        f"选择器命中 {plan.selected} 篇，将抽取 {len(plan.targets)} 篇，"
        f"预计调用 LLM {pv.estimated_calls} 次（{plan.model}）"
    )
    for t in plan.targets:
        cut = "，将被截断" if t.truncated else ""
        lines.append(f"  {t.citekey}  [{t.reason}]  {t.chars} 字符{cut}")
    if plan.skipped:
        lines.append(f"跳过 {len(plan.skipped)} 篇：")
        lines += [f"  {s.citekey}  {s.reason} {s.detail}".rstrip() for s in plan.skipped]
    if plan.over_limit:
        lines.append(f"另有 {plan.over_limit} 篇超过 --limit，未处理")
    return lines


def perf_result_lines(res: PerfResult) -> list[str]:
    lines = [f"处理 {len(res.papers)} 篇，写入 {res.rows_written} 行，LLM 调用 {res.llm_calls} 次"]
    lines += [f"  {p.citekey}  [{p.outcome}]  {p.rows} 行 {p.detail}".rstrip() for p in res.papers]
    return lines


def perf_row_line(r: PerformanceRow) -> str:
    fields = [
        ("T", r.temperature_C, "°C"),
        ("载量", r.catalyst_loading_mg_cm2, " mg/cm2"),
        ("参考电流密度", r.current_density_ref_mA_cm2, " mA/cm2"),
        ("过电位", r.overpotential_mV, " mV"),
        ("槽压", r.cell_voltage_V, " V"),
        ("Tafel", r.tafel_slope_mV_dec, " mV/dec"),
        ("稳定性", r.stability_duration_h, " h"),
    ]
    parts = [f"{k}={v:g}{u}" for k, v, u in fields if v is not None]
    sample = f"{r.sample or '-'}（{r.sample_role}）" if r.sample_role else (r.sample or "-")
    head = f"{r.row_id}  [{r.test_type}]  {sample}  {r.reaction or '-'}  {r.electrolyte or '-'}"
    return f"{head}  " + "  ".join(parts) if parts else head
