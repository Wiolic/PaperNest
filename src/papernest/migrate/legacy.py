"""旧库迁移：analyze（只读分析）与 apply（写新库）。规格 03 第 4–7 节。

对旧库的所有访问都是只读（open(..., "rb")、stat）。只依赖 papernest.core。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import Library
from papernest.core.models import (
    CITEKEY_RE,
    LEGACY_PERFORMANCE_COLUMNS,
    PERFORMANCE_COLUMNS,
    LibraryConfig,
    Note,
    Paper,
    Status,
    is_valid_doi,
    normalize_doi,
)
from papernest.core.note_io import dump_note, parse_note
from papernest.core.state import LedgerOutcome, State
from papernest.core.textsim import title_similarity
from papernest.core.vocab import (
    DEFAULT_PREFIXES,
    JournalEntry,
    MethodEntry,
    PrefixEntry,
    TagEntry,
    Vocab,
    normalize_journal_name,
)
from papernest.migrate.legacy_parse import (
    _KV_RE,
    LIST_KEYS,
    LegacyNote,
    LegacyParseError,
    clean_list,
    parse_legacy_note,
    split_frontmatter,
)
from papernest.migrate.legacy_parse import normalize_newlines as lf

NEW_LIBRARY_NAME = "PaperNest 文献库"
EXCLUDE_FOLDER_NAMES = ["电镜资料"]  # LEGACY R08
SNAPSHOT_FILE = "legacy_snapshot.json"  # 放在新库 .papernest/ 下，供 --verify 比对

TYPE_MAP = {
    "计算": "computational",
    "实验": "experimental",
    "计算+实验": "combined",
    "实验+计算": "combined",
    "综述": "review",
}
LEDGER_STATUS_MAP: dict[str, tuple[LedgerOutcome, str | None]] = {
    "done": ("ingested", None),
    "skipped_duplicate": ("duplicate", None),
    "skipped_non_journal": ("skipped", "non_journal"),
    "excluded_by_user": ("excluded", None),
    "error": ("error", None),
}
# 规格 03 第 5 节"不迁移"清单
NOT_MIGRATED = [
    "notes-readable/",
    "library.bib（仅用于交叉核对）",
    "INDEX.md",
    "KEYWORDS.md",
    "exports/",
    "scripts/（词表与状态文件除外，见上）",
    "github_upload*/",
    "prompts/",
    "schema/",
    "templates/",
    "其余状态文件（.performance_state.json、.regenerate_state.json 等）",
]

_SI_RE = re.compile(r"_SI\d*\.[^.]+$", re.IGNORECASE)
_ACIE_RE = re.compile(r"^(\d{4}|unknown)-ACIE-(.+)$")
_TOPIC_REF_RE = re.compile(r"\[\[([^\]|#]+)")
_BIB_KEY_RE = re.compile(r"^@\w+\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)


# ---- 数据结构 ----


@dataclass
class Issue:
    code: str
    message: str
    citekey: str | None = None


@dataclass
class NotePlan:
    citekey: str
    note: Note
    mtime_ns: int


@dataclass
class FileCopy:
    src: Path
    dest: str  # 新库内的相对路径（posix 写法）
    kind: str  # main | si | text | topic | profile | inbox
    lf_text: bool = False  # True：按 UTF-8 文本读入并统一为 LF；否则逐字节复制
    sha256: str | None = None
    mtime_ns: int = 0


@dataclass
class LedgerImport:
    sha256: str
    original_name: str
    outcome: LedgerOutcome
    citekey: str | None
    detail: str | None


@dataclass
class MigrationPlan:
    old_root: Path
    snapshot: dict[str, tuple[int, int]] = field(default_factory=dict)
    notes: list[NotePlan] = field(default_factory=list)
    copies: list[FileCopy] = field(default_factory=list)
    performance_rows: list[list[str]] = field(default_factory=list)
    has_performance: bool = False
    performance_header: list[str] = field(default_factory=list)  # 原表头，迁移不改列
    tags: list[TagEntry] = field(default_factory=list)
    journals: list[JournalEntry] = field(default_factory=list)
    prefixes: list[PrefixEntry] = field(default_factory=list)
    methods: list[MethodEntry] = field(default_factory=list)
    watermarks: list[tuple[str, str | None, list[dict[str, Any]]]] = field(default_factory=list)
    ledger: list[LedgerImport] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    fixes: Counter[str] = field(default_factory=Counter)
    blockers: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    manual_review: list[Issue] = field(default_factory=list)
    decisions: dict[str, Any] = field(default_factory=dict)
    ledger_unmapped: Counter[str] = field(default_factory=Counter)

    @property
    def ok(self) -> bool:
        return not self.blockers


class _Sink:
    """单篇映射过程中收集警告、修正计数与阻断。"""

    def __init__(self, ck: str | None) -> None:
        self.ck = ck
        self.warnings: list[Issue] = []
        self.blockers: list[Issue] = []
        self.fixes: Counter[str] = Counter()

    def warn(self, code: str, message: str) -> None:
        self.warnings.append(Issue(code, message, self.ck))

    def block(self, code: str, message: str) -> None:
        self.blockers.append(Issue(code, message, self.ck))


# ---- 工具 ----


def snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    """目录树快照：相对路径 → (大小, mtime_ns)。只 stat，不打开文件。"""
    out: dict[str, tuple[int, int]] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def lower_ext(name: str) -> str:
    stem, ext = os.path.splitext(name)
    return stem + ext.lower()


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")


def _is_placeholder(s: str, extra: tuple[str, ...] = ("unknown", "")) -> bool:
    return s.strip().strip("\"'").lower() in extra


# ---- 字段映射（analyze 与 verify 共用） ----


def _authors(ln: LegacyNote, sink: _Sink) -> list[str]:
    full = clean_list(ln.items("authors_full"))
    if full:
        return full
    disp = re.sub(r"\bet\s+al\.?", "", ln.scalar("authors"), flags=re.IGNORECASE)
    derived = clean_list(re.split(r"[;；]", disp))
    if not derived:
        sink.warn("authors_empty", "作者为空")
    return derived


def _year(ln: LegacyNote, sink: _Sink) -> int | None:
    raw = ln.scalar("year").strip()
    if _is_placeholder(raw):
        return None
    if re.fullmatch(r"\d{4}", raw):
        return int(raw)
    sink.block("year_invalid", f"year 不是四位整数：{raw!r}")
    return None


def _doi(ln: LegacyNote, sink: _Sink) -> str | None:
    raw = ln.scalar("doi")
    out = normalize_doi(raw)
    if out is None and raw.strip():
        sink.fixes["doi_placeholder_cleared"] += 1
    if out is not None and not is_valid_doi(out):
        sink.warn("doi_invalid", f"DOI 格式可疑：{out}")
    return out


def _type(ln: LegacyNote, sink: _Sink) -> str | None:
    raw = re.sub(r"\s+", "", ln.scalar("类型").replace("＋", "+"))
    if not raw:
        return None
    mapped = TYPE_MAP.get(raw)
    if mapped is None:
        sink.warn("type_unknown", f"类型无法识别，置空：{raw!r}")
        return None
    sink.fixes["type_normalized"] += 1
    return mapped


def _characterization(ln: LegacyNote, sink: _Sink) -> tuple[list[str], list[str]]:
    mapped: list[str] = []
    unmapped: list[str] = []
    for item in clean_list(ln.items("表征方法")):
        if item.lower().startswith("unmapped:"):
            unmapped.append(item[len("unmapped:") :].strip())
        else:
            mapped.append(item)
    if unmapped:
        sink.fixes["unmapped_split"] += 1
    return clean_list(mapped), clean_list(unmapped)


def _rating(ln: LegacyNote, sink: _Sink) -> int | None:
    raw = ln.scalar("rating").strip()
    if not raw:
        return None
    stars = raw.count("★")
    if stars:
        return stars
    if raw.isdigit():
        sink.warn("rating_digit", f"rating 写成了数字 {raw}，按星数处理")
        return int(raw)
    sink.warn("rating_invalid", f"rating 无法识别，置空：{raw!r}")
    return None


def _added(ln: LegacyNote, mtime: datetime, sink: _Sink) -> datetime:
    raw = ln.scalar("added").strip()
    d: date | None = None
    if raw:
        try:
            if len(raw) > 10:
                return datetime.fromisoformat(raw).replace(microsecond=0, tzinfo=None)
            d = date.fromisoformat(raw)
        except ValueError:
            d = None
    if d is None:
        sink.warn("added_invalid", f"added 缺失或无法解析（{raw!r}），改用文件修改时间")
        return mtime.replace(microsecond=0)
    if d == mtime.date():
        return datetime.combine(d, mtime.time()).replace(microsecond=0)
    return datetime.combine(d, datetime.min.time())


def map_paper_fields(ln: LegacyNote, stem: str, mtime: datetime, sink: _Sink) -> dict[str, Any]:
    """旧笔记 → 新 frontmatter 字段（规格 03 第 4 节）。"""
    ck = ln.scalar("citekey").strip() or stem
    journal = ln.scalar("journal").strip()
    status = ln.scalar("status").strip()
    if status not in {s.value for s in Status}:
        sink.warn("status_invalid", f"status 非法（{status!r}），改为 unread")
        status = "unread"
    char, char_unmapped = _characterization(ln, sink)
    return {
        "citekey": ck,
        "title": ln.scalar("title"),
        "authors": _authors(ln, sink),
        "year": _year(ln, sink),
        "journal": None if _is_placeholder(journal) else journal,
        "doi": _doi(ln, sink),
        "volume": None,
        "issue": None,
        "pages": None,
        "entry_type": "article",
        "type": _type(ln, sink),
        "tags": clean_list(ln.items("tags")),
        "keywords": clean_list(ln.items("keywords")),
        "methods": ln.scalar("方法关键词"),
        "characterization": char,
        "characterization_unmapped": char_unmapped,
        "system": ln.scalar("体系"),
        "status": status,
        "rating": _rating(ln, sink),
        "related": clean_list(ln.items("related")),
        "si_files": [lower_ext(x) for x in clean_list(ln.items("si_files"))],
        "added": _added(ln, mtime, sink),
    }


def _not_yaml(fm_lines: list[str]) -> bool:
    try:
        return not isinstance(yaml.safe_load("\n".join(fm_lines)), dict)
    except yaml.YAMLError:
        return True


def _has_quoted_scalar(fm_lines: list[str], list_keys: frozenset[str]) -> bool:
    for line in fm_lines:
        m = _KV_RE.match(line)
        if not m or m.group(1).strip() in list_keys:
            continue
        v = m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            return True
    return False


# ---- 分析：笔记 ----


def _plan_note(
    path: Path, cfg: LibraryConfig, plan: MigrationPlan
) -> tuple[NotePlan | None, LegacyNote | None]:
    stem = path.stem
    sink = _Sink(stem)
    try:
        text = _read_text(path)
    except UnicodeDecodeError:
        plan.blockers.append(Issue("note_not_utf8", "笔记不是合法的 UTF-8", stem))
        return None, None
    try:
        ln = parse_legacy_note(text)
    except LegacyParseError as e:
        plan.blockers.append(Issue("note_unparsable", str(e), stem))
        return None, None

    for k in ln.unknown_keys:
        sink.block("unknown_key", f"未知的 frontmatter 键：{k}（不允许静默丢数据）")
    for line in ln.unparsed_lines:
        sink.block("unparsed_line", f"frontmatter 里无法解析的行：{line!r}")
    for k in ln.duplicate_keys:
        sink.warn("duplicate_key", f"frontmatter 键重复，后者覆盖前者：{k}")
    for k in ln.list_fallback_keys:
        plan.manual_review.append(
            Issue("list_fallback", f"列表字段 {k} 走了逗号切分回退，请人工看一眼", stem)
        )
    fm_lines, _ = split_frontmatter(lf(text))
    if _not_yaml(fm_lines):
        sink.fixes["frontmatter_not_yaml"] += 1
    if _has_quoted_scalar(fm_lines, LIST_KEYS):
        sink.fixes["scalar_unquoted"] += 1

    ck_field = ln.scalar("citekey").strip()
    if ck_field != stem:
        sink.block("citekey_mismatch", f"citekey 字段（{ck_field!r}）与文件名不符")
    if not CITEKEY_RE.fullmatch(stem):
        sink.block("citekey_invalid", "citekey 不符合新格式的正则")

    st = path.stat()
    mtime = datetime.fromtimestamp(st.st_mtime)
    fields = map_paper_fields(ln, stem, mtime, sink)
    note: Note | None = None
    try:
        paper = Paper.model_validate(fields)
        # 先输出 frontmatter，再接原正文，用现行解析器切小节
        note = parse_note(dump_note(Note(paper=paper)) + ln.body, cfg.note.sections)
        if note.body_markdown().strip() != ln.body.strip():
            sink.block("body_changed", "正文按小节解析再输出后与原文不一致（会丢内容或改动）")
            note = None
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        sink.block("note_invalid", f"笔记字段校验失败：{problems}")
    except PaperNestError as e:
        sink.block("note_invalid", e.message)

    plan.blockers += sink.blockers
    plan.warnings += sink.warnings
    plan.fixes.update(sink.fixes)
    if note is None or sink.blockers:
        return None, ln
    return NotePlan(stem, note, st.st_mtime_ns), ln


# ---- 分析：文件 ----


def _copy_papers(old: Path, plan: MigrationPlan, note_keys: set[str]) -> None:
    d = old / "papers"
    if not d.is_dir():
        return
    seen: dict[str, str] = {}
    for p in sorted(d.iterdir()):
        if not p.is_file():
            continue
        dest = lower_ext(p.name)
        if dest in seen:
            plan.blockers.append(
                Issue("papers_name_clash", f"扩展名转小写后重名：{seen[dest]} 与 {p.name}")
            )
            continue
        seen[dest] = p.name
        is_si = bool(_SI_RE.search(p.name))
        plan.copies.append(
            FileCopy(
                p,
                f"papers/{dest}",
                "si" if is_si else "main",
                sha256=sha256_file(p),
                mtime_ns=p.stat().st_mtime_ns,
            )
        )
        stem = re.sub(r"_SI\d*$", "", os.path.splitext(dest)[0], flags=re.IGNORECASE)
        if stem not in note_keys:
            plan.warnings.append(Issue("orphan_paper", f"papers/{p.name} 没有对应的笔记", stem))


def _copy_text(old: Path, plan: MigrationPlan, note_keys: set[str]) -> None:
    d = old / "extracted-text"
    if not d.is_dir():
        return
    for p in sorted(d.glob("*.txt")):
        try:
            _read_text(p)
        except UnicodeDecodeError:
            plan.blockers.append(Issue("text_not_utf8", "全文缓存不是合法的 UTF-8", p.stem))
            continue
        plan.copies.append(
            FileCopy(p, f"text/{p.name}", "text", lf_text=True, mtime_ns=p.stat().st_mtime_ns)
        )
        if p.stem not in note_keys:
            plan.warnings.append(
                Issue("orphan_text", f"extracted-text/{p.name} 没有对应笔记", p.stem)
            )


def _copy_topics(old: Path, plan: MigrationPlan, note_keys: set[str]) -> None:
    d = old / "topics"
    if not d.is_dir():
        return
    for p in sorted(d.glob("*.md")):
        plan.copies.append(FileCopy(p, f"topics/{p.name}", "topic", mtime_ns=p.stat().st_mtime_ns))
        try:
            refs = {r.strip() for r in _TOPIC_REF_RE.findall(_read_text(p))}
        except UnicodeDecodeError:
            plan.warnings.append(Issue("topic_not_utf8", f"topics/{p.name} 不是 UTF-8"))
            continue
        for r in sorted(refs - note_keys):
            plan.warnings.append(
                Issue("dangling_topic_ref", f"topics/{p.name} 引用了不存在的 [[{r}]]")
            )


def _copy_misc(old: Path, plan: MigrationPlan) -> None:
    prof = old / "research_profile.md"
    if prof.is_file():
        plan.copies.append(
            FileCopy(prof, "profile.md", "profile", mtime_ns=prof.stat().st_mtime_ns)
        )
    inbox = old / "inbox"
    if inbox.is_dir():
        for dirpath, dirs, files in os.walk(inbox):
            dirs[:] = sorted(x for x in dirs if x != ".meta_cache")
            for name in sorted(files):
                p = Path(dirpath) / name
                plan.copies.append(
                    FileCopy(
                        p,
                        "inbox/" + p.relative_to(inbox).as_posix(),
                        "inbox",
                        mtime_ns=p.stat().st_mtime_ns,
                    )
                )


def _plan_performance(old: Path, plan: MigrationPlan, note_keys: set[str]) -> None:
    p = old / "data" / "performance.csv"
    if not p.is_file():
        return
    plan.has_performance = True
    try:
        rows = list(csv.reader(io.StringIO(_read_text(p), newline="")))
    except (UnicodeDecodeError, csv.Error) as e:
        plan.blockers.append(Issue("performance_unreadable", f"performance.csv 无法读取：{e}"))
        return
    if not rows or rows[0] not in (list(LEGACY_PERFORMANCE_COLUMNS), list(PERFORMANCE_COLUMNS)):
        plan.blockers.append(Issue("performance_header", "performance.csv 表头与规定的列不一致"))
        return
    plan.performance_header = rows[0]
    for row in rows[1:]:
        if not row:
            continue
        ck = row[0]
        if ck not in note_keys:
            m = _ACIE_RE.match(ck)
            fixed = f"{m.group(1)}-AngewChemIntEd-{m.group(2)}" if m else None
            if fixed in note_keys:
                if len(row) > 1:
                    suffix = row[1].split("#", 1)[1] if "#" in row[1] else None
                    row[1] = f"{fixed}#{suffix}" if suffix is not None else row[1]
                row[0] = fixed
                plan.fixes["performance_citekey_fixed"] += 1
            else:
                plan.warnings.append(
                    Issue("performance_orphan", "性能数据行的 citekey 在库里找不到，原样保留", ck)
                )
        plan.performance_rows.append(row)
    plan.counts["performance_rows"] = len(plan.performance_rows)


# ---- 分析：词表 ----


def _similar_tags(names: list[str]) -> list[tuple[str, str]]:
    def sing(s: str) -> str:
        f = s.casefold()
        return f[:-1] if len(f) > 3 and f.endswith("s") else f

    out: list[tuple[str, str]] = []
    ordered = sorted(set(names))
    for i, a in enumerate(ordered):
        for b in ordered[i + 1 :]:
            if (
                a.casefold() == b.casefold()
                or sing(a) == sing(b)
                or (
                    len(a) >= 5
                    and len(b) >= 5
                    and a[0].casefold() == b[0].casefold()
                    and title_similarity(a, b) >= 0.88
                )
            ):
                out.append((a, b))
    return out


def _plan_tags(old: Path, plan: MigrationPlan) -> None:
    base: list[str] = []
    f = old / "scripts" / "tag_vocab.txt"
    if f.is_file():
        for line in _read_text(f).splitlines():
            s = line.strip()
            if s and not s.startswith("#") and s.casefold() not in {b.casefold() for b in base}:
                base.append(s)
    else:
        plan.warnings.append(
            Issue("tag_vocab_missing", "找不到 scripts/tag_vocab.txt，词表从使用情况生成")
        )
    known = {b.casefold() for b in base}
    tags = [TagEntry(name=b) for b in base]
    used = Counter(t for n in plan.notes for t in n.note.paper.tags)
    out_of_vocab: list[tuple[str, int]] = []
    for name, cnt in sorted(used.items(), key=lambda kv: (-kv[1], kv[0])):
        if name.casefold() in known:
            continue
        known.add(name.casefold())
        tags.append(TagEntry(name=name, unreviewed=True))
        out_of_vocab.append((name, cnt))
    plan.tags = tags
    plan.decisions["out_of_vocab_tags"] = out_of_vocab
    plan.decisions["similar_tags"] = _similar_tags([*base, *used])
    plan.counts["tags"] = len(tags)


def _plan_journals(old: Path, plan: MigrationPlan) -> None:
    groups: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for n in plan.notes:
        p = n.note.paper
        if p.journal:
            groups[normalize_journal_name(p.journal)].append(
                (p.journal, p.citekey.split("-")[1], p.citekey)
            )
    top_names: list[str] = []
    f = old / "scripts" / "top_journals.txt"
    if f.is_file():
        top_names = [ln.strip() for ln in _read_text(f).splitlines() if ln.strip()]
        top_names = [t for t in top_names if not t.startswith("#")]
    top_keys = {normalize_journal_name(t) for t in top_names}

    entries: list[JournalEntry] = []
    conflicts: list[dict[str, Any]] = []
    for key in sorted(groups):
        items = groups[key]
        spell = Counter(s for s, _, _ in items)
        name = sorted(spell, key=lambda s: (-spell[s], s))[0]
        abbrs: dict[str, list[str]] = defaultdict(list)
        for _, a, ck in items:
            if a != "unknown":
                abbrs[a].append(ck)
        ordered = sorted(abbrs, key=lambda a: (-len(abbrs[a]), a))
        abbr = ordered[0] if ordered else ""
        if len(ordered) > 1:
            conflicts.append(
                {
                    "journal": name,
                    "chosen": abbr,
                    "others": {a: abbrs[a] for a in ordered[1:]},
                }
            )
        entries.append(
            JournalEntry(
                name=name,
                abbr=abbr,
                aliases=sorted(s for s in spell if s != name),
                top=key in top_keys,
                unreviewed=not abbr,
            )
        )
    present = set(groups)
    absent: list[str] = []
    for t in top_names:
        k = normalize_journal_name(t)
        if k not in present:
            present.add(k)
            absent.append(t)
            entries.append(JournalEntry(name=t, abbr="", top=True, unreviewed=True))
    by_abbr: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        if e.abbr:
            by_abbr[e.abbr.casefold()].append(e.name)
    shared = [{"abbr": a, "journals": js} for a, js in sorted(by_abbr.items()) if len(js) > 1]
    plan.journals = entries
    plan.decisions["journal_abbr_conflicts"] = conflicts
    plan.decisions["journal_abbr_shared"] = shared
    plan.decisions["top_journals_not_in_library"] = absent
    plan.counts["journals"] = len(entries)


def _old_methods(raw: Any) -> list[MethodEntry] | None:
    """尽力读旧表征方法词表：列表（字符串或映射）或"名称 → 规格"的映射。认不出返回 None。"""
    out: list[MethodEntry] = []

    def aliases_of(v: Any) -> list[str]:
        if isinstance(v, list):
            return [str(x) for x in v]
        if isinstance(v, str) and v.strip():
            return [v.strip()]
        return []

    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                out.append(MethodEntry(name=item))
            elif isinstance(item, dict) and isinstance(
                item.get("name") or item.get("canonical"), str
            ):
                parent = item.get("parent")
                out.append(
                    MethodEntry(
                        name=str(item.get("name") or item.get("canonical")),
                        aliases=aliases_of(item.get("aliases")),
                        parent=str(parent) if parent else None,
                    )
                )
            else:
                return None
        return out
    if isinstance(raw, dict):
        for name, spec in raw.items():
            if isinstance(spec, dict):
                parent = spec.get("parent")
                out.append(
                    MethodEntry(
                        name=str(name),
                        aliases=aliases_of(spec.get("aliases")),
                        parent=str(parent) if parent else None,
                    )
                )
            elif spec is None or isinstance(spec, list | str):
                out.append(MethodEntry(name=str(name), aliases=aliases_of(spec)))
            else:
                return None
        return out
    return None


def _plan_characterization(old: Path, plan: MigrationPlan) -> None:
    prefixes = [p.model_copy(deep=True) for p in DEFAULT_PREFIXES]
    methods: list[MethodEntry] = []
    f = old / "vocab" / "characterization.yaml"
    if f.is_file():
        try:
            data = yaml.safe_load(_read_text(f))
        except (yaml.YAMLError, UnicodeDecodeError):
            data = None
        ok = False
        if isinstance(data, dict):
            raw = (
                data["methods"]
                if "methods" in data
                else {k: v for k, v in data.items() if k != "prefixes"}
            )
            parsed = _old_methods(raw)
            if parsed is not None:
                methods, ok = parsed, True
            extra = data.get("prefixes")
            if isinstance(extra, list):
                have = {p.name.casefold() for p in prefixes}
                for x in extra:
                    name = (
                        x
                        if isinstance(x, str)
                        else (x.get("name") if isinstance(x, dict) else None)
                    )
                    if isinstance(name, str) and name.casefold() not in have:
                        have.add(name.casefold())
                        al = x.get("aliases", []) if isinstance(x, dict) else []
                        prefixes.append(PrefixEntry(name=name, aliases=[str(a) for a in al]))
        if not ok:
            plan.warnings.append(
                Issue(
                    "characterization_vocab_unrecognized",
                    "旧 characterization.yaml 的结构认不出，方法词表留空",
                )
            )
    else:
        plan.warnings.append(
            Issue("characterization_vocab_missing", "找不到旧 vocab/characterization.yaml")
        )
    seen: set[str] = set()
    plan.methods = [
        m for m in methods if not (m.name.casefold() in seen or seen.add(m.name.casefold()))
    ]
    plan.prefixes = prefixes
    plan.counts["characterization_methods"] = len(plan.methods)


# ---- 分析：状态 ----


def _load_json(p: Path, plan: MigrationPlan) -> Any:
    try:
        return json.loads(_read_text(p))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        plan.warnings.append(Issue("state_unreadable", f"{p.name} 无法读取，已跳过：{e}"))
        return None


def _plan_state(old: Path, plan: MigrationPlan) -> None:
    scan = old / "scripts" / ".scan_state.json"
    if scan.is_file():
        data = _load_json(scan, plan)
        if isinstance(data, dict):
            for name, v in data.items():
                if not isinstance(v, dict):
                    plan.warnings.append(
                        Issue("scan_state_entry", f"扫描水位 {name} 的结构认不出，已跳过")
                    )
                    continue
                last = v.get("last_scanned")
                hist = v.get("history")
                plan.watermarks.append(
                    (
                        str(name),
                        None if last is None else str(last),
                        [h for h in hist if isinstance(h, dict)] if isinstance(hist, list) else [],
                    )
                )
    ing = old / "scripts" / ".ingest_state.json"
    plan.counts["ledger_skipped_missing_source"] = 0
    if not ing.is_file():
        return
    data = _load_json(ing, plan)
    if not isinstance(data, dict):
        return
    by_sha: dict[str, LedgerImport] = {}
    for key, v in data.items():
        if not isinstance(v, dict):
            plan.ledger_unmapped["(结构不明)"] += 1
            continue
        status = str(v.get("status", ""))
        mapped = LEDGER_STATUS_MAP.get(status)
        if mapped is None:
            plan.ledger_unmapped[status or "(空)"] += 1
            continue
        src = Path(str(key))
        if not os.path.isabs(src) or not src.is_file():
            plan.counts["ledger_skipped_missing_source"] += 1
            continue
        sha = sha256_file(src)
        ck = str(v.get("citekey") or "").strip() or None
        item = LedgerImport(sha, src.name, mapped[0], ck, mapped[1])
        prev = by_sha.get(sha)
        if prev is None or (prev.outcome != "ingested" and item.outcome == "ingested"):
            by_sha[sha] = item
    plan.ledger = list(by_sha.values())
    plan.counts["ledger_entries"] = len(plan.ledger)


def _check_bib(old: Path, plan: MigrationPlan, note_keys: set[str]) -> None:
    bib = old / "library.bib"
    if not bib.is_file():
        return
    try:
        keys = set(_BIB_KEY_RE.findall(_read_text(bib)))
    except UnicodeDecodeError:
        plan.warnings.append(Issue("bib_unreadable", "library.bib 不是 UTF-8，无法交叉核对"))
        return
    for k in sorted(note_keys - keys):
        plan.warnings.append(Issue("bib_missing", "笔记在 library.bib 里没有条目", k))
    for k in sorted(keys - note_keys):
        plan.warnings.append(Issue("bib_extra", "library.bib 里的条目没有对应笔记", k))


# ---- analyze ----


def analyze(old: Path) -> MigrationPlan:
    old = Path(old)
    notes_dir = old / "notes"
    if not notes_dir.is_dir():
        raise PaperNestError(
            ErrorCode.SOURCE_MISSING, f"旧库里找不到 notes/ 目录：{old}", {"old": str(old)}
        )
    plan = MigrationPlan(old_root=old, snapshot=snapshot_tree(old))
    cfg = LibraryConfig()
    paths = sorted(p for p in notes_dir.glob("*.md") if not p.name.startswith("."))
    note_keys = {p.stem for p in paths}
    parsed: list[tuple[NotePlan | None, LegacyNote | None]] = [
        _plan_note(p, cfg, plan) for p in paths
    ]
    plan.notes = [np for np, _ in parsed if np is not None]

    _copy_papers(old, plan, note_keys)
    _copy_text(old, plan, note_keys)
    _copy_topics(old, plan, note_keys)
    _copy_misc(old, plan)
    _plan_performance(old, plan, note_keys)
    _plan_tags(old, plan)
    _plan_journals(old, plan)
    _plan_characterization(old, plan)
    _plan_state(old, plan)
    _check_bib(old, plan, note_keys)

    # 每篇的主文件与 SI 核对
    main_keys = {
        os.path.splitext(c.dest.rsplit("/", 1)[1])[0] for c in plan.copies if c.kind == "main"
    }
    si_names = {c.dest.rsplit("/", 1)[1] for c in plan.copies if c.kind == "si"}
    for n in plan.notes:
        if n.citekey not in main_keys:
            plan.warnings.append(Issue("missing_main_file", "笔记没有主文件", n.citekey))
        for s in n.note.paper.si_files:
            if s not in si_names:
                plan.warnings.append(
                    Issue("si_file_missing", f"si_files 里的 {s} 不在 papers/", n.citekey)
                )

    plan.counts.update(
        notes=len(note_keys),
        main_files=sum(c.kind == "main" for c in plan.copies),
        si_files=sum(c.kind == "si" for c in plan.copies),
        text_files=sum(c.kind == "text" for c in plan.copies),
        topics=sum(c.kind == "topic" for c in plan.copies),
        inbox_files=sum(c.kind == "inbox" for c in plan.copies),
        reviews=sum(n.note.paper.type == "review" for n in plan.notes),
    )
    plan.counts.setdefault("performance_rows", 0)
    return plan


# ---- apply ----


def _check_target(old: Path, new: Path) -> None:
    old_r, new_r = old.resolve(), new.resolve()
    if new_r == old_r or old_r in new_r.parents or new_r in old_r.parents:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, "新库位置不能与旧库相同或互相包含", {"new": str(new)}
        )
    if new.exists() and (not new.is_dir() or any(new.iterdir())):
        raise PaperNestError(
            ErrorCode.FILE_EXISTS, f"新库目录必须不存在或为空：{new}", {"new": str(new)}
        )


def _set_mtime(path: Path, mtime_ns: int) -> None:
    if mtime_ns:
        os.utime(path, ns=(mtime_ns, mtime_ns))


def apply(plan: MigrationPlan, new: Path, progress: Callable[[str], None] | None = None) -> Library:
    """按分析结果写新库。有阻断级问题或目标不空时拒绝。失败时不清理已写内容，需换空目录重来。"""
    new = Path(new)
    if not plan.ok:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT,
            f"存在 {len(plan.blockers)} 个阻断级问题，不能执行迁移。",
            {"blockers": len(plan.blockers)},
        )
    _check_target(plan.old_root, new)
    say = progress or (lambda _m: None)

    lib = Library.create(new, NEW_LIBRARY_NAME)
    lib.config.ingest.exclude_folder_names = list(EXCLUDE_FOLDER_NAMES)
    lib.save_config()
    with lib.write_lock():
        say(f"写入 {len(plan.notes)} 篇笔记")
        for n in plan.notes:
            path = lib.note_path(n.citekey)
            lib.atomic_write(path, dump_note(n.note))
            _set_mtime(path, n.mtime_ns)

        say(f"复制 {len(plan.copies)} 个文件")
        for c in plan.copies:
            dest = lib.root / c.dest
            data = c.src.read_bytes()
            if c.sha256 is not None and hashlib.sha256(data).hexdigest() != c.sha256:
                raise PaperNestError(
                    ErrorCode.INTERNAL, f"复制期间源文件发生变化：{c.src.name}", {"src": str(c.src)}
                )
            if c.lf_text:
                lib.atomic_write(dest, lf(data.decode("utf-8-sig")))
            else:
                lib.atomic_write(dest, data)
            _set_mtime(dest, c.mtime_ns)

        if plan.has_performance:
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(plan.performance_header or LEGACY_PERFORMANCE_COLUMNS)
            w.writerows(plan.performance_rows)
            lib.atomic_write(lib.root / "data" / "performance.csv", buf.getvalue())

        Vocab(lib.root / "vocab", plan.tags, plan.journals, plan.prefixes, plan.methods).save()

        state = State(lib)
        try:
            for name, last, hist in plan.watermarks:
                state.watermark_import(name, last, hist)
            for it in plan.ledger:
                state.ledger_put(it.sha256, it.original_name, it.outcome, it.citekey, it.detail)
        finally:
            state.close()

        lib.atomic_write(
            lib.state_dir / SNAPSHOT_FILE,
            json.dumps({k: list(v) for k, v in plan.snapshot.items()}, ensure_ascii=False),
        )
    return lib
