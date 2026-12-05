"""P05：从论文全文抽取带完整测试条件的性能数据行（规格 07 第 5 节，LEGACY_MAP P05）。

不依赖库内任何模块（仅标准库与 pydantic）；提示词与课题背景、词表无关。
形态同 `ingest_extract`：`PROMPT_VERSION`、`render_system`、`render_user`、返回模型。

审读提示：system 文字里每条约束后面的"为什么"写在注释里，不进提示词；
改提示词文字必须递增 `PROMPT_VERSION`（它是续跑标记 `task_marks.input_hash` 的一部分）。
"""

from __future__ import annotations

import math
import re
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

# prompt 文字改动必须递增：它进入 task_marks 的输入哈希，递增后已处理的论文会被判为"输入已变"
PROMPT_VERSION = "performance_extract/2"

TestType = Literal["half-cell", "MEA", "full-cell", "unknown"]

# 数值列：空单元格 = null（DATA_MODEL 第 6 节）
NUMERIC_COLUMNS: tuple[str, ...] = (
    "temperature_C",
    "catalyst_loading_mg_cm2",
    "current_density_ref_mA_cm2",
    "overpotential_mV",
    "cell_voltage_V",
    "tafel_slope_mV_dec",
    "stability_duration_h",
)
# 自由文本列：缺失一律空串，不用 None，避免 CSV 里 None 与空串混用（旧系统的毛病）
TEXT_COLUMNS: tuple[str, ...] = (
    "degradation_rate",
    "other_metrics",
    "source_location",
    "sample",
)
SAMPLE_ROLES: tuple[str, ...] = ("main", "control")
# reaction / electrolyte 缺失填 "unknown"（LEGACY_MAP 第 157 行）
UNKNOWN_COLUMNS: tuple[str, ...] = ("reaction", "electrolyte")


def render_system() -> str:
    """system 提示词。不含任何库内数据：性能抽取与课题背景、词表无关。"""
    # 每条约束为什么要有：
    # - "每组独立测试条件一行"：下游按条件筛选与比较，混行就无法绑定数值与条件。
    # - "严禁编造"：这些数字会直接进入对比表与综述，编造比漏抽的代价大得多。
    # - "器件级填 MEA"：旧版同时存在 device 与 MEA，查询时要查两次；统一为 MEA。
    # - "sample 与 sample_role"：同一篇里主催化剂与对照（商业样品、文献值）的数值混在一起，
    #   事后看不出哪行是本文的成果（第六段实测 78 行里约 30 行是对照）。
    # - "载量只填明确给出的催化剂载量"：实测 Ir 溶出量的 "10" 被填进载量列。
    # - "文字范围"：不在这里假设文字不全；是否被截断由 user 消息如实告知。
    return """你是电化学与材料领域的数据抽取助手。用户会给你一篇学术论文的全文文字，\
请从中抽取"带完整测试条件的性能数据行"。

# 输出格式
1. 只输出一个 JSON 对象，形如 {"rows": [ ... ]}。不要任何解释，不要 Markdown 代码围栏，\
JSON 之外不要有任何字符。
2. 论文里没有可提取的性能数据（例如纯综述、纯计算且没有性能指标），\
或提供的文字里没有，就返回 {"rows": []}。不要为了凑数硬写。

# 什么算一行
- 每一组独立的测试条件算一行。同一催化剂在不同电解液、不同温度、不同载量、不同器件构型下的结果，\
各占一行；不同催化剂各占各的行。不要把不同条件下的数值合并进同一行，\
也不要把 A 条件的过电位和 B 条件的稳定性写在一起。
- 一行里的数值必须出自同一组测试条件。同一组条件下既有活性又有稳定性数据，写在同一行。
- 正文里明确给出数值或可从表格直接读出数值的才抽；只在图上、没有写出数值的，不要估读。

# 严禁编造
- 只抽取文字里明确出现的数值，不做推算、不用常识补全；\
唯一允许的换算是把稳定性时长的天或分钟换成小时。
- 没有把握的字段：数值填 null，文本填空串，test_type、reaction、electrolyte 填 "unknown"。\
宁可漏抽，也不要猜。
- 文字里没提到温度就填 null，不要假设室温。
- 不要把文献对比表里"别人的工作"的数据当作本文的结果；除非该行明确是本文的对照样品。

# 字段（每行都必须包含全部字段，字段名与下列完全一致）
- "test_type"：只能取 "half-cell"（三电极半电池）、"MEA"（膜电极或任何器件级测试，\
如电解槽、燃料电池的单电池测试）、"full-cell"（非 MEA 形式的整电池）、"unknown"。\
器件级测试一律填 "MEA"，不要写 "device"。拿不准填 "unknown"。
- "reaction"：OER、HER、ORR、PEMWE、AEMWE、PEMFC 等反应或器件类型的缩写；文中没有就填 "unknown"。
- "electrolyte"：电解液（含浓度，如 "0.5 M H2SO4"）或膜类型；文中没有就填 "unknown"。
- "temperature_C"：测试温度，单位摄氏度，数字或 null。
- "catalyst_loading_mg_cm2"：催化剂载量，单位 mg/cm2，数字或 null。\
只填原文明确给出的催化剂载量；溶出量、质量活性、负载百分比（wt%）等不是载量，不要填这一列。
- "current_density_ref_mA_cm2"：过电位或电压所对应的电流密度基准，单位 mA/cm2，数字或 null。
- "overpotential_mV"：在上述电流密度下的过电位，单位 mV，数字或 null。
- "cell_voltage_V"：槽电压或电池电压，单位 V，常见于 MEA，数字或 null。
- "tafel_slope_mV_dec"：Tafel 斜率，单位 mV/dec，数字或 null。
- "stability_duration_h"：稳定性测试时长，单位小时，数字或 null；原文是天或分钟时换算为小时。
- "degradation_rate"：衰减率，字符串，保留原文的单位与描述\
（如 "1.0 mV/h"、"stable operation"），没有就填空串。
- "other_metrics"：不属于以上字段的指标，如法拉第效率、TOF、质量活性、比活性，\
带单位原样写成一个字符串，没有就填空串。
- "source_location"：数据出处，如 "Figure 3a"、"Table 1"，没有就填空串。
- "sample"：该行对应的样品名，原样照抄论文里的写法（如 "IrO2 monolayer"、"commercial IrO2"），\
每行都必须写，不要翻译或改写。
- "sample_role"：每行都必须写，只能取 "main" 或 "control"。\
"main" = 本文提出的主催化剂或其变体；\
"control" = 对照样品、基准样品、商业样品或文献里别人报道的值。拿不准时填 "control"。

# 数值字段的写法
数值字段只写一个纯数字（如 80、1.5、0.002），不要写单位、"~"、">"、范围（"10-20"）或多个数字。\
原文是范围或带不等号的数值，数值字段填 null，\
把原文写进 "other_metrics"（如 "overpotential 10-20 mV"）。
"""


