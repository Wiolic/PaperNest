"""性能数据抽取（规格 07 第 5 节，P05）：校验、续跑、原子写回、查询。全部虚构数据。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.prompts import performance_extract as P
from papernest.services import performance as perf
from papernest.services.context import ServiceContext
from papernest.services.jobs import NullJob
from papernest.services.papers import PaperSelection
from papernest.services.performance import (
    PerfParams,
    PerfQuery,
    plan_performance,
    query_performance,
    read_perf_table,
    run_performance,
)

CK1 = "2021-JACS-Ruthenium-Acid-Stability"
CK2 = "2023-JACS-Nickel-Catalyst-Selective"
CK3 = "2022-AdvMater-Copper-Silver-Interface"

Reply = dict[str, Any] | Exception


def row(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "test_type": "half-cell",
        "reaction": "OER",
        "electrolyte": "0.5 M H2SO4",
        "overpotential_mV": 250,
        "current_density_ref_mA_cm2": 10,
    }
    return {**base, **kw}


class StubLLM:
    """按 user 消息里的 citekey 标记返回预置回复；记录所有 user 消息。"""

    def __init__(self, replies: dict[str, Reply]) -> None:
        self.replies = replies
        self.users: list[str] = []

    def complete_json(
        self,
        tier: Any,
        system: str,
        user: str,
        schema: Any,
        *,
        job_id: Any = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> Any:
        assert tier == "extract"
        self.users.append(user)
        for ck, reply in self.replies.items():
            if f"TEXT-{ck}" in user:
                if isinstance(reply, Exception):
                    raise reply
                return schema.model_validate(reply)
        raise AssertionError("没有匹配的预置回复")

    def complete_text(self, *a: Any, **k: Any) -> str:
        raise AssertionError


def make(lib: Path, replies: dict[str, Reply]) -> tuple[ServiceContext, StubLLM]:
    for ck in (CK1, CK2, CK3):
        (lib / "text").mkdir(exist_ok=True)
        (lib / "text" / f"{ck}.txt").write_text(f"TEXT-{ck} " + "x" * 200, encoding="utf-8")
    ctx = ServiceContext.open(lib)
    llm = StubLLM(replies)
    ctx.llm = llm  # type: ignore[assignment]
    return ctx, llm


@pytest.fixture
def lib(small_lib_path: Path) -> Path:
    return small_lib_path


def csv_bytes(lib: Path) -> bytes:
    return (lib / "data" / "performance.csv").read_bytes()


def sel(*cks: str) -> PerfParams:
    return PerfParams(selection=PaperSelection(citekeys=list(cks)))


# ---- 校验 ----


def test_performance_numeric_fields_validated() -> None:
    out = P.PerfExtraction.model_validate(
        {
            "rows": [
                {
                    "test_type": " Device ",
                    "reaction": None,
                    "electrolyte": "",
                    "temperature_C": "~80",
                    "cell_voltage_V": "1.5 V",
                    "overpotential_mV": "80 mV",
                    "catalyst_loading_mg_cm2": "10-20",
                    "tafel_slope_mV_dec": "room temperature",
                    "stability_duration_h": "N/A",
                    "current_density_ref_mA_cm2": 10,
                    "degradation_rate": None,
                    "other_metrics": "FE 99%",
                },
                {"test_type": "bogus"},
            ]
        }
    )
    r, r2 = out.rows
    assert r.test_type == "MEA"
    assert (r.reaction, r.electrolyte) == ("unknown", "unknown")
    assert r.temperature_C == 80.0 and r.cell_voltage_V == 1.5 and r.overpotential_mV == 80.0
    assert r.current_density_ref_mA_cm2 == 10.0
    assert r.catalyst_loading_mg_cm2 is None and r.tafel_slope_mV_dec is None
    assert r.stability_duration_h is None  # 占位值，不留痕
    assert r.degradation_rate == ""
    assert (
        r.other_metrics
        == "FE 99%; catalyst_loading_mg_cm2=10-20; tafel_slope_mV_dec=room temperature"
    )
    assert r2.test_type == "unknown" and r2.other_metrics == ""


@pytest.mark.parametrize(
    ("col", "raw", "want"),
    [
        ("current_density_ref_mA_cm2", "10 mA cm-2", 10.0),
        ("current_density_ref_mA_cm2", "10 mA/cm2", 10.0),
        ("current_density_ref_mA_cm2", "10 mA cm−2", 10.0),
        ("catalyst_loading_mg_cm2", "0.5 mg/cm2", 0.5),
        ("catalyst_loading_mg_cm2", "0.5 mg cm^-2", 0.5),
        ("tafel_slope_mV_dec", "45 mV dec-1", 45.0),
        ("tafel_slope_mV_dec", "45 mV/dec", 45.0),
        ("temperature_C", "≈ 80 °C", 80.0),
        ("temperature_C", "approx. 80 oC", 80.0),
        ("stability_duration_h", "100 hrs", 100.0),
        ("stability_duration_h", "1,000 hours", 1000.0),
        ("stability_duration_h", "1e-3", 0.001),
        ("overpotential_mV", "-45 mV", -45.0),
        ("overpotential_mV", "ca. 250 MV", 250.0),
    ],
)
def test_numeric_unit_spellings_extracted(col: str, raw: str, want: float) -> None:
    r = P.PerfRowOut.model_validate({col: raw})
    assert getattr(r, col) == want and r.other_metrics == ""


@pytest.mark.parametrize(
    ("col", "raw"),
    [
        ("overpotential_mV", "0.35 V"),
        ("stability_duration_h", "3 days"),
        ("stability_duration_h", ">1000 h"),
        ("cell_voltage_V", "1800 mV"),
        ("current_density_ref_mA_cm2", "10-20 mA cm-2"),
    ],
)
def test_numeric_unit_mismatch_kept_in_other_metrics(col: str, raw: str) -> None:
    r = P.PerfRowOut.model_validate({col: raw, "other_metrics": "FE 99%"})
    assert getattr(r, col) is None
    assert r.other_metrics == f"FE 99%; {col}={raw}"


def test_perf_extraction_accepts_bare_list_and_null() -> None:
    assert len(P.PerfExtraction.model_validate([{"test_type": "MEA"}]).rows) == 1
    assert P.PerfExtraction.model_validate({"rows": None}).rows == []


def test_user_message_states_truncation() -> None:
    assert "共 500 字符，提供前 100 字符" in P.render_user("a" * 100, 500)
    assert "已全部提供" in P.render_user("a" * 100, 100)
    assert "前几页" not in P.render_system()


# ---- 写回、幂等、崩溃安全 ----


def test_performance_rerun_is_idempotent_and_crash_safe(lib: Path) -> None:
    ctx, llm = make(lib, {CK1: {"rows": [row(), row(reaction="HER", overpotential_mV="~80")]}})
    res = run_performance(ctx, sel(CK1), NullJob())
    assert res.rows_written == 2
    first = csv_bytes(lib)
    _, rows = read_perf_table(ctx.library)
    assert [r["row_id"] for r in rows] == [f"{CK1}#1", f"{CK1}#2"]
    assert rows[1]["overpotential_mV"] == "80"

    # 在写 CSV 的那一步注入故障：旧文件逐字节不变，没有残留临时文件
    def boom(idx: int, kind: str) -> None:
        raise RuntimeError("注入故障")

    ctx.library.fault_hook = boom
    llm.replies[CK1] = {"rows": [row(reaction="ORR")]}
    with pytest.raises(RuntimeError):
        run_performance(
            ctx, PerfParams(selection=PaperSelection(citekeys=[CK1]), force=True), NullJob()
        )
    ctx.library.fault_hook = None
    assert csv_bytes(lib) == first
    assert not [p for p in (lib / "data").iterdir() if p.name.startswith(".")]

    # 同样输入 force 重跑：结果逐字节相同（row_id 稳定）
    llm.replies[CK1] = {"rows": [row(), row(reaction="HER", overpotential_mV="~80")]}
    run_performance(
        ctx, PerfParams(selection=PaperSelection(citekeys=[CK1]), force=True), NullJob()
    )
    assert csv_bytes(lib) == first


def test_write_replaces_only_batch_citekeys_and_sorts(lib: Path) -> None:
    ctx, _ = make(lib, {CK1: {"rows": [row()]}, CK2: {"rows": [row(reaction="HER")]}})
    run_performance(ctx, sel(CK2), NullJob())
    run_performance(ctx, sel(CK1), NullJob())
    _, rows = read_perf_table(ctx.library)
    assert [r["citekey"] for r in rows] == [CK1, CK2]  # 按 citekey 排序


# ---- 续跑 ----


def test_resume_skips_done_and_force_reruns(lib: Path) -> None:
    ctx, llm = make(lib, {CK1: {"rows": [row()]}})
    run_performance(ctx, sel(CK1), NullJob())
    assert len(llm.users) == 1
    plan = plan_performance(ctx, sel(CK1))
    assert plan.targets == [] and plan.skipped[0].reason == "up_to_date"
    run_performance(ctx, sel(CK1), NullJob())
    assert len(llm.users) == 1
    run_performance(ctx, PerfParams(selection=sel(CK1).selection, force=True), NullJob())
    assert len(llm.users) == 2


def test_empty_marked_and_not_retried(lib: Path) -> None:
    ctx, llm = make(lib, {CK1: {"rows": []}})
    res = run_performance(ctx, sel(CK1), NullJob())
    assert res.papers[0].outcome == "empty"
    mark = ctx.state.task_mark_get("performance", CK1)
    assert mark is not None and mark.outcome == "empty"
    run_performance(ctx, sel(CK1), NullJob())
    assert len(llm.users) == 1


def test_input_hash_change_reruns(lib: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, llm = make(lib, {CK1: {"rows": [row()]}})
    run_performance(ctx, sel(CK1), NullJob())
    monkeypatch.setattr(P, "PROMPT_VERSION", "performance_extract/999")
    plan = plan_performance(ctx, sel(CK1))
    assert [t.reason for t in plan.targets] == ["input_changed"]
    llm.replies[CK1] = {"rows": [row(reaction="HER")]}
    run_performance(ctx, sel(CK1), NullJob())
    assert len(llm.users) == 2
    assert [r["reaction"] for r in read_perf_table(ctx.library)[1]] == ["HER"]


def test_existing_rows_without_mark_skipped_unless_force(lib: Path) -> None:
    (lib / "data" / "performance.csv").write_text(
        ",".join(perf.PERFORMANCE_COLUMNS) + f"\n{CK1},{CK1}#1,MEA,OER,x,,,,,,,,,,\n",
        encoding="utf-8",
    )
    ctx, llm = make(lib, {CK1: {"rows": [row()]}})
    plan = plan_performance(ctx, sel(CK1))
    assert plan.skipped[0].reason == "has_rows"
    run_performance(ctx, sel(CK1), NullJob())
    assert llm.users == []
    run_performance(ctx, PerfParams(selection=sel(CK1).selection, force=True), NullJob())
    assert len(llm.users) == 1


def test_forced_rerun_with_zero_rows_keeps_old_rows(lib: Path) -> None:
    ctx, llm = make(lib, {CK1: {"rows": [row()]}})
    run_performance(ctx, sel(CK1), NullJob())
    llm.replies[CK1] = {"rows": []}
    res = run_performance(ctx, PerfParams(selection=sel(CK1).selection, force=True), NullJob())
    assert res.papers[0].outcome == "error"
    assert len(read_perf_table(ctx.library)[1]) == 1


def test_error_in_one_paper_does_not_affect_others(lib: Path) -> None:
    bad = PaperNestError(ErrorCode.LLM_OUTPUT_INVALID, "坏输出")
    ctx, _ = make(lib, {CK1: bad, CK2: {"rows": [row()]}})
    res = run_performance(ctx, sel(CK1, CK2), NullJob())
    outcomes = {p.citekey: p.outcome for p in res.papers}
    assert outcomes == {CK1: "error", CK2: "done"}
    mark = ctx.state.task_mark_get("performance", CK1)
    assert mark is not None and mark.outcome == "error"
    assert [r["citekey"] for r in read_perf_table(ctx.library)[1]] == [CK2]
    # error 的篇下次自动重试
    assert [t.reason for t in plan_performance(ctx, sel(CK1)).targets] == ["retry"]


def test_missing_text_skipped_with_reason(lib: Path) -> None:
    ctx, _ = make(lib, {CK1: {"rows": [row()]}})
    ctx.library.text_path(CK1).unlink()
    plan = plan_performance(ctx, sel(CK1))
    assert plan.targets == [] and plan.skipped[0].reason == "no_text"


def test_credentials_error_aborts_but_flushes_done(lib: Path) -> None:
    deny = PaperNestError(ErrorCode.CREDENTIALS_INVALID, "密钥无效")
    ctx, _ = make(lib, {CK1: {"rows": [row()]}, CK2: deny})
    with pytest.raises(PaperNestError):
        run_performance(ctx, sel(CK1, CK2), NullJob())
    assert [r["citekey"] for r in read_perf_table(ctx.library)[1]] == [CK1]


# ---- plan / 截断 / CSV 编码 ----


def test_plan_does_not_call_llm_and_respects_limit(lib: Path) -> None:
    ctx, llm = make(lib, {})
    plan = plan_performance(ctx, PerfParams(selection=sel(CK1, CK2, CK3).selection, limit=2))
    assert len(plan.targets) == 2 and plan.over_limit == 1 and plan.estimated_calls == 2
    assert llm.users == []
    assert PerfParams().limit == 20


def test_user_message_carries_truncation_notice(lib: Path) -> None:
    ctx, llm = make(lib, {CK1: {"rows": []}})
    ctx.library.config.llm.max_fulltext_chars = 60
    assert plan_performance(ctx, sel(CK1)).targets[0].truncated
    run_performance(ctx, sel(CK1), NullJob())
    assert "提供前 60 字符" in llm.users[0]


def test_non_utf8_csv_reports_note_invalid(lib: Path) -> None:
    (lib / "data" / "performance.csv").write_bytes(
        ",".join(perf.PERFORMANCE_COLUMNS).encode() + b"\n" + CK1.encode() + b",\xff\xfe\n"
    )
    ctx, _ = make(lib, {CK1: {"rows": [row()]}})
    with pytest.raises(PaperNestError) as ei:
        read_perf_table(ctx.library)
    assert ei.value.code == ErrorCode.NOTE_INVALID
    assert "performance.csv" in ei.value.message and "byte_offset" in ei.value.details
    with pytest.raises(PaperNestError):
        run_performance(ctx, PerfParams(selection=sel(CK1).selection, force=True), NullJob())


# ---- 查询 ----


def test_query_filters(lib: Path) -> None:
    ctx, _ = make(
        lib,
        {
            CK1: {
                "rows": [row(), row(test_type="device", reaction="PEMWE", cell_voltage_V="1.8 V")]
            },
            CK2: {"rows": [row(reaction="her", electrolyte="1 M KOH", overpotential_mV=40)]},
        },
    )
    run_performance(ctx, sel(CK1, CK2), NullJob())
    q = lambda **kw: query_performance(ctx, PerfQuery(**kw))  # noqa: E731
    assert len(q()) == 3
    assert [r.row_id for r in q(citekeys=[CK1])] == [f"{CK1}#1", f"{CK1}#2"]
    assert [r.reaction for r in q(test_types=["MEA"])] == ["PEMWE"]
    assert [r.citekey for r in q(reaction="HER")] == [CK2]
    assert [r.citekey for r in q(electrolyte="koh")] == [CK2]
    assert [r.citekey for r in q(ranges={"overpotential_mV": (None, 100)})] == [CK2]
    assert len(q(ranges={"cell_voltage_V": (1.5, None)})) == 1
    assert len(q(selection=PaperSelection(citekeys=[CK2]))) == 1
    assert len(q(limit=2)) == 2
    with pytest.raises(PaperNestError) as ei:
        q(ranges={"reaction": (0, 1)})
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_gbk_csv_reports_note_invalid(lib: Path) -> None:
    (lib / "data" / "performance.csv").write_bytes("citekey,notes\n张,中文\n".encode("gbk"))
    ctx, _ = make(lib, {})
    with pytest.raises(PaperNestError) as ei:
        read_perf_table(ctx.library)
    assert ei.value.code == ErrorCode.NOTE_INVALID


def test_legacy_15_column_csv_reads_blank_and_writes_17_columns(lib: Path) -> None:
    legacy = list(perf.PERFORMANCE_COLUMNS[:15])
    (lib / "data" / "performance.csv").write_text(
        ",".join(legacy) + f"\n{CK1},{CK1}#1,MEA,OER,x,,,,,,,,,,\n", encoding="utf-8"
    )
    ctx, _ = make(lib, {CK2: {"rows": [row(sample="Ni foam", sample_role="main")]}})
    fields, rows = read_perf_table(ctx.library)
    assert fields == legacy
    assert rows[0].get("sample", "") == ""
    got = query_performance(ctx, PerfQuery(citekeys=[CK1]))
    assert got[0].sample is None and got[0].sample_role is None
    assert query_performance(ctx, PerfQuery(sample_role="main")) == []  # 空值行不满足
    run_performance(ctx, sel(CK2), NullJob())
    header = csv_bytes(lib).decode().splitlines()[0].split(",")
    assert header == list(perf.PERFORMANCE_COLUMNS) and len(header) == 17
    _, rows = read_perf_table(ctx.library)
    old = next(r for r in rows if r["citekey"] == CK1)
    assert old["sample"] == "" and old["sample_role"] == ""


def test_sample_role_filter_and_invalid_role_blanked(lib: Path) -> None:
    ctx, _ = make(
        lib,
        {
            CK1: {
                "rows": [
                    row(sample="IrO2 monolayer", sample_role="main"),
                    row(sample="commercial IrO2", sample_role="control"),
                    row(sample="mystery", sample_role="baseline"),
                ]
            }
        },
    )

    class LogJob(NullJob):
        def __init__(self) -> None:
            self.lines: list[str] = []

        def log(self, text: str) -> None:
            self.lines.append(text)

    job = LogJob()
    run_performance(ctx, sel(CK1), job)
    assert any("sample_role" in ln and "baseline" in ln for ln in job.lines)
    q = lambda **kw: query_performance(ctx, PerfQuery(**kw))  # noqa: E731
    assert [r.sample for r in q(sample_role="main")] == ["IrO2 monolayer"]
    assert [r.sample for r in q(sample_role="control")] == ["commercial IrO2"]
    assert len(q()) == 3
    blank = [r for r in q() if r.sample == "mystery"][0]
    assert blank.sample_role is None
    assert csv_bytes(lib).decode().splitlines()[0].endswith(",sample,sample_role")


def test_p05_prompt_requires_sample_columns_and_loading_rule() -> None:
    text = P.render_system()
    assert '"sample"' in text and '"sample_role"' in text and "control" in text
    assert "溶出量" in text
