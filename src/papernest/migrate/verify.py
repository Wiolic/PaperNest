"""迁移校验（规格 03 第 9 节）：只读对比旧库与新库。

doctor 在 services 层，而 migrate 只能依赖 core，所以 doctor 的三项相关检查
（note_invalid、missing_main_file、si_mismatch）在这里用 core 的接口等价地做一遍。
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from papernest.core.errors import PaperNestError
from papernest.core.index import Index
from papernest.core.library import Library
from papernest.core.models import normalize_doi
from papernest.core.note_io import read_note
from papernest.migrate.legacy import (
    SNAPSHOT_FILE,
    _Sink,
    lower_ext,
    map_paper_fields,
    sha256_file,
    snapshot_tree,
)
from papernest.migrate.legacy_parse import (
    LegacyParseError,
    parse_legacy_note,
)

_MAX_DETAIL = 10


class Check(BaseModel):
    name: str
    ok: bool
    detail: str = ""


class VerifyReport(BaseModel):
    ok: bool
    checks: list[Check]


def _fmt(items: list[str]) -> str:
    more = f"……等共 {len(items)} 项" if len(items) > _MAX_DETAIL else ""
    return "；".join(items[:_MAX_DETAIL]) + more


def _csv_rows(path: Path) -> list[list[str]] | None:
    if not path.is_file():
        return None
    text = path.read_bytes().decode("utf-8-sig")
    return [r for r in csv.reader(io.StringIO(text, newline="")) if r]


def verify(old: Path, new: Path) -> VerifyReport:
    old, new = Path(old), Path(new)
    checks: list[Check] = []

    def add(name: str, problems: list[str], ok_detail: str = "") -> None:
        checks.append(
            Check(name=name, ok=not problems, detail=_fmt(problems) if problems else ok_detail)
        )

    lib = Library.open(new)
    cfg = lib.config.note.sections

    # 旧笔记
    old_notes: dict[str, tuple[dict[str, object], str]] = {}
    parse_problems: list[str] = []
    for p in sorted((old / "notes").glob("*.md")):
        if p.name.startswith("."):
            continue
        try:
            ln = parse_legacy_note(p.read_bytes().decode("utf-8-sig"))
        except (LegacyParseError, UnicodeDecodeError) as e:
            parse_problems.append(f"{p.stem}：旧笔记无法解析（{e}）")
            continue
        sink = _Sink(p.stem)
        fields = map_paper_fields(ln, p.stem, datetime.fromtimestamp(p.stat().st_mtime), sink)
        old_notes[p.stem] = (dict(fields), ln.body.strip())
    add("old_notes_parse", parse_problems)

    # 1. citekey 集合
    old_keys = {p.stem for p in (old / "notes").glob("*.md") if not p.name.startswith(".")}
    new_keys = set(lib.list_citekeys())
    problems: list[str] = []
    if old_keys - new_keys:
        problems.append(f"仅旧库有：{sorted(old_keys - new_keys)}")
    if new_keys - old_keys:
        problems.append(f"仅新库有：{sorted(new_keys - old_keys)}")
    add("citekeys_equal", problems, f"{len(new_keys)} 篇")

    # 2. papers 文件数与 sha256
    old_papers = (
        {lower_ext(p.name): p for p in sorted((old / "papers").glob("*")) if p.is_file()}
        if (old / "papers").is_dir()
        else {}
    )
    new_papers = {p.name: p for p in lib.papers_dir.iterdir() if p.is_file()}
    problems = []
    if len(old_papers) != len(new_papers):
        problems.append(f"文件数不同：旧 {len(old_papers)}，新 {len(new_papers)}")
    for name, op in old_papers.items():
        np_ = new_papers.get(name)
        if np_ is None:
            problems.append(f"新库缺少 {name}")
        elif sha256_file(op) != sha256_file(np_):
            problems.append(f"{name} 的 sha256 不同")
    add("papers_sha256", problems, f"{len(new_papers)} 个文件")

    # 3、4、5. 笔记可读、正文相等、字段相等
    unreadable: list[str] = []
    body_diff: list[str] = []
    field_diff: list[str] = []
    for ck in sorted(new_keys & old_keys):
        try:
            note = read_note(lib.note_path(ck), cfg)
        except PaperNestError as e:
            unreadable.append(f"{ck}：{e.message}")
            continue
        if ck not in old_notes:
            continue
        fields, old_body = old_notes[ck]
        if note.body_markdown().strip() != old_body:
            body_diff.append(ck)
        p = note.paper
        got = {
            "title": p.title,
            "year": p.year,
            "doi": p.doi,
            "journal": p.journal,
            "tags": p.tags,
            "keywords": p.keywords,
            "si_files": p.si_files,
        }
        for k, v in got.items():
            exp = fields[k]
            if k == "title":
                exp = " ".join(str(exp).split())
            if k == "doi":
                exp = normalize_doi(str(exp)) if exp else None
            if v != exp:
                field_diff.append(f"{ck}.{k}")
    add("notes_readable", unreadable, f"{len(new_keys)} 篇均可读入并通过校验")
    add("bodies_equal", body_diff, "正文逐篇相等")
    add("fields_equal", field_diff, "title/year/doi/journal/tags/keywords/si_files 相等")

    # 6. text 文件数
    old_text = (
        len(list((old / "extracted-text").glob("*.txt")))
        if (old / "extracted-text").is_dir()
        else 0
    )
    new_text = len(list((lib.root / "text").glob("*.txt")))
    add(
        "text_count",
        [f"旧 {old_text}，新 {new_text}"] if old_text != new_text else [],
        f"{new_text} 个",
    )

    # 7. performance.csv
    problems = []
    try:
        orows = _csv_rows(old / "data" / "performance.csv")
        nrows = _csv_rows(lib.root / "data" / "performance.csv") or []
        if orows is not None:
            if orows[:1] != nrows[:1]:
                problems.append("表头不同")
            if len(orows) != len(nrows):
                problems.append(f"行数不同：旧 {len(orows) - 1}，新 {len(nrows) - 1}")
    except (UnicodeDecodeError, csv.Error) as e:
        problems.append(f"无法读取：{e}")
    add("performance_rows", problems, "表头与行数相等")

    # 8. 索引
    idx = Index(lib)
    try:
        rep = idx.rebuild()
        errs = [f"{e.citekey}：{e.error}" for e in idx.errors()]
    finally:
        idx.close()
    problems = list(errs)
    if len(rep.added) != len(new_keys):
        problems.append(f"索引条目 {len(rep.added)} ≠ 笔记 {len(new_keys)}")
    add("index_rebuild", problems, f"{len(rep.added)} 条，无解析错误")

    # 9. doctor 相关三项
    problems = [f"note_invalid：{u}" for u in unreadable]
    for ck in sorted(new_keys):
        if lib.main_file(ck) is None:
            problems.append(f"missing_main_file：{ck}")
        try:
            note = read_note(lib.note_path(ck), cfg)
        except PaperNestError:
            continue
        if sorted(note.paper.si_files) != sorted(p.name for p in lib.si_files(ck)):
            problems.append(f"si_mismatch：{ck}")
    add("doctor_equivalent", problems, "无 note_invalid / missing_main_file / si_mismatch")

    # 10. 旧库未被改动
    snap_file = lib.state_dir / SNAPSHOT_FILE
    if not snap_file.is_file():
        add("old_library_untouched", [f"找不到迁移前快照 {SNAPSHOT_FILE}"])
    else:
        before = {k: tuple(v) for k, v in json.loads(snap_file.read_text(encoding="utf-8")).items()}
        after = snapshot_tree(old)
        changed = [f"{k}（已变）" for k in before if k in after and before[k] != after[k]]
        changed += [f"{k}（已删）" for k in before if k not in after]
        changed += [f"{k}（新增）" for k in after if k not in before]
        add("old_library_untouched", sorted(changed), f"{len(after)} 个文件的大小与 mtime 未变")

    return VerifyReport(ok=all(c.ok for c in checks), checks=checks)


__all__ = ["Check", "VerifyReport", "verify"]
