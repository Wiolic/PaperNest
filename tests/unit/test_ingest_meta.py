"""题录入库服务（规格 10e 第 3–5 节）：计划、核对与查重、摘要、笔记、任务。全部替身，不触网。"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from papernest.adapters.base import AuthorName, WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import abstract_text, read_note
from papernest.core.state import DiscoveryHit
from papernest.services import ingest_meta as im
from papernest.services.context import ServiceContext
from papernest.services.ingest_meta import (
    DoiSource,
    FileSource,
    HitSource,
    IngestMetaParams,
    MetaIngestReport,
    apply_ingest_meta,
    plan_ingest_meta,
)
from papernest.services.job_kinds import ensure_registered
from papernest.services.jobs import NullJob, get_kind

D1 = "10.5555/meta.001"
D2 = "10.5555/meta.002"
D3 = "10.5555/meta.003"
ABSTRACT = (
    "Fictional abstract: we study a fictional oxide catalyst under fictional acidic "
    "conditions and report fictional stability over a fictional period."
)
JATS = (
    f"<jats:title>Abstract</jats:title><jats:p>{ABSTRACT}</jats:p>"
    "<jats:p>Second paragraph.</jats:p>"
)
EXISTING = "2023-JACS-Nickel-Catalyst-Selective"  # 样例库里 DOI 为 10.1000/fix.0001


def wk(
    doi: str | None,
    title: str,
    *,
    source: str = "crossref",
    year: int | None = 2022,
    journal: str | None = "Journal of Fictional Studies",
    short: str | None = "J. Fict. Stud.",
    abstract: str | None = None,
    work_type: str | None = None,
    volume: str | None = "12",
    pages: str | None = "100-110",
    given: str = "Ada",
    family: str = "Lovelace",
) -> WorkMeta:
    return WorkMeta(
        source=source,  # type: ignore[arg-type]
        doi=doi,
        title=title,
        authors=[AuthorName(given=given, family=family), AuthorName(literal="Fictional Group")],
        year=year,
        journal=journal,
        journal_short=short,
        volume=volume,
        issue="3",
        pages=pages,
        work_type=work_type or ("journal-article" if source == "crossref" else "article"),
        abstract=abstract,
    )


class FakeCrossref:
    def __init__(self, works: dict[str, WorkMeta | PaperNestError | None] | None = None) -> None:
        self.works = works or {}
        self.calls: list[str] = []

    def by_doi(self, doi: str) -> WorkMeta | None:
        self.calls.append(doi)
        v = self.works.get(doi)
        if isinstance(v, PaperNestError):
            raise v
        return v

    def search_title(self, title: str, *, threshold: float) -> None:
        return None


class FakeOpenAlex:
    def __init__(self, works: dict[str, WorkMeta | PaperNestError | None] | None = None) -> None:
        self.works = works or {}
        self.calls: list[str] = []

    def work_by_doi(self, doi: str) -> WorkMeta | None:
        self.calls.append(doi)
        v = self.works.get(doi)
        if isinstance(v, PaperNestError):
            raise v
        return v


def p12_reply(has_abstract: bool = True, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "entry_type": "article",
        "journal_abbr": "FictJ",
        "condensed_title": "Fictional-Oxide-Stability",
        "type": "experimental",
        "tags": ["电催化"],
        "keywords": ["fictional alpha", "fictional beta", "oxide", "stability", "catalyst"],
        "methods": "",
        "characterization": [],
        "system": "虚构氧化物",
        "sections": (
            {
                "summary": "虚构总结。",
                "problem_conclusion": "虚构问题与结论。",
                "relevance": "未配置。",
            }
            if has_abstract
            else {}
        ),
    }
    base.update(kw)
    return base


class MetaLLM:
    """按 user 消息里有无摘要给出合法的 P12 回复；记录每次调用。"""

    def __init__(self, fail: Exception | None = None, **kw: Any) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = fail
        self.kw = kw

    def complete_json(self, tier: Any, system: str, user: str, schema: Any, **_: Any) -> Any:
        self.calls.append((system, user))
        if self.fail is not None:
            raise self.fail
        return schema.model_validate(p12_reply("没有摘要，只按标题判断" not in user, **self.kw))

    def complete_text(self, *a: Any, **k: Any) -> str:  # pragma: no cover
        raise AssertionError("题录入库不应调用 complete_text")


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    c.crossref = FakeCrossref()  # type: ignore[assignment]
    c.openalex = FakeOpenAlex()  # type: ignore[assignment]
    c.llm = MetaLLM()  # type: ignore[assignment]
    yield c
    c.close()


def cr(ctx: ServiceContext) -> FakeCrossref:
    return ctx.crossref  # type: ignore[return-value]


def oa(ctx: ServiceContext) -> FakeOpenAlex:
    return ctx.openalex  # type: ignore[return-value]


def llm(ctx: ServiceContext) -> MetaLLM:
    return ctx.llm  # type: ignore[return-value]


def entry(
    key: str,
    title: str,
    *,
    typ: str = "article",
    doi: str | None = None,
    journal: str | None = "Journal of Membrane Science",
    year: int | None = 2022,
    abstract: str | None = None,
    extra: str = "",
) -> str:
    lines = [
        f"@{typ}{{{key},",
        f"  title = {{{title}}},",
        "  author = {Lovelace, Ada and Builder, Bob},",
    ]
    if journal:
        field = "booktitle" if typ == "inproceedings" else "journal"
        lines.append(f"  {field} = {{{journal}}},")
    if year:
        lines.append(f"  year = {{{year}}},")
    if doi:
        lines.append(f"  doi = {{{doi}}},")
    if abstract:
        lines.append(f"  abstract = {{{abstract}}},")
    if extra:
        lines.append(extra)
    lines.append("}")
    return "\n".join(lines) + "\n"


def bibfile(tmp_path: Path, *entries: str) -> FileSource:
    p = tmp_path / "refs.bib"
    p.write_text("\n".join(entries), encoding="utf-8")
    return FileSource(kind="file", path=str(p))


def go(
    ctx: ServiceContext,
    source: Any,
    *,
    selected: list[str] | None = None,
    write_notes: bool | None = None,
    confirm: bool = False,
) -> tuple[im.MetaPlan, MetaIngestReport]:
    plan = plan_ingest_meta(ctx, source, write_notes=write_notes)
    rec = apply_ingest_meta(ctx, plan.plan_id, selected, write_notes=write_notes, confirm=confirm)
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return plan, MetaIngestReport.model_validate(rec.result)


def note_of(ctx: ServiceContext, ck: str) -> Any:
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


def hit(run: str, key: str, **kw: Any) -> DiscoveryHit:
    return DiscoveryHit(run_id=run, key=key, **kw)


# ---- 来源模型 ----


def test_file_source_forms() -> None:
    FileSource(kind="file", path="a.bib")
    FileSource(kind="file", data_b64="eA==", filename="a.bib")
    for bad in (
        {},
        {"path": "a", "data_b64": "eA==", "filename": "a"},
        {"data_b64": "eA=="},
        {"path": "a", "filename": "a"},
    ):
        with pytest.raises(ValidationError):
            FileSource(kind="file", **bad)


def test_job_kind_registered_and_resumable() -> None:
    assert "ingest_meta" in ensure_registered()
    assert get_kind("ingest_meta").resumable is True


# ---- 计划 ----


def test_plan_doi_normalizes_dedupes_and_checks_library_locally(ctx: ServiceContext) -> None:
    src = DoiSource(
        kind="doi",
        dois=[f"{D1} 10.5555/META.001", "bad-doi", "10.1000/fix.0001", f"https://doi.org/{D2}"],
    )
    plan = plan_ingest_meta(ctx, src)
    by = {i.key: i for i in plan.items}
    assert list(by) == [f"doi:{D1}", "doi:bad-doi", "doi:10.1000/fix.0001", f"doi:{D2}"]
    assert by[f"doi:{D1}"].verdict == "new" and by[f"doi:{D1}"].selected_default
    assert by["doi:bad-doi"].verdict == "invalid"
    dup = by["doi:10.1000/fix.0001"]
    assert dup.verdict == "duplicate" and dup.match == EXISTING and not dup.selected_default
    assert by[f"doi:{D1}"].title is None  # DOI 粘贴在计划阶段还没有标题
    assert plan.write_notes is True and plan.llm_calls == 2
    assert cr(ctx).calls == [] and oa(ctx).calls == [] and llm(ctx).calls == []
    assert plan.expires_at - plan.created_at == im.PLAN_TTL
    assert (ctx.library.state_dir / "cache" / "meta" / f"{plan.plan_id}.json").is_file()


def test_plan_doi_requires_something(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        plan_ingest_meta(ctx, DoiSource(kind="doi", dois=["  "]))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_plan_accepts_dict_source(ctx: ServiceContext) -> None:
    plan = plan_ingest_meta(ctx, {"kind": "doi", "dois": [D1]})
    assert plan.source_kind == "doi"


def test_plan_hits_status_rules(ctx: ServiceContext) -> None:
    run = ctx.state.discovery_run_create("f", "backfill", None, None, {}).id
    ctx.state.discovery_hits_put(
        run,
        [
            hit(run, "new1", title="Fictional New One", doi=D1, year=2024, abstract=ABSTRACT),
            hit(run, "wanted1", title="W", status="wanted"),
            hit(run, "lib1", title="L", status="in_library", matched_citekey=EXISTING),
            hit(run, "dis1", title="D", status="dismissed"),
        ],
    )
    plan = plan_ingest_meta(
        ctx, HitSource(kind="hit", run_id=run, keys=["new1", "wanted1", "lib1", "dis1", "nope"])
    )
    by = {i.key.split(":")[-1]: i for i in plan.items}
    assert plan.items[0].key == f"hit:{run}:new1"
    assert by["new1"].verdict == "new" and by["new1"].has_abstract
    assert by["wanted1"].verdict == "invalid" and "待下载" in (by["wanted1"].reason or "")
    assert by["lib1"].verdict == "duplicate" and by["lib1"].match == EXISTING
    assert by["dis1"].verdict == "invalid" and by["nope"].verdict == "invalid"
    assert plan.write_notes is True and plan.llm_calls == 1
    with pytest.raises(PaperNestError) as ei:
        plan_ingest_meta(ctx, HitSource(kind="hit", run_id="r-none", keys=["x"]))
    assert ei.value.code == ErrorCode.NOT_FOUND


def test_plan_file_defaults_no_notes_and_flags_duplicates(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    src = bibfile(
        tmp_path,
        entry("a", "Alpha Study of Fictional Oxides", doi=D1, abstract=ABSTRACT),
        entry("b", "Beta Study of Fictional Oxides", doi=D1),
        entry("c", "Gamma", doi="10.1000/fix.0001"),
        entry("d", "No Doi Delta Study of Things"),
        "@online{e, title = {Page without url}}\n",
        "@article{f, journal = {J}, year = {2020}}\n",
    )
    plan = plan_ingest_meta(ctx, src)
    assert plan.write_notes is False and plan.llm_calls == 0
    v = [(i.key, i.verdict) for i in plan.items]
    assert v == [
        ("file:1", "new"),
        ("file:2", "duplicate"),
        ("file:3", "duplicate"),
        ("file:4", "new"),
        ("file:5", "invalid"),
        ("file:6", "invalid"),
    ]
    assert plan.items[0].has_abstract and plan.items[0].entry_type == "article"
    assert "与第 1 条重复" in (plan.items[1].reason or "")
    assert plan.items[2].match == EXISTING
    assert "网址" in (plan.items[4].reason or "")
    assert plan.llm_calls == 0
    assert cr(ctx).calls == []
    plan2 = plan_ingest_meta(ctx, src, write_notes=True)
    assert plan2.write_notes is True and plan2.llm_calls == 2


def test_plan_file_by_upload_and_parse_errors(ctx: ServiceContext) -> None:
    data = Path(__file__).resolve().parents[1] / "fixtures" / "refs" / "broken_entries.bib"
    src = FileSource(
        kind="file", data_b64=base64.b64encode(data.read_bytes()).decode(), filename="x.bib"
    )
    plan = plan_ingest_meta(ctx, src)
    assert plan.parse_errors and plan.items
    with pytest.raises(PaperNestError) as ei:
        plan_ingest_meta(ctx, FileSource(kind="file", data_b64="!!!", filename="x.bib"))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        plan_ingest_meta(ctx, FileSource(kind="file", path=str(data.parent / "none.bib")))
    assert ei.value.code == ErrorCode.SOURCE_MISSING


def test_plan_sample_files_parse(ctx: ServiceContext) -> None:
    refs = Path(__file__).resolve().parents[1] / "fixtures" / "refs"
    for name in ("sample.bib", "sample.ris"):
        plan = plan_ingest_meta(ctx, FileSource(kind="file", path=str(refs / name)))
        assert len(plan.items) >= 5


def test_plan_expiry_and_bad_id(ctx: ServiceContext) -> None:
    plan = plan_ingest_meta(
        ctx, DoiSource(kind="doi", dois=[D1]), now=lambda: datetime(2020, 1, 1, 9, 0)
    )
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_meta(ctx, plan.plan_id)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert ei.value.details["reason"] == "plan_expired"
    with pytest.raises(PaperNestError) as ei:
        im.get_plan(ctx, plan.plan_id)
    assert ei.value.details["reason"] == "plan_expired"
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_meta(ctx, "0" * 12)
    assert ei.value.details["reason"] == "plan_expired"
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_meta(ctx, "../x")
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


def test_stale_plan_files_swept_on_next_plan(ctx: ServiceContext) -> None:
    old = plan_ingest_meta(
        ctx, DoiSource(kind="doi", dois=[D1]), now=lambda: datetime(2020, 1, 1, 9, 0)
    )
    f = ctx.library.state_dir / "cache" / "meta" / f"{old.plan_id}.json"
    assert f.is_file()
    plan_ingest_meta(ctx, DoiSource(kind="doi", dois=[D2]))
    assert not f.exists()


def test_apply_rejects_unknown_keys_and_needs_confirm_over_20(ctx: ServiceContext) -> None:
    dois = [f"10.5555/many.{i:03d}" for i in range(21)]
    plan = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=dois))
    assert plan.llm_calls == 21
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_meta(ctx, plan.plan_id, ["nope"])
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_meta(ctx, plan.plan_id)
    assert ei.value.code == ErrorCode.CONFIRMATION_REQUIRED
    assert ei.value.details["estimated_calls"] == 21 and ei.value.details["threshold"] == 20
    assert ctx.state.job_list() == []  # 没有提交任务
    # 选少了不需要确认；关掉写笔记也不需要（任务做完会删计划，各用一份）
    rec = apply_ingest_meta(ctx, plan.plan_id, [plan.items[0].key])
    assert rec.status == "succeeded"
    plan2 = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=dois), write_notes=False)
    assert apply_ingest_meta(ctx, plan2.plan_id).status == "succeeded"
    assert llm(ctx).calls == []


# ---- 核对：DOI 粘贴 ----


def test_doi_found_at_crossref_writes_abstract_note(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "Fictional Study of Oxide Stability", abstract=JATS)
    plan, rep = go(ctx, DoiSource(kind="doi", dois=[D1]))
    assert len(rep.created) == 1 and rep.llm_calls == 1
    c = rep.created[0]
    assert c.citekey == "2022-FictJ-Fictional-Oxide-Stability"
    assert c.note_basis == "abstract" and c.title == "Fictional Study of Oxide Stability"
    note = note_of(ctx, c.citekey)
    p = note.paper
    assert p.note_basis == "abstract" and p.status.value == "unread" and p.rating is None
    assert p.doi == D1 and p.year == 2022 and p.volume == "12" and p.pages == "100-110"
    assert p.authors == ["Ada Lovelace", "Fictional Group"]
    assert p.journal == "Journal of Fictional Studies" and p.si_files == []
    assert p.tags == ["电催化"] and p.entry_type.value == "article"
    assert note.section("summary") == "虚构总结。" and note.section("caveats") == ""
    # 摘要小节：JATS 清洗后的纯文本，放在配置小节之后
    assert abstract_text(note).startswith("Fictional abstract: we study")
    assert "<jats" not in abstract_text(note) and "\n\nSecond paragraph." in abstract_text(note)
    assert [s.heading for s in note.sections][-1] == "摘要"
    # 不写 papers/ 与 text/
    assert ctx.library.main_file(c.citekey) is None
    assert not ctx.library.text_path(c.citekey).exists()
    # 收件"新入库"登记
    assert c.citekey in {t.citekey for t in ctx.state.triage_list()}
    # 新期刊以 unreviewed 收编
    assert ctx.vocab.journal_abbr("Journal of Fictional Studies") == "FictJ"
    # P12 的 user 消息带摘要
    assert ABSTRACT in llm(ctx).calls[0][1]
    # 索引能找到，摘要进全文检索
    assert ctx.index.find_by_doi(D1) == [c.citekey]
    assert plan.items[0].verdict == "new"


def test_doi_p12_cache_by_user_message(ctx: ServiceContext) -> None:
    cand = im.MetaCandidate(
        key="k", origin="doi", title="Cached Title", abstract=ABSTRACT, year=2020, journal="J"
    )
    a = im.extract_abstract_note(ctx, cand)
    b = im.extract_abstract_note(ctx, cand)
    assert a.model_dump() == b.model_dump() and len(llm(ctx).calls) == 1
    other = cand.model_copy(update={"title": "Another Title"})
    im.extract_abstract_note(ctx, other)
    assert len(llm(ctx).calls) == 2


def test_doi_not_found_anywhere_is_invalid_and_network_error_is_failed(
    ctx: ServiceContext,
) -> None:
    cr(ctx).works[D2] = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "超时")
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1, D2]))
    assert [i.key for i in rep.invalid] == [f"doi:{D1}"] and "查无此 DOI" in rep.invalid[0].reason
    assert [f.key for f in rep.failed] == [f"doi:{D2}"] and "查询失败" in rep.failed[0].reason
    assert rep.created == [] and oa(ctx).calls == [D1, D2]
    assert llm(ctx).calls == []


def test_doi_falls_back_to_openalex(ctx: ServiceContext) -> None:
    oa(ctx).works[D1] = wk(
        D1, "Fictional OpenAlex Only Study", source="openalex", abstract=ABSTRACT
    )
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]))
    assert len(rep.created) == 1
    assert note_of(ctx, rep.created[0].citekey).paper.title == "Fictional OpenAlex Only Study"
    assert cr(ctx).calls == [D1] and oa(ctx).calls == [D1]


# ---- 摘要取用顺序 ----


def test_only_metadata_never_makes_extra_openalex_request(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "Crossref Without Abstract Study")
    oa(ctx).works[D1] = wk(D1, "x", source="openalex", abstract=ABSTRACT)
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=False)
    assert oa(ctx).calls == []
    c = rep.created[0]
    note = note_of(ctx, c.citekey)
    assert c.note_basis == "metadata" and abstract_text(note) == ""
    assert llm(ctx).calls == []
    assert note.paper.tags == [] and note.paper.type is None and note.paper.methods == ""


def test_write_notes_asks_openalex_for_missing_abstract_once(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "Crossref Without Abstract Study")
    oa(ctx).works[D1] = wk(D1, "x", source="openalex", abstract=ABSTRACT)
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=True)
    assert oa(ctx).calls == [D1]
    note = note_of(ctx, rep.created[0].citekey)
    assert rep.created[0].note_basis == "abstract" and abstract_text(note) == ABSTRACT


def test_crossref_abstract_beats_openalex(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "Crossref Has Abstract Study", abstract=JATS)
    oa(ctx).works[D1] = wk(D1, "x", source="openalex", abstract=ABSTRACT + " different")
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]))
    assert oa(ctx).calls == []
    assert "different" not in abstract_text(note_of(ctx, rep.created[0].citekey))


def test_short_abstract_counts_as_missing(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "Short Abstract Study", abstract="<jats:p>Too short.</jats:p>")
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=False)
    assert rep.created[0].note_basis == "metadata"


def test_no_abstract_with_notes_gives_metadata_basis_and_empty_sections(
    ctx: ServiceContext,
) -> None:
    cr(ctx).works[D1] = wk(D1, "No Abstract Anywhere Study")
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=True)
    c = rep.created[0]
    assert c.note_basis == "metadata"
    note = note_of(ctx, c.citekey)
    assert all(s.content == "" for s in note.sections)
    assert "摘要" not in [s.heading for s in note.sections]
    assert note.paper.tags == ["电催化"]  # LLM 仍用来定标签与 citekey
    assert "没有摘要，只按标题判断" in llm(ctx).calls[0][1]


# ---- 核对：文件条目 ----


def test_file_without_doi_makes_no_network_calls_and_no_llm(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    src = bibfile(tmp_path, entry("a", "Fictional Study of Oxide Stability", abstract=ABSTRACT,
                                  extra="  keywords = {oxide; stability; Oxide},"))  # fmt: skip
    _, rep = go(ctx, src)
    assert cr(ctx).calls == [] and oa(ctx).calls == [] and llm(ctx).calls == []
    c = rep.created[0]
    assert c.citekey == "2022-JMS-Fictional-Study-Oxide-Stability"
    note = note_of(ctx, c.citekey)
    assert note.paper.note_basis == "metadata"  # 没调 LLM：即便有摘要也是 metadata
    assert note.paper.tags == [] and note.paper.keywords == ["oxide", "stability"]
    assert abstract_text(note) == ABSTRACT
    assert ctx.vocab.journal_abbr("Journal of Membrane Science") == "JMS"


def test_file_doi_verified_uses_crossref_and_fills_gaps(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    cr(ctx).works[D1] = wk(D1, "Fictional Study of Oxide Stability", volume="99")
    src = bibfile(
        tmp_path,
        entry("a", "Fictional study of oxide stability.", doi=D1, abstract=ABSTRACT,
              journal="Wrong Journal Name", extra="  keywords = {oxide; stability},"),
    )  # fmt: skip
    _, rep = go(ctx, src)
    p = note_of(ctx, rep.created[0].citekey).paper
    assert p.journal == "Journal of Fictional Studies" and p.volume == "99"
    assert p.doi == D1 and p.keywords == ["oxide", "stability"]
    assert abstract_text(note_of(ctx, p.citekey)) == ABSTRACT  # 查到的没有，补文件的
    assert oa(ctx).calls == []


def test_file_doi_title_mismatch_opens_meta_check(ctx: ServiceContext, tmp_path: Path) -> None:
    cr(ctx).works[D1] = wk(D1, "A Completely Different Paper About Batteries")
    src = bibfile(
        tmp_path, entry("a", "Fictional Study of Oxide Stability", doi=D1, abstract=ABSTRACT)
    )
    _, rep = go(ctx, src)
    assert rep.created == [] and len(rep.reviews) == 1
    item = ctx.state.review_get(rep.reviews[0].item_id)
    assert item is not None and item.kind == "meta_check" and item.status == "open"
    pl = item.payload
    assert pl["reason"] == "doi_mismatch" and pl["write_notes"] is False
    assert pl["candidate"]["title"] == "Fictional Study of Oxide Stability"
    assert pl["found"]["title"] == "A Completely Different Paper About Batteries"
    assert pl["found"]["abstract"] == ABSTRACT  # 查到的没有摘要，补文件的
    assert 0 <= pl["similarity"] < 0.9
    assert ctx.index.find_by_doi(D1) == []  # 没建条目


@pytest.mark.parametrize("why", ["missing", "error"])
def test_file_doi_unverifiable_keeps_doi_with_warning(
    ctx: ServiceContext, tmp_path: Path, why: str
) -> None:
    if why == "error":
        cr(ctx).works[D1] = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "断网")
        oa(ctx).works[D1] = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "断网")
    src = bibfile(tmp_path, entry("a", "Fictional Study of Oxide Stability", doi=D1))
    _, rep = go(ctx, src)
    c = rep.created[0]
    assert note_of(ctx, c.citekey).paper.doi == D1
    assert any("DOI 未核实" in w for w in c.warnings)
    assert rep.failed == []


def test_resume_does_not_open_a_second_review(ctx: ServiceContext, tmp_path: Path) -> None:
    cr(ctx).works[D1] = wk(D1, "A Completely Different Paper About Batteries")
    src = bibfile(tmp_path, entry("a", "Fictional Study of Oxide Stability", doi=D1))
    plan = plan_ingest_meta(ctx, src)
    plan_file = ctx.library.state_dir / "cache" / "meta" / f"{plan.plan_id}.json"
    saved = plan_file.read_bytes()
    params = IngestMetaParams(plan_id=plan.plan_id)
    rep1 = im.run_ingest_meta(ctx, params, NullJob())
    plan_file.write_bytes(saved)  # 模拟取消后保留下来的计划，再续跑一次
    rep2 = im.run_ingest_meta(ctx, params, NullJob())
    assert rep1.reviews[0].item_id == rep2.reviews[0].item_id
    assert len(ctx.state.review_list(status="open", kind="meta_check")) == 1


# ---- 查重 ----


def test_title_duplicate_in_library_without_doi(ctx: ServiceContext, tmp_path: Path) -> None:
    src = bibfile(tmp_path, entry("a", "Layered oxide transport properties", journal="Science"))
    _, rep = go(ctx, src)
    assert rep.created == [] and len(rep.duplicates) == 1
    d = rep.duplicates[0]
    assert d.layer == "title" and d.match == "2021-Science-Layered-Oxide-Transport"


def test_suspect_duplicate_opens_review(ctx: ServiceContext) -> None:
    # 标题与库内 2022-Nature-Hybrid-Membrane-Design 相同，但 DOI 不同且 Crossref 无法核实两边
    cr(ctx).works[D1] = wk(D1, "Hybrid membrane design for ion transport in aqueous systems")
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]), write_notes=False)
    assert rep.created == [] and len(rep.reviews) == 1
    assert rep.reviews[0].reason == "suspect_duplicate"
    item = ctx.state.review_get(rep.reviews[0].item_id)
    assert item is not None
    assert item.payload["reason"] == "suspect_duplicate"
    assert item.payload["match"]["citekey"] == "2022-Nature-Hybrid-Membrane-Design"
    assert item.payload["candidate"]["doi"] == D1 and "found" not in item.payload


def test_duplicate_in_batch_keeps_first(ctx: ServiceContext, tmp_path: Path) -> None:
    src = bibfile(
        tmp_path,
        entry("a", "Fictional Batch Twin Study of Things"),
        entry("b", "Fictional batch twin study of things!", journal="Other Journal"),
        entry("c", "Something Entirely Else About Fictional Membranes"),
    )
    _, rep = go(ctx, src)
    assert [c.key for c in rep.created] == ["file:1", "file:3"]
    assert len(rep.duplicates) == 1
    assert rep.duplicates[0].key == "file:2" and rep.duplicates[0].layer == "batch"
    assert rep.duplicates[0].match is None


def test_library_duplicate_detected_at_run_time_skips_network(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    # 计划之后、执行之前，另一路把同 DOI 条目建了：任务按本地 DOI 判重复，不再发请求
    plan = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=[D1, D2]))
    cr(ctx).works[D2] = wk(D2, "Second Fictional Study of Things")
    im.create_entry(
        ctx, im.MetaCandidate(key="x", origin="doi", title="Already There", doi=D1, year=2020), None
    )
    rec = apply_ingest_meta(ctx, plan.plan_id, write_notes=False)
    rep = MetaIngestReport.model_validate(rec.result)
    assert [d.key for d in rep.duplicates] == [f"doi:{D1}"] and rep.duplicates[0].layer == "doi"
    assert cr(ctx).calls == [D2]
    assert len(rep.created) == 1


# ---- citekey 与缩写回退（第 4.1 节） ----


def test_abbr_fallbacks(ctx: ServiceContext, tmp_path: Path) -> None:
    cr(ctx).works[D1] = wk(D1, "Crossref Short Name Study", journal="Journal of Imaginary Things",
                            short="J. Imag. Things")  # fmt: skip
    src = bibfile(
        tmp_path,
        entry("a", "Vocabulary Journal Study of Things", journal="Advanced Materials"),
        entry(
            "b",
            "Conference Style Study of Things",
            typ="inproceedings",
            journal="Proceedings of Fictional Conf",
        ),  # fmt: skip
        entry("c", "Initials Study of Fictional Things", journal="Journal of Membrane Science"),
        entry("d", "Two Word Journal Study of Things", journal="Nature Fictional"),
        entry("h", "Mononym Journal Experiments With Gels", journal="Fictionica"),
        entry("e", "Crossref Short Name Study", doi=D1, journal="Journal of Imaginary Things"),
        entry("f", "Absent Venue Experiments On Fictional Gels", journal=None),
        entry("g", "Undated Computation Of Imaginary Lattices", year=None),
    )
    _, rep = go(ctx, src)
    cks = {c.key: c.citekey for c in rep.created}
    assert cks["file:1"] == "2022-AdvMater-Vocabulary-Journal-Study-Things"
    assert cks["file:2"] == "2022-Conf-Conference-Style-Study-Things"
    assert cks["file:3"] == "2022-JMS-Initials-Study-Fictional-Things"
    assert cks["file:4"] == "2022-NF-Two-Word-Journal-Study-Things"
    assert cks["file:5"] == "2022-Fictionica-Mononym-Journal-Experiments-Gels"
    assert cks["file:6"].startswith("2022-JImagThings-")
    assert cks["file:7"] == "2022-unknown-Absent-Venue-Experiments-Fictional-Gels"
    assert cks["file:8"] == "unknown-JMS-Undated-Computation-Imaginary-Lattices"
    j = {x.name: x for x in ctx.vocab.journals}
    assert j["Journal of Membrane Science"].unreviewed is True


def test_abbr_conflict_writes_unknown_with_warning(ctx: ServiceContext, tmp_path: Path) -> None:
    src = bibfile(
        tmp_path,
        entry("a", "Zirconia Sintering Kinetics Study", journal="Journal of Membrane Science"),
        entry("b", "Perovskite Annealing Dynamics Survey", journal="Journal of Materials Science"),
    )
    _, rep = go(ctx, src)
    a, b = rep.created
    assert "-JMS-" in a.citekey and "-unknown-" in b.citekey
    assert any("已被别的期刊占用" in w for w in b.warnings) and rep.failed == []
    assert ctx.vocab.journal_abbr("Journal of Materials Science") is None  # 不收编


def test_llm_entry_type_only_switches_between_article_and_review(
    ctx: ServiceContext, tmp_path: Path
) -> None:
    ctx.llm = MetaLLM(entry_type="review")  # type: ignore[assignment]
    src = bibfile(
        tmp_path,
        entry("a", "Article That The Model Calls Review", abstract=ABSTRACT),
        entry(
            "b",
            "Conference Paper That Stays Conference",
            typ="inproceedings",
            journal="Proceedings of X",
            abstract=ABSTRACT,
        ),  # fmt: skip
    )
    _, rep = go(ctx, src, write_notes=True)
    types = {c.key: note_of(ctx, c.citekey).paper.entry_type.value for c in rep.created}
    assert types == {"file:1": "review", "file:2": "conference"}
    assert any("-Conf-" in c.citekey for c in rep.created)


def test_webpage_record(ctx: ServiceContext, tmp_path: Path) -> None:
    src = bibfile(
        tmp_path,
        "@online{w1, title = {A Fictional Web Page}, url = {https://example.org/a},"
        " urldate = {2026-01-02}}\n",
        "@online{w2, title = {Another Fictional Web Page}, url = {https://example.org/b}}\n",
    )
    _, rep = go(ctx, src)
    w1, w2 = (note_of(ctx, c.citekey).paper for c in rep.created)
    assert w1.entry_type.value == "webpage" and w1.url == "https://example.org/a"
    assert w1.accessed == date(2026, 1, 2)
    assert w2.accessed == date.today()
    assert any("没有访问日期" in w for w in rep.created[1].warnings)
    assert cr(ctx).calls == []
    # 再导一次：网址已在库
    plan = plan_ingest_meta(ctx, src)
    assert [i.verdict for i in plan.items] == ["duplicate", "duplicate"]


# ---- 查新候选 ----


def test_hit_ingest_marks_hit_in_library(ctx: ServiceContext) -> None:
    run = ctx.state.discovery_run_create("f", "backfill", None, None, {}).id
    ctx.state.discovery_hits_put(
        run,
        [hit(run, "h1", title="Fictional Hit Study of Oxides", doi=D1, year=2024,
             journal="Nature", authors=["Ann Author"], abstract=ABSTRACT)],
    )  # fmt: skip
    cr(ctx).works[D1] = wk(D1, "Fictional Hit Study of Oxides", year=2024, journal="Nature",
                            volume="640", pages="1-9", work_type="journal-article")  # fmt: skip
    _, rep = go(ctx, HitSource(kind="hit", run_id=run, keys=["h1"]))
    c = rep.created[0]
    p = note_of(ctx, c.citekey).paper
    assert c.citekey.startswith("2024-Nature-") and p.volume == "640"
    assert p.authors == ["Ada Lovelace", "Fictional Group"]  # Crossref 补作者
    assert c.note_basis == "abstract" and cr(ctx).calls == [D1] and oa(ctx).calls == []
    h = ctx.state.discovery_hits_list(run)[0]
    assert h.status == "in_library" and h.matched_citekey == c.citekey
    assert h.matched_by == "meta_ingest"


def test_hit_without_doi_and_crossref_mismatch_keeps_hit_data(ctx: ServiceContext) -> None:
    run = ctx.state.discovery_run_create("f", "backfill", None, None, {}).id
    ctx.state.discovery_hits_put(
        run,
        [
            hit(run, "h1", title="Fictional No Doi Hit About Things", year=2023, journal="Nature"),
            hit(run, "h2", title="Fictional Hit With Odd Crossref Title", doi=D2, year=2023,
                journal="Nature"),
        ],
    )  # fmt: skip
    cr(ctx).works[D2] = wk(D2, "Totally Unrelated Crossref Title About Batteries")
    _, rep = go(ctx, HitSource(kind="hit", run_id=run, keys=["h1", "h2"]), write_notes=False)
    assert cr(ctx).calls == [D2]
    titles = sorted(note_of(ctx, c.citekey).paper.title for c in rep.created)
    assert titles == [
        "Fictional Hit With Odd Crossref Title",
        "Fictional No Doi Hit About Things",
    ]
    assert any("Crossref 记录的标题与查新候选不一致" in w for c in rep.created for w in c.warnings)


def test_hit_duplicate_at_run_time_marks_in_library(ctx: ServiceContext) -> None:
    run = ctx.state.discovery_run_create("f", "backfill", None, None, {}).id
    ctx.state.discovery_hits_put(
        run, [hit(run, "h1", title="Layered oxide transport properties", year=2021)]
    )
    _, rep = go(ctx, HitSource(kind="hit", run_id=run, keys=["h1"]), write_notes=False)
    assert rep.created == [] and rep.duplicates[0].layer == "title"
    h = ctx.state.discovery_hits_list(run)[0]
    assert h.status == "in_library" and h.matched_citekey == "2021-Science-Layered-Oxide-Transport"


# ---- 失败、取消、续跑 ----


def test_llm_failure_is_failed_and_creates_nothing(ctx: ServiceContext) -> None:
    ctx.llm = MetaLLM(fail=PaperNestError(ErrorCode.EXTERNAL_SERVICE, "LLM 超时"))  # type: ignore[assignment]
    cr(ctx).works[D1] = wk(D1, "Fictional Study Whose Llm Fails", abstract=ABSTRACT)
    before = set(ctx.library.known_citekeys())
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1]))
    assert rep.created == [] and [f.key for f in rep.failed] == [f"doi:{D1}"]
    assert "LLM 超时" in rep.failed[0].reason
    assert set(ctx.library.known_citekeys()) == before and ctx.state.triage_list() == []


def test_unexpected_exception_is_failed_not_fatal(ctx: ServiceContext) -> None:
    ctx.llm = MetaLLM(fail=ValueError("坏回复"))  # type: ignore[assignment]
    cr(ctx).works[D1] = wk(D1, "Fictional Study With Bad Reply", abstract=ABSTRACT)
    cr(ctx).works[D2] = wk(D2, "Fictional Study Two", abstract=ABSTRACT)
    _, rep = go(ctx, DoiSource(kind="doi", dois=[D1, D2]))
    assert len(rep.failed) == 2 and rep.created == []


def test_missing_llm_key_fails_job_before_any_work(ctx: ServiceContext) -> None:
    ctx.llm = None
    plan = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=[D1]))
    rec = apply_ingest_meta(ctx, plan.plan_id)
    assert rec.status == "failed" and rec.error is not None
    assert rec.error["code"] == ErrorCode.CREDENTIALS_MISSING.value
    assert cr(ctx).calls == []
    # 不写笔记的话不需要密钥
    rec = apply_ingest_meta(ctx, plan.plan_id, write_notes=False)
    assert rec.status == "succeeded"


class _CancelAt(NullJob):
    def __init__(self, at: int) -> None:
        self.n = 0
        self.at = at

    def check_cancelled(self) -> None:
        self.n += 1
        if self.n == self.at:
            raise PaperNestError(ErrorCode.CANCELLED, "已取消")


def test_cancel_keeps_plan_and_resume_skips_created(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "First Fictional Study of Things", abstract=ABSTRACT)
    cr(ctx).works[D2] = wk(D2, "Second Distinct Study of Membranes", abstract=ABSTRACT)
    plan = plan_ingest_meta(ctx, DoiSource(kind="doi", dois=[D1, D2]), write_notes=False)
    params = IngestMetaParams(plan_id=plan.plan_id, write_notes=False)
    with pytest.raises(PaperNestError) as ei:
        im.run_ingest_meta(ctx, params, _CancelAt(2))
    assert ei.value.code == ErrorCode.CANCELLED
    assert len(ctx.index.find_by_doi(D1)) == 1 and ctx.index.find_by_doi(D2) == []
    assert (ctx.library.state_dir / "cache" / "meta" / f"{plan.plan_id}.json").is_file()
    cr(ctx).calls.clear()
    rep = im.run_ingest_meta(ctx, params, NullJob())
    assert [d.key for d in rep.duplicates] == [f"doi:{D1}"]
    assert [c.key for c in rep.created] == [f"doi:{D2}"]
    assert cr(ctx).calls == [D2]  # 已建的不再发请求
    assert not (ctx.library.state_dir / "cache" / "meta" / f"{plan.plan_id}.json").exists()


def test_selected_subset_only(ctx: ServiceContext) -> None:
    cr(ctx).works[D1] = wk(D1, "First Fictional Study of Things")
    cr(ctx).works[D2] = wk(D2, "Second Distinct Study of Membranes")
    _, rep = go(
        ctx, DoiSource(kind="doi", dois=[D1, D2]), selected=[f"doi:{D2}"], write_notes=False
    )
    assert [c.key for c in rep.created] == [f"doi:{D2}"] and cr(ctx).calls == [D2]


def test_selected_invalid_or_duplicate_items_are_reported_not_processed(
    ctx: ServiceContext,
) -> None:
    src = DoiSource(kind="doi", dois=["bad-doi", "10.1000/fix.0001"])
    plan = plan_ingest_meta(ctx, src)
    rec = apply_ingest_meta(ctx, plan.plan_id, [i.key for i in plan.items], write_notes=False)
    rep = MetaIngestReport.model_validate(rec.result)
    assert len(rep.invalid) == 1 and len(rep.duplicates) == 1 and rep.created == []
    assert cr(ctx).calls == []
