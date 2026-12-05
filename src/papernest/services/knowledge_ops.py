"""知识功能（主题综述、重生成、性能数据）的三入口共用薄包装（规格 07 第 8 节）。

不写新规则：规则都在 topics.py、regenerate.py、performance.py。这里只做三件入口都要的事：
把"预览 + 预计 LLM 调用次数提示"打包、把 topic 保存做成 plan→apply 一步、把 docx 路径换成
相对 exports/ 的下载路径、把 `列=下限:上限` 的范围条件解析成 `PerfQuery`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services import exports
from papernest.services.context import ServiceContext
from papernest.services.papers import PaperSelection
from papernest.services.performance import PerfParams, PerfPlan, PerfQuery, plan_performance
from papernest.services.regenerate import RegenParams, RegenPlan, plan_regenerate
from papernest.services.topics import (
    DocxResult,
    TopicSavePlan,
    apply_save_topic,
    export_topic_docx,
    plan_save_topic,
)

# 超过这个次数，预览里要醒目地写出调用次数（规格 1.2、R10）
LLM_CALL_NOTICE_THRESHOLD = 20


def call_notice(calls: int) -> str | None:
    if calls <= LLM_CALL_NOTICE_THRESHOLD:
        return None
    return f"预计调用 LLM {calls} 次（超过 {LLM_CALL_NOTICE_THRESHOLD} 次），会产生较多用量"


# ---- 重生成与性能抽取的预览 ----


class RegenPreview(BaseModel):
    plan: RegenPlan
    estimated_calls: int
    many_calls: bool  # 超过提示阈值
    notice: str | None = None


class PerfPreview(BaseModel):
    plan: PerfPlan
    estimated_calls: int
    many_calls: bool
    notice: str | None = None


def preview_regenerate(ctx: ServiceContext, params: RegenParams) -> RegenPreview:
    plan = plan_regenerate(ctx, params)
    return RegenPreview(
        plan=plan,
        estimated_calls=plan.llm_calls,
        many_calls=plan.llm_calls > LLM_CALL_NOTICE_THRESHOLD,
        notice=call_notice(plan.llm_calls),
    )


def preview_performance(ctx: ServiceContext, params: PerfParams) -> PerfPreview:
    plan = plan_performance(ctx, params)
    return PerfPreview(
        plan=plan,
        estimated_calls=plan.estimated_calls,
        many_calls=plan.estimated_calls > LLM_CALL_NOTICE_THRESHOLD,
        notice=call_notice(plan.estimated_calls),
    )


# ---- 主题综述：保存与 docx ----


class TopicSaveRequest(BaseModel):
    markdown: str
    apply: bool = False  # 缺省只返回预览


class TopicSaveOutcome(BaseModel):
    applied: bool
    plan: TopicSavePlan
    path: str | None = None  # 已写入时的相对库根路径


def save_topic_request(
    ctx: ServiceContext, name: str, markdown: str, apply: bool
) -> TopicSaveOutcome:
    plan = plan_save_topic(ctx, name, markdown)
    if not apply:
        return TopicSaveOutcome(applied=False, plan=plan)
    apply_save_topic(ctx, plan)
    return TopicSaveOutcome(applied=True, plan=plan, path=plan.path)


class TopicDocx(DocxResult):
    export_path: str  # 相对库 exports/ 的路径（正斜杠），REST 用它拼下载地址


def topic_docx_request(ctx: ServiceContext, name: str) -> TopicDocx:
    res = export_topic_docx(ctx, name)
    base = exports.exports_dir(ctx).resolve()
    rel = Path(res.path).resolve().relative_to(base).as_posix()
    return TopicDocx(**res.model_dump(), export_path=rel)


# ---- 性能查询的范围条件 ----


def parse_range(spec: str) -> tuple[str, tuple[float | None, float | None]]:
    """`列=下限:上限`，两端可空：`overpotential_mV=:300`、`temperature_C=60:`。"""
    col, sep, rng = spec.partition("=")
    lo_s, colon, hi_s = rng.partition(":")
    col = col.strip()
    if not (sep and colon and col):
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"范围条件格式应为 列=下限:上限（两端可空），收到：{spec}",
            {"spec": spec},
        )
    try:
        lo = float(lo_s) if lo_s.strip() else None
        hi = float(hi_s) if hi_s.strip() else None
    except ValueError:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"范围条件的上下限必须是数字：{spec}", {"spec": spec}
        ) from None
    return col, (lo, hi)


def build_perf_query(
    selection: PaperSelection,
    *,
    test_types: Sequence[str] | None = None,
    reaction: str | None = None,
    electrolyte: str | None = None,
    ranges: Sequence[str] | Mapping[str, Sequence[float | None]] | None = None,
    sample_role: str | None = None,
    limit: int | None = None,
) -> PerfQuery:
    """把三入口的平铺参数转成 `PerfQuery`。

    范围可给 `列=下限:上限` 字符串列表，或 {列: [下限, 上限]}。"""
    parsed: dict[str, tuple[float | None, float | None]] = {}
    if isinstance(ranges, Mapping):
        for col, pair in ranges.items():
            if len(pair) != 2:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"范围条件 {col} 须是 [下限, 上限] 两个值（可为 null）",
                    {"column": col},
                )
            parsed[col] = (pair[0], pair[1])
    else:
        for spec in ranges or []:
            col, bounds = parse_range(spec)
            parsed[col] = bounds
    try:
        return PerfQuery.model_validate(
            {
                "selection": selection,
                "test_types": list(test_types or []),
                "reaction": reaction,
                "electrolyte": electrolyte,
                "ranges": parsed,
                "sample_role": sample_role or None,
                "limit": limit,
            }
        )
    except ValidationError as e:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            "性能查询条件不合法："
            + "；".join(f"{'.'.join(map(str, x['loc']))} {x['msg']}" for x in e.errors()),
        ) from e
