"""任务对话框结果区的取数（纯函数，不 import PySide6）。

任务结果（`JobRecord.result`）按种类转成"分组 + 行"：`ingest_meta` 有专门的分组（新建、重复、
待审核、失败、无效）；其他种类把 dict 转成"键：值"的缩进行，不给用户看花括号和引号。
原始 JSON 只放在默认折叠的"详细"里。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from papernest.services.ingest_meta import MetaIngestReport

# 每组最多列多少行，其余折成"……另 N 条"
GROUP_LIMIT = 50
# 通用渲染最多多少行
PLAIN_LIMIT = 200


@dataclass(frozen=True)
class ResultLine:
    text: str
    sub: str = ""  # 跟在后面的弱字：citekey、原因
    citekey: str | None = None  # 非空时可点，跳到文献页那一篇
    indent: int = 0


@dataclass(frozen=True)
class ResultGroup:
    title: str
    tone: str  # ok / info / warn / danger / plain，对应色块颜色
    lines: list[ResultLine] = field(default_factory=list)
    count: int | None = None  # 非空时组名后写"N 条"


# ---- 通用："键：值"的缩进行 ----

# 常见键的中文名；认不出的键原样显示
KEY_LABELS: dict[str, str] = {
    "ingested": "入库",
    "created": "新建",
    "attached": "已挂到已有条目",
    "duplicates": "重复",
    "duplicate": "重复",
    "review": "待审核",
    "reviews": "待审核",
    "skipped": "跳过",
    "errors": "出错",
    "failed": "失败",
    "invalid": "无效",
    "warnings": "提示",
    "si_bound": "绑定的 SI",
    "si": "SI",
    "llm_calls": "LLM 调用次数",
    "llm_repair_rounds": "LLM 修正轮数",
    "results": "结果",
    "citekey": "citekey",
    "citekeys": "citekey",
    "title": "标题",
    "source": "来源",
    "path": "路径",
    "reason": "原因",
    "message": "说明",
    "detail": "详情",
    "code": "错误码",
    "outcome": "结果",
    "status": "状态",
    "count": "数量",
    "total": "总数",
    "url": "网址",
    "doi": "DOI",
    "match": "命中",
    "layer": "查重依据",
    "note_basis": "笔记依据",
    "run_id": "运行",
    "field": "领域",
    "mode": "模式",
    "new": "新候选",
    "plan_id": "计划",
    "selected": "所选",
    "write_notes": "按摘要写简版笔记",
    "key": "条目",
    "item_id": "审核条目",
    "output": "输出",
    "output_path": "输出文件",
    "pages": "页数",
}


def key_label(key: str) -> str:
    return KEY_LABELS.get(key, key)


def scalar_text(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "是" if v else "否"
    return str(v)


def _is_scalar(v: Any) -> bool:
    return v is None or isinstance(v, str | int | float | bool)


def _short(v: Any) -> str:
    """一个列表元素是小 dict 时，挑最能认出它的字段写成一行。"""
    if isinstance(v, dict):
        for k in ("title", "citekey", "source", "path", "key", "message", "id"):
            if v.get(k):
                return str(v[k])
    return scalar_text(v) if _is_scalar(v) else ""


def plain_lines(value: Any, indent: int = 0) -> list[ResultLine]:
    """dict/list 转成缩进行；标量直接一行。空列表写"无"，空 dict 跳过。"""
    out: list[ResultLine] = []
    if isinstance(value, dict):
        for k, v in value.items():
            name = key_label(str(k))
            if _is_scalar(v):
                out.append(ResultLine(f"{name}：{scalar_text(v)}", indent=indent))
            elif isinstance(v, list):
                if not v:
                    out.append(ResultLine(f"{name}：无", indent=indent))
                elif all(_is_scalar(x) for x in v):
                    out.append(
                        ResultLine(f"{name}：{'、'.join(scalar_text(x) for x in v)}", indent=indent)
                    )
                else:
                    out.append(ResultLine(f"{name}（{len(v)} 项）", indent=indent))
                    out += _list_lines(v, indent + 1)
            elif isinstance(v, dict):
                if not v:
                    continue
                out.append(ResultLine(f"{name}：", indent=indent))
                out += plain_lines(v, indent + 1)
            else:
                out.append(ResultLine(f"{name}：{v}", indent=indent))
    elif isinstance(value, list):
        out += _list_lines(value, indent)
    else:
        out.append(ResultLine(scalar_text(value), indent=indent))
    return out


def _list_lines(items: list[Any], indent: int) -> list[ResultLine]:
    out: list[ResultLine] = []
    for x in items:
        if isinstance(x, dict):
            head = _short(x)
            rest = {k: v for k, v in x.items() if not (head and str(v) == head)}
            out.append(ResultLine(f"· {head}" if head else "·", indent=indent))
            out += plain_lines(rest, indent + 1)
        elif isinstance(x, list):
            out += _list_lines(x, indent + 1)
        else:
            out.append(ResultLine(f"· {scalar_text(x)}", indent=indent))
    return out


def plain_text(value: Any) -> str:
    """参数区用的纯文本（两格缩进）。"""
    lines = plain_lines(value)
    return "\n".join("  " * ln.indent + ln.text for ln in lines) or "（无）"


def _cap(lines: list[ResultLine], limit: int) -> list[ResultLine]:
    if len(lines) <= limit:
        return lines
    return [*lines[:limit], ResultLine(f"……另 {len(lines) - limit} 条")]


# ---- ingest_meta ----

LAYER_TEXT = {
    "doi": "DOI 相同",
    "url": "网址相同",
    "title": "标题相同",
    "batch": "本批内重复",
}
REVIEW_REASON_TEXT = {
    "doi_mismatch": "DOI 与查到的记录对不上",
    "suspect_duplicate": "疑似重复",
    "resumed": "上次已建的审核",
}
BASIS_TEXT = {"abstract": "仅据摘要", "metadata": "只有题录"}


def item_label(key: str) -> str:
    """计划条目键（file:3、doi:10.x/y、hit:<run>:<k>）转成能认的说法。"""
    kind, _, rest = key.partition(":")
    if kind == "file" and rest.isdigit():
        return f"文件第 {rest} 条"
    if kind == "doi" and rest:
        return rest
    if kind == "hit" and rest:
        return f"查新候选 {rest.partition(':')[2] or rest}"
    return key


def meta_groups(rep: MetaIngestReport) -> list[ResultGroup]:
    groups: list[ResultGroup] = []
    if rep.created:
        lines: list[ResultLine] = []
        for c in rep.created:
            basis = BASIS_TEXT.get(c.note_basis, "")
            sub = f"{c.citekey} · {basis}" if basis else c.citekey
            lines.append(ResultLine(c.title or c.citekey, sub, citekey=c.citekey))
            lines += [ResultLine(f"提示：{w}", indent=1) for w in c.warnings]
        groups.append(ResultGroup("新建", "ok", _cap(lines, GROUP_LIMIT), len(rep.created)))
    if rep.duplicates:
        lines = []
        for d in rep.duplicates:
            why = d.detail or LAYER_TEXT.get(d.layer, d.layer)
            sub = f"已在库 {d.match} · {why}" if d.match else why
            lines.append(ResultLine(d.title or item_label(d.key), sub, citekey=d.match))
        groups.append(ResultGroup("重复", "plain", _cap(lines, GROUP_LIMIT), len(rep.duplicates)))
    if rep.reviews:
        lines = [
            ResultLine(item_label(r.key), REVIEW_REASON_TEXT.get(r.reason, r.reason))
            for r in rep.reviews
        ]
        lines.append(ResultLine("到收件的“待审核”里逐条决定。"))
        groups.append(ResultGroup("待审核", "warn", _cap(lines, GROUP_LIMIT), len(rep.reviews)))
    for title, tone, items in (("失败", "danger", rep.failed), ("无效", "danger", rep.invalid)):
        if items:
            lines = [ResultLine(item_label(f.key), f.reason) for f in items]
            groups.append(ResultGroup(title, tone, _cap(lines, GROUP_LIMIT), len(items)))
    tail = [ResultLine(w) for w in rep.warnings]
    if rep.llm_calls:
        tail.append(ResultLine(f"调用 LLM {rep.llm_calls} 次"))
    if tail:
        groups.append(ResultGroup("其他", "info", tail))
    if not groups:
        groups.append(ResultGroup("结果", "plain", [ResultLine("没有处理任何条目")]))
    return groups


# ---- 入口 ----


def result_groups(kind: str, result: dict[str, Any] | None) -> list[ResultGroup]:
    """任务结果 → 分组；没有结果返回空列表。"""
    if not result:
        return []
    if kind == "ingest_meta":
        try:
            return meta_groups(MetaIngestReport.model_validate(result))
        except ValidationError:
            pass
    return [ResultGroup("结果", "plain", _cap(plain_lines(result), PLAIN_LIMIT))]


def error_group(error: dict[str, Any]) -> ResultGroup:
    msg = error.get("message") or "任务出错"
    lines = [ResultLine(str(msg))]
    rest = {k: v for k, v in error.items() if k != "message" and v not in (None, "", {}, [])}
    lines += plain_lines(rest)
    return ResultGroup("错误", "danger", _cap(lines, PLAIN_LIMIT))


def raw_json(job_result: Any, error: Any) -> str:
    """ "详细"里的原始 JSON（结果与错误）。"""
    data: dict[str, Any] = {}
    if error:
        data["error"] = error
    if job_result is not None:
        data["result"] = job_result
    return json.dumps(data, ensure_ascii=False, indent=2)