def render_user(text: str, total_chars: int) -> str:
    """user 消息。`text` 是已截断的全文；`total_chars` 是截断前的原长。

    截断情况如实告知：被截断时要让模型知道后面没提供，不要据此推测缺失部分的数据。
    """
    if total_chars > len(text):
        head = (
            f"以下是论文的全文文字（共 {total_chars} 字符，提供前 {len(text)} 字符，"
            "其余未提供；未提供部分里的数据不要推测，也不要补全）。\n\n"
        )
    else:
        head = f"以下是论文的全文文字（共 {total_chars} 字符，已全部提供）。\n\n"
    return head + text


# ---- 返回模型 ----

# 数字：正负号、小数、科学计数法、千分位逗号；U+2212 负号先统一成 "-"
_NUM = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:e[-+]?\d+)?"
# 近似记号只在开头剥掉；">"、"<" 这类不等号不剥（有界值不是确切数值，进 other_metrics）
_APPROX_RE = re.compile(r"^\s*(?:[~≈∼]|approx\.?|about|ca\.?)\s*", re.IGNORECASE)
# 面积单位 cm-2 的各种写法：cm-2、cm^-2、cm2、cm²
_CM2 = r"cm\s*\^?\s*(?:-\s*)?[2²]"
# 各数值列自己的单位写法（忽略大小写，允许空格、"·"、"/"、"^"）。
# 按列白名单而不是通用剥单位：单位错配（overpotential 写成 "0.35 V"、时长写成 "3 days"）
# 剥掉后数值量级就错了，必须置 null 并保留原文，不跨列换算。
_UNIT_RE: dict[str, str] = {
    "temperature_C": r"(?:°\s*C|℃|oC|C)",
    "catalyst_loading_mg_cm2": rf"mg\s*[·/]?\s*{_CM2}",
    "current_density_ref_mA_cm2": rf"mA\s*[·/]?\s*{_CM2}",
    "overpotential_mV": r"mV",
    "cell_voltage_V": r"V",
    "tafel_slope_mV_dec": r"mV\s*[·/]?\s*dec(?:ade)?(?:\s*\^?\s*(?:-\s*)?1)?",
    "stability_duration_h": r"h(?:ours?|rs?)?",
}
_VALUE_RES = {
    col: re.compile(rf"({_NUM})\s*(?:{unit})?", re.IGNORECASE) for col, unit in _UNIT_RE.items()
}
# 这些字面值表示"没有"，不值得写进 other_metrics
_MISSING_TOKENS = frozenset(
    {"", "n/a", "na", "none", "null", "nan", "unknown", "-", "--", "—", "not reported", "nr"}
)
_VALID_TEST_TYPES = {t.casefold(): t for t in get_args(TestType)}
# device 停用并入 MEA（LEGACY_MAP）
_TEST_TYPE_ALIASES = {"device": "MEA"}


