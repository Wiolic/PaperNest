"""知识类薄包装（services/cite_ops.py、services/knowledge_ops.py）：阈值、确认、范围解析。"""

from __future__ import annotations

from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.cite_ops import (
    CITE_CONFIRM_THRESHOLD,
    CiteRequest,
    plan_cite_request,
    prepare_cite,
)
from papernest.services.context import ServiceContext
from papernest.services.knowledge_ops import (
    LLM_CALL_NOTICE_THRESHOLD,
    build_perf_query,
    call_notice,
    parse_range,
    save_topic_request,
)
from papernest.services.papers import PaperSelection
from tests.helpers.knowledge_env import RUTH, prepare_library


def test_call_notice_threshold_is_20() -> None:
    assert LLM_CALL_NOTICE_THRESHOLD == CITE_CONFIRM_THRESHOLD == 20
    assert call_notice(20) is None
    msg = call_notice(21)
    assert msg is not None and "预计调用 LLM 21 次" in msg


@pytest.mark.parametrize(
    ("spec", "want"),
    [
        ("overpotential_mV=:300", ("overpotential_mV", (None, 300.0))),
        ("temperature_C=60:", ("temperature_C", (60.0, None))),
        ("temperature_C=-5.5:80", ("temperature_C", (-5.5, 80.0))),
        ("temperature_C=:", ("temperature_C", (None, None))),
    ],
)
def test_parse_range_ok(spec: str, want: tuple[str, tuple[float | None, float | None]]) -> None:
    assert parse_range(spec) == want


@pytest.mark.parametrize("spec", ["", "x", "x=1", "x=1-2", "=1:2", "x=a:2", "x=1:b"])
def test_parse_range_rejects(spec: str) -> None:
    with pytest.raises(PaperNestError) as ei:
        parse_range(spec)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_build_perf_query_accepts_strings_and_mapping() -> None:
    sel = PaperSelection()
    a = build_perf_query(sel, ranges=["overpotential_mV=:300"], test_types=["MEA"])
    b = build_perf_query(sel, ranges={"overpotential_mV": [None, 300]}, test_types=["MEA"])
    assert a == b and a.ranges == {"overpotential_mV": (None, 300.0)}
    with pytest.raises(PaperNestError):
        build_perf_query(sel, ranges={"overpotential_mV": [1, 2, 3]})
    with pytest.raises(PaperNestError):
        build_perf_query(sel, test_types=["nope"])


def test_prepare_cite_threshold_and_confirmation(small_lib_path: Path) -> None:
    prepare_library(small_lib_path)
    ctx = ServiceContext.open(small_lib_path)
    try:
        small = CiteRequest(text="x", keywords=["zebrafish"])  # 句子 + 关键词：1 条论点的判断批数
        assert not plan_cite_request(ctx, small).needs_confirmation
        assert prepare_cite(ctx, small).text == "x"  # 不超阈值，不需要确认
        big = CiteRequest(text="x。" * 5, mode="paragraph", max_candidates=50)
        view = plan_cite_request(ctx, big)
        assert view.needs_confirmation and view.plan.estimated_calls_max > 20
        with pytest.raises(PaperNestError) as ei:
            prepare_cite(ctx, big)
        e = ei.value
        assert e.code == ErrorCode.CONFIRMATION_REQUIRED
        assert e.details["estimated_calls"] == view.plan.estimated_calls_max
        assert prepare_cite(ctx, big.model_copy(update={"confirm": True})).max_candidates == 50
        assert prepare_cite(ctx, big, confirmed=True).mode == "paragraph"  # CLI 的 --yes
        # 请求体本身不合格时先报参数错，不会落到确认逻辑
        with pytest.raises(PaperNestError) as ei2:
            prepare_cite(ctx, CiteRequest(text=" "))
        assert ei2.value.code == ErrorCode.INVALID_ARGUMENT
    finally:
        ctx.close()


def test_save_topic_request_apply_flag(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        md = f"# t\n\n[[{RUTH}]]\n"
        pv = save_topic_request(ctx, "t", md, apply=False)
        assert pv.applied is False and pv.path is None
        assert not (small_lib_path / "topics" / "t.md").exists()
        done = save_topic_request(ctx, "t", md, apply=True)
        assert done.applied is True and done.path == "topics/t.md"
        assert (small_lib_path / "topics" / "t.md").read_text(encoding="utf-8") == md
    finally:
        ctx.close()
