"""只有题录的条目在界面上用到的纯函数（规格 10e 第 8 节）：不 import PySide6。

题录文件的识别、导入计划的计数与文字、任务结果的一句话摘要、"已挂到 <标题>"的取数。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from papernest.core.errors import PaperNestError
from papernest.services.context import ServiceContext
from papernest.services.ingest_meta import CONFIRM_THRESHOLD, MetaIngestReport, MetaPlan
from papernest.services.ingest_plan import IngestReport
from papernest.services.ingest_web import IngestUrlReport
from papernest.services.refparse import parse_refs

REF_SUFFIXES = (".ris", ".bib")
SNIFF_BYTES = 64 * 1024
REF_FILTER = "题录 (*.ris *.bib *.txt);;所有文件 (*)"
LLM_CONFIRM_THRESHOLD = CONFIRM_THRESHOLD


def is_refs_file(path: Path) -> bool:
    """`.ris`/`.bib` 直接算；`.txt` 看内容能不能判成 RIS 或 BibTeX。读文件，须在工作线程里调。"""
    suffix = path.suffix.lower()
    if suffix in REF_SUFFIXES:
        return True
    if suffix != ".txt":
        return False
    try:
        with path.open("rb") as f:
            head = f.read(SNIFF_BYTES)
        result = parse_refs(head, path.name)
    except (OSError, PaperNestError):
        return False
    return bool(result.records)


def classify_drop(files: list[Path]) -> tuple[list[Path], list[Path]]:
    """拖入的文件 → (题录文件, 其他文件)。"""
    refs: list[Path] = []
    others: list[Path] = []
    for f in files:
        (refs if is_refs_file(f) else others).append(f)
    return refs, others


# ---- 导入计划 ----


@dataclass(frozen=True)
class PlanCounts:
    total: int
    new: int
    duplicate: int
    invalid: int

    @property
    def text(self) -> str:
        return f"共 {self.total} 条，新 {self.new}，已在库 {self.duplicate}，无效 {self.invalid}"


def plan_counts(plan: MetaPlan) -> PlanCounts:
    n = {"new": 0, "duplicate": 0, "invalid": 0}
    for it in plan.items:
        n[it.verdict] += 1
    # 解析失败的条目不在 items 里，算进"无效"
    return PlanCounts(
        total=len(plan.items) + len(plan.parse_errors),
        new=n["new"],
        duplicate=n["duplicate"],
        invalid=n["invalid"] + len(plan.parse_errors),
    )


VERDICT_TEXT = {"new": "新", "duplicate": "已在库", "invalid": "无效"}


def verdict_text(verdict: str, match: str | None, reason: str | None) -> str:
    head = VERDICT_TEXT.get(verdict, verdict)
    if verdict == "duplicate" and match:
        head = f"已在库（{match}）"
    return f"{head}：{reason}" if reason else head


def llm_calls(plan: MetaPlan, selected: set[str], write_notes: bool) -> int:
    """勾选的新条目里会调 P12 的次数。"""
    if not write_notes:
        return 0
    return sum(1 for it in plan.items if it.key in selected and it.verdict == "new")


def notes_label(plan: MetaPlan, selected: set[str]) -> str:
    return f"按摘要写简版笔记（约 {llm_calls(plan, selected, True)} 次 LLM）"


# ---- 任务结果的一句话摘要 ----


def _ingest_report(result: dict[str, Any]) -> IngestReport | None:
    try:
        return IngestReport.model_validate(result)
    except ValidationError:
        return None


def result_summary(kind: str, result: dict[str, Any] | None) -> str:
    """任务对话框结果上方的一句话；认不出的结构返回空串（仍显示原始 JSON）。"""
    if not result:
        return ""
    try:
        if kind == "ingest_meta":
            m = MetaIngestReport.model_validate(result)
            return (
                f"新建 {len(m.created)}、重复 {len(m.duplicates)}、"
                f"待审核 {len(m.reviews)}、失败 {len(m.failed) + len(m.invalid)}"
            )
        if kind == "ingest":
            r = IngestReport.model_validate(result)
            parts = [f"入库 {len(r.ingested)}"]
            if r.attached:
                parts.append(f"已挂到已有条目 {len(r.attached)}")
            parts += [
                f"重复 {len(r.duplicates)}",
                f"待审核 {len(r.review)}",
                f"出错 {len(r.errors)}",
            ]
            return "、".join(parts)
        if kind == "ingest_url":
            u = IngestUrlReport.model_validate(result)
            count = {o: sum(1 for x in u.results if x.outcome == o) for o in _URL_ORDER}
            return "、".join(
                f"{label} {count[o]}"
                for o, label in _URL_ORDER.items()
                if count[o] or o == "ingested"
            )
    except ValidationError:
        return ""
    return ""


_URL_ORDER = {
    "ingested": "入库",
    "attached": "已挂到已有条目",
    "duplicate": "重复",
    "review": "待审核",
    "wanted": "加入待下载",
    "error": "出错",
}


def attached_citekeys(kind: str, result: dict[str, Any] | None) -> list[str]:
    """入库结果里被挂回已有条目的 citekey（去重、保序）。"""
    if not result:
        return []
    out: list[str] = []
    if kind == "ingest":
        r = _ingest_report(result)
        out = [a.citekey for a in r.attached] if r else []
    elif kind == "ingest_url":
        try:
            u = IngestUrlReport.model_validate(result)
        except ValidationError:
            return []
        out = [x.citekey for x in u.results if x.outcome == "attached" and x.citekey]
    return list(dict.fromkeys(out))


def attached_titles(ctx: ServiceContext, citekeys: list[str]) -> list[tuple[str, str]]:
    """(citekey, 标题)；条目已不在库里时标题退回 citekey。读索引，须在工作线程里调。"""
    out: list[tuple[str, str]] = []
    for ck in citekeys:
        row = ctx.index.get(ck)
        out.append((ck, row.title if row is not None else ck))
    return out


def attached_text(title: str) -> str:
    return f"已挂到 {title}"