def _norm_test_type(v: Any) -> str:
    """大小写、首尾空白、空格/下划线归一；不在词表里的一律 unknown。"""
    if not isinstance(v, str):
        return "unknown"
    key = re.sub(r"[\s_]+", "-", v.strip()).casefold()
    if key in _TEST_TYPE_ALIASES:
        return _TEST_TYPE_ALIASES[key]
    return _VALID_TEST_TYPES.get(key, "unknown")


def _to_number(col: str, v: Any) -> tuple[float | None, str | None]:
    """返回 (数值, 需要保留的原文)。

    - None / 空串 / "N/A" 一类：(None, None)，没有信息可保留。
    - 数字（非 bool、有限）：直接用。
    - 字符串：去掉开头的近似记号和本列自己的单位后，剩下的必须恰好是一个数字。
    - 其余（单位错配、范围、不等号、多个数字、无数字、bool、nan）：(None, 原文)，
      由调用方写进 other_metrics。
    """
    if v is None:
        return None, None
    if isinstance(v, bool):
        return None, str(v)
    if isinstance(v, int | float):
        f = float(v)
        return (f, None) if math.isfinite(f) else (None, str(v))
    if isinstance(v, str):
        raw = v.strip()
        if raw.casefold() in _MISSING_TOKENS:
            return None, None
        body = _APPROX_RE.sub("", raw.replace("−", "-"))
        m = _VALUE_RES[col].fullmatch(body.strip())
        if m and m.group(1) and any(ch.isdigit() for ch in m.group(1)):
            try:
                f = float(m.group(1).replace(",", ""))
            except ValueError:
                return None, raw
            if math.isfinite(f):
                return f, None
        return None, raw
    return None, str(v)


def _to_text(v: Any) -> str:
    if v is None:
        return ""
    return v.strip() if isinstance(v, str) else str(v).strip()


class PerfRowOut(BaseModel):
    """一行性能数据。字段与 `core.models.PerformanceRow` 对应（少 citekey、row_id，由服务层补）。

    `mode="before"` 尽量吞掉常见的形态偏差，省掉一轮修正；真正无法修复的（不是对象）才报错。
    """

    model_config = ConfigDict(extra="ignore")  # 模型多给的字段无害，丢弃

    test_type: TestType = "unknown"
    reaction: str = "unknown"
    electrolyte: str = "unknown"
    temperature_C: float | None = None
    catalyst_loading_mg_cm2: float | None = None
    current_density_ref_mA_cm2: float | None = None
    overpotential_mV: float | None = None
    cell_voltage_V: float | None = None
    tafel_slope_mV_dec: float | None = None
    stability_duration_h: float | None = None
    degradation_rate: str = ""
    other_metrics: str = ""
    source_location: str = ""
    sample: str = ""
    sample_role: str = ""
    # 模型给出 main/control 以外的值时，原值留在这里供服务层写 job_log；不进 CSV
    sample_role_raw: str = Field(default="", exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out: dict[str, Any] = dict(data)
        out["test_type"] = _norm_test_type(out.get("test_type"))
        # 取不出数字的原文不能丢：以"列名=原文"追加到 other_metrics，用 "; " 分隔
        leftovers: list[str] = []
        for col in NUMERIC_COLUMNS:
            num, kept = _to_number(col, out.get(col))
            out[col] = num
            if kept is not None:
                leftovers.append(f"{col}={kept}")
        for col in TEXT_COLUMNS:
            out[col] = _to_text(out.get(col))
        for col in UNKNOWN_COLUMNS:
            out[col] = _to_text(out.get(col)) or "unknown"
        role = _to_text(out.get("sample_role"))
        if role.casefold() in SAMPLE_ROLES:
            out["sample_role"] = role.casefold()
        else:
            out["sample_role"] = ""
            out["sample_role_raw"] = role
        if leftovers:
            out["other_metrics"] = "; ".join(
                part for part in (out["other_metrics"], *leftovers) if part
            )
        return out


class PerfExtraction(BaseModel):
    """P05 返回模型：`{"rows": [...]}`。"""

    model_config = ConfigDict(extra="ignore")

    rows: list[PerfRowOut] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _wrap(cls, data: Any) -> Any:
        # 模型有时直接给数组，或在无数据时给 null
        if data is None:
            return {"rows": []}
        if isinstance(data, list):
            return {"rows": data}
        if isinstance(data, dict) and data.get("rows") is None:
            return {**data, "rows": []}
        return data
