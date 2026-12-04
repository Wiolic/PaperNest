"""对比两个文献库里"同一篇"文献的笔记，输出 Markdown 供人读（规格 05 第 13.1 节第 3 步）。

用法：
    python scripts/compare_ingest.py <基准库> <评估库> [--map 对应表.csv] --out <报告.md>

- 基准库：迁移后的库（人工整理过的笔记）；评估库：用 `papernest ingest` 重新入库得到的库。
- 对应表是 CSV，表头 `base_citekey,eval_citekey`（首列属于基准库，次列属于评估库）。
  不给 --map 时，按评估库的每篇笔记自动找基准库里的对应篇：先按 DOI，再按标题相似度（>= 0.85），
  报告里标明每一对是怎么对上的。
- 只依赖 papernest.core；不入 wheel；报告写到仓库外（真实文献内容不进 git）。
"""

from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass, field
from pathlib import Path

from papernest.core.errors import PaperNestError
from papernest.core.library import Library
from papernest.core.models import Note
from papernest.core.note_io import read_note
from papernest.core.textsim import (
    is_missing_doi,
    normalize_journal_name,
    normalize_title,
    title_similarity,
)
from papernest.core.vocab import Vocab

TITLE_MATCH_THRESHOLD = 0.85
REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Pair:
    base: str | None
    eval: str | None
    how: str  # map / doi / title / unmatched


@dataclass
class PairResult:
    pair: Pair
    metadata: dict[str, bool] = field(default_factory=dict)
    citekey_same: bool = False
    journal_basis: str = "名称归一"  # 期刊一致性用的判据：词表 / 名称归一


def load_notes(lib: Library) -> dict[str, Note]:
    out: dict[str, Note] = {}
    for ck in lib.list_citekeys():
        try:
            out[ck] = read_note(lib.note_path(ck), lib.config.note.sections)
        except PaperNestError as e:
            print(f"跳过无法解析的笔记 {ck}：{e}", file=sys.stderr)
    return out


def read_map(path: Path) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            base = (r.get("base_citekey") or "").strip()
            ev = (r.get("eval_citekey") or "").strip()
            if base and ev:
                rows.append((base, ev))
    return rows


def _doi_key(doi: str | None) -> str | None:
    if is_missing_doi(doi):
        return None
    assert doi is not None
    return doi.strip().strip("\"'").lower()


def auto_pairs(base: dict[str, Note], ev: dict[str, Note]) -> list[Pair]:
    """评估库每篇找基准库里的对应篇：DOI 优先，其次标题；一篇基准笔记只配一次。"""
    by_doi: dict[str, str] = {}
    for ck, n in base.items():
        k = _doi_key(n.paper.doi)
        if k:
            by_doi.setdefault(k, ck)
    used: set[str] = set()
    pairs: list[Pair] = []
    for ck, n in ev.items():
        k = _doi_key(n.paper.doi)
        hit = by_doi.get(k) if k else None
        if hit and hit not in used:
            used.add(hit)
            pairs.append(Pair(hit, ck, "doi"))
            continue
        best, best_s = None, 0.0
        for bck, bn in base.items():
            if bck in used:
                continue
            s = title_similarity(n.paper.title, bn.paper.title)
            if s > best_s:
                best, best_s = bck, s
        if best is not None and best_s >= TITLE_MATCH_THRESHOLD:
            used.add(best)
            pairs.append(Pair(best, ck, "title"))
        else:
            pairs.append(Pair(None, ck, "unmatched"))
    return pairs


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", "").replace("\n", "<br>") or " "


def _size(text: str) -> int:
    return len("".join(text.split()))


def _ci(items: list[str]) -> dict[str, str]:
    return {i.casefold(): i for i in items if i.strip()}


def _set_diff(a: list[str], b: list[str]) -> tuple[list[str], list[str], list[str]]:
    ca, cb = _ci(a), _ci(b)
    common = [ca[k] for k in ca if k in cb]
    only_a = [ca[k] for k in ca if k not in cb]
    only_b = [cb[k] for k in cb if k not in ca]
    return common, only_a, only_b


def _join(items: list[str]) -> str:
    return "、".join(items) if items else "（无）"


def _mark(ok: bool) -> str:
    return "一致" if ok else "**不一致**"


def compare_journal(vocab: Vocab | None, a: str | None, b: str | None) -> tuple[bool, str]:
    """期刊是否一致，并返回所用判据。

    两边都能被基准库词表认出时按词表键比（缩写与全名因此算同一刊）；
    任一边词表认不出才退回名称归一，避免词表缺项时把同名期刊误判为不一致。
    """
    a, b = a or "", b or ""
    if vocab is not None and vocab.journal(a) is not None and vocab.journal(b) is not None:
        return vocab.journal_key(a) == vocab.journal_key(b), "词表"
    return normalize_journal_name(a) == normalize_journal_name(b), "名称归一"


def compare_metadata(b: Note, e: Note, vocab: Vocab | None = None) -> tuple[dict[str, bool], str]:
    bp, ep = b.paper, e.paper
    bd, ed = _doi_key(bp.doi), _doi_key(ep.doi)
    journal_ok, basis = compare_journal(vocab, bp.journal, ep.journal)
    return {
        "title": normalize_title(bp.title) == normalize_title(ep.title),
        "year": bp.year == ep.year,
        "journal": journal_ok,
        "doi": bd == ed,
    }, basis


def render_pair(
    pair: Pair,
    base: Note | None,
    ev: Note,
    base_lib: Library,
    eval_lib: Library,
    vocab: Vocab | None = None,
) -> tuple[list[str], PairResult | None]:
    lines = [f"## {pair.eval}", ""]
    how = {"map": "对应表", "doi": "自动：按 DOI 对上", "title": "自动：按标题相似度对上"}
    if base is None:
        lines += ["基准库里没有对应的笔记（未对上）。", ""]
        return lines, None
    meta, basis = compare_metadata(base, ev, vocab)
    res = PairResult(pair, meta, pair.base == pair.eval, basis)
    bp, ep = base.paper, ev.paper
    sim = title_similarity(bp.title, ep.title)
    lines += [
        f"对应方式：{how[pair.how]}；基准库 `{pair.base}`，评估库 `{pair.eval}`",
        "",
        "| 字段 | 基准库 | 评估库 | 结论 |",
        "|---|---|---|---|",
        f"| title | {_cell(bp.title)} | {_cell(ep.title)} | {_mark(res.metadata['title'])}"
        f"（相似度 {sim:.2f}） |",
        f"| year | {bp.year} | {ep.year} | {_mark(res.metadata['year'])} |",
        f"| journal | {_cell(bp.journal or '')} | {_cell(ep.journal or '')} |"
        f" {_mark(res.metadata['journal'])}（判据：{res.journal_basis}） |",
        f"| doi | {_cell(bp.doi or '')} | {_cell(ep.doi or '')} | {_mark(res.metadata['doi'])} |",
        f"| citekey | {pair.base} | {pair.eval} | {_mark(res.citekey_same)} |",
        "",
    ]
    for label, a, c in (
        ("tags", bp.tags, ep.tags),
        ("keywords", bp.keywords, ep.keywords),
    ):
        common, only_b, only_e = _set_diff(a, c)
        lines.append(
            f"- {label}：共有 {len(common)} 项（{_join(common)}）；"
            f"仅基准库 {_join(only_b)}；仅评估库 {_join(only_e)}"
        )
    common, only_b, only_e = _set_diff(bp.characterization, ep.characterization)
    lines += [
        f"- characterization：共有 {_join(common)}；仅基准库 {_join(only_b)}；"
        f"仅评估库 {_join(only_e)}",
        f"- SI 文件数：基准库 {len(bp.si_files)}，评估库 {len(ep.si_files)}",
        "",
        "各小节字数（不计空白）：",
        "",
        "| 小节 | 基准库 | 评估库 |",
        "|---|---|---|",
    ]
    cfg = base_lib.config.note.sections
    ids = [s.id for s in cfg]
    for sid in ids:
        lines.append(
            f"| {_heading(cfg, sid)} | {_size(base.section(sid))} | {_size(ev.section(sid))} |"
        )
    lines += ["", "正文并排：", ""]
    for sid in ids:
        lines += [
            f"**{_heading(cfg, sid)}**",
            "",
            "| 基准库 | 评估库 |",
            "|---|---|",
            f"| {_cell(base.section(sid))} | {_cell(ev.section(sid))} |",
            "",
        ]
    return lines, res


def _heading(cfg: list, sid: str) -> str:  # type: ignore[type-arg]
    for s in cfg:
        if s.id == sid:
            return s.heading or sid
    return sid


def build_report(
    base_lib: Library,
    eval_lib: Library,
    pairs: list[Pair],
    base: dict[str, Note],
    ev: dict[str, Note],
) -> str:
    vocab = Vocab.load(base_lib.root / "vocab")
    body: list[str] = []
    results: list[PairResult] = []
    for p in pairs:
        if p.eval is None or p.eval not in ev:
            body += [f"## {p.eval or p.base}", "", "评估库里找不到这篇笔记。", ""]
            continue
        b = base.get(p.base) if p.base else None
        if p.base and b is None and p.how == "map":
            body += [f"## {p.eval}", "", f"对应表里的基准 citekey `{p.base}` 在基准库不存在。", ""]
            continue
        lines, res = render_pair(p, b, ev[p.eval], base_lib, eval_lib, vocab)
        body += lines
        if res:
            results.append(res)
    n = len(results)
    head = ["# 入库对比报告", "", f"共 {len(pairs)} 篇待比，其中对上 {n} 篇。", ""]
    if n:
        head += ["## 汇总", "", "| 项目 | 一致 | 一致率 |", "|---|---|---|"]
        for key in ("doi", "year", "journal", "title"):
            k = sum(r.metadata[key] for r in results)
            head.append(f"| {key} | {k}/{n} | {k / n:.0%} |")
        all3 = sum(all(r.metadata[x] for x in ("doi", "year", "journal")) for r in results)
        same_ck = sum(r.citekey_same for r in results)
        head += [
            f"| doi、year、journal 同时一致 | {all3}/{n} | {all3 / n:.0%} |",
            f"| citekey 相同 | {same_ck}/{n} | {same_ck / n:.0%} |",
            "",
        ]
    unmatched = [p.eval for p in pairs if p.how == "unmatched"]
    if unmatched:
        head += ["未对上的评估库笔记：" + "、".join(f"`{u}`" for u in unmatched), ""]
    return "\n".join(head + body) + "\n"


def run(base_path: Path, eval_path: Path, map_path: Path | None, out: Path) -> Path:
    out = out.resolve()
    if out.is_relative_to(REPO_ROOT):
        raise SystemExit("报告含真实文献内容，--out 必须在仓库之外。")
    base_lib, eval_lib = Library.open(base_path), Library.open(eval_path)
    base, ev = load_notes(base_lib), load_notes(eval_lib)
    pairs = [Pair(b, e, "map") for b, e in read_map(map_path)] if map_path else auto_pairs(base, ev)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_report(base_lib, eval_lib, pairs, base, ev), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("base", type=Path, help="基准库（迁移后的库）")
    ap.add_argument("eval", type=Path, help="评估库（重新入库得到）")
    ap.add_argument("--map", type=Path, dest="map_path", help="CSV：base_citekey,eval_citekey")
    ap.add_argument("--out", type=Path, required=True, help="报告路径（仓库之外）")
    a = ap.parse_args(argv)
    out = run(a.base, a.eval, a.map_path, a.out)
    print(f"报告已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
