from __future__ import annotations

from pathlib import Path

import pytest

from papernest.adapters.base import TitleMatch, WorkMeta
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.services.context import ServiceContext
from papernest.services.enrich import apply_enrich, plan_enrich
from papernest.services.jobs import ConsoleJob

NICKEL = "2023-JACS-Nickel-Catalyst-Selective"  # 有 doi 与 volume
SOLID = "2020-NatEnergy-Solid-State-Battery"  # 有 doi，卷期页空
SPARSE = "unknown-unknown-Sparse-Record"  # 无 doi
LAYERED = "2021-Science-Layered-Oxide-Transport"  # 无 doi，有 volume


def work(title: str, doi: str | None, **kw: str | None) -> WorkMeta:
    return WorkMeta(source="crossref", title=title, doi=doi, work_type="journal-article", **kw)


class FakeCrossref:
    def __init__(self) -> None:
        self.by: dict[str, WorkMeta | Exception | None] = {}
        self.search: dict[str, TitleMatch | None] = {}
        self.calls: list[str] = []

    def by_doi(self, doi: str) -> WorkMeta | None:
        self.calls.append(doi)
        v = self.by.get(doi)
        if isinstance(v, Exception):
            raise v
        return v

    def search_title(self, title: str, *, threshold: float) -> TitleMatch | None:
        self.calls.append(title)
        return self.search.get(title)


@pytest.fixture
def ctx(small_lib_path: Path):  # type: ignore[no-untyped-def]
    c = ServiceContext.open(small_lib_path)
    c.crossref = FakeCrossref()
    yield c
    c.close()


def fake(ctx: ServiceContext) -> FakeCrossref:
    assert isinstance(ctx.crossref, FakeCrossref)
    return ctx.crossref


def note_of(ctx: ServiceContext, ck: str):  # type: ignore[no-untyped-def]
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


def test_fills_only_null_fields(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = work(
        "Solid-state battery interfaces", "10.1000/fix.0009", volume="7", issue="2", pages="1-9"
    )
    plan = plan_enrich(ctx, [SOLID])
    assert plan.skipped == [] and len(plan.changes) == 1
    ch = plan.changes[0]
    assert ch.fields == {"volume": (None, "7"), "issue": (None, "2"), "pages": (None, "1-9")}
    assert ch.similarity == 1.0 and ch.source_doi == "10.1000/fix.0009"


def test_existing_value_kept_unless_overwrite(ctx: ServiceContext) -> None:
    title = note_of(ctx, NICKEL).paper.title
    p = note_of(ctx, NICKEL).paper
    fake(ctx).by[p.doi or ""] = work(title, p.doi, volume="999", issue="5")
    plan = plan_enrich(ctx, [NICKEL])
    assert all("volume" not in c.fields for c in plan.changes)  # 已有值不动
    plan2 = plan_enrich(ctx, [NICKEL], overwrite=True)
    assert plan2.changes[0].fields["volume"] == (p.volume, "999")


def test_title_mismatch_proposes_nothing(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = work(
        "A totally different paper", "10.1000/fix.0009", volume="1"
    )
    plan = plan_enrich(ctx, [SOLID])
    assert plan.changes == []
    assert plan.skipped[0].reason == "title_mismatch"


def test_no_doi_and_find_doi(ctx: ServiceContext) -> None:
    plan = plan_enrich(ctx, [SPARSE])
    assert [s.reason for s in plan.skipped] == ["no_doi"] and fake(ctx).calls == []
    title = note_of(ctx, SPARSE).paper.title
    fake(ctx).search[title] = TitleMatch(
        work=work(title, "10.5555/found.1", volume="3", pages="5-6"), similarity=0.97
    )
    plan2 = plan_enrich(ctx, [SPARSE], find_doi=True)
    ch = plan2.changes[0]
    assert ch.fields["doi"] == (None, "10.5555/found.1") and ch.fields["volume"] == (None, "3")
    assert ch.similarity == 0.97
    # 查不到
    fake(ctx).search.clear()
    assert plan_enrich(ctx, [SPARSE], find_doi=True).skipped[0].reason == "not_found"


def test_find_doi_does_not_touch_existing_doi(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = work(
        "Solid-state battery interfaces", "10.5555/other", volume="7"
    )
    ch = plan_enrich(ctx, [SOLID], find_doi=True).changes[0]
    assert "doi" not in ch.fields


def test_not_found_and_nothing_to_fill(ctx: ServiceContext) -> None:
    assert plan_enrich(ctx, [SOLID]).skipped[0].reason == "not_found"  # by_doi → None
    fake(ctx).by["10.1000/fix.0009"] = work("Solid-state battery interfaces", "10.1000/fix.0009")
    assert plan_enrich(ctx, [SOLID]).skipped[0].reason == "nothing_to_fill"


def test_network_error_continues(ctx: ServiceContext) -> None:
    f = fake(ctx)
    f.by["10.1000/fix.0009"] = PaperNestError(ErrorCode.EXTERNAL_SERVICE, "boom")
    f.by["10.1000/fix.0003"] = work(
        "Copper-silver interface engineering", "10.1000/fix.0003", volume="4"
    )
    plan = plan_enrich(ctx, [SOLID, "2022-AdvMater-Copper-Silver-Interface"])
    assert [s.reason for s in plan.skipped] == ["network_error"]
    assert [c.citekey for c in plan.changes] == ["2022-AdvMater-Copper-Silver-Interface"]


def test_other_errors_propagate(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = PaperNestError(ErrorCode.CREDENTIALS_MISSING, "x")
    with pytest.raises(PaperNestError):
        plan_enrich(ctx, [SOLID])


def test_unknown_citekey_and_all(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        plan_enrich(ctx, ["2099-Nature-Nothing-Here"])
    assert ei.value.code == ErrorCode.CITEKEY_NOT_FOUND
    plan = plan_enrich(ctx, None)  # 全库；无回放数据 → 有 DOI 的都是 not_found，无 DOI 的 no_doi
    assert len(plan.skipped) == len(ctx.library.list_citekeys())


def test_cancel(ctx: ServiceContext) -> None:
    job = ConsoleJob(quiet=True)
    job.cancel()
    with pytest.raises(PaperNestError) as ei:
        plan_enrich(ctx, [SOLID], job=job)
    assert ei.value.code == ErrorCode.CANCELLED


def test_apply_writes_updates_index_and_keeps_body(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = work(
        "Solid-state battery interfaces", "10.1000/fix.0009", volume="7", issue="2", pages="1-9"
    )
    path = ctx.library.note_path(SOLID)
    body_before = path.read_bytes().split(b"\n---\n", 1)[1]
    ctx.index.sync()
    res = apply_enrich(ctx, plan_enrich(ctx, [SOLID]))
    assert res.written == [SOLID] and res.failed == []
    p = note_of(ctx, SOLID).paper
    assert (p.volume, p.issue, p.pages) == ("7", "2", "1-9")
    assert path.read_bytes().split(b"\n---\n", 1)[1] == body_before
    row = ctx.index.get(SOLID)
    assert row is not None and row.volume == "7"


def test_apply_skips_when_edited_meanwhile(ctx: ServiceContext) -> None:
    fake(ctx).by["10.1000/fix.0009"] = work(
        "Solid-state battery interfaces", "10.1000/fix.0009", volume="7", pages="1-9"
    )
    plan = plan_enrich(ctx, [SOLID])
    note = note_of(ctx, SOLID)
    from papernest.core.note_io import write_note

    edited = note.model_copy(update={"paper": note.paper.model_copy(update={"volume": "88"})})
    write_note(ctx.library.note_path(SOLID), edited)
    res = apply_enrich(ctx, plan)
    assert res.written == [] and res.failed[0].citekey == SOLID
    assert res.failed[0].reason == "changed"
    assert note_of(ctx, SOLID).paper.volume == "88" and note_of(ctx, SOLID).paper.pages is None


# ---- 期刊缩写回填 ----

COPPER = "2022-AdvMater-Copper-Silver-Interface"
SOLID_DOI = "10.1000/fix.0009"
COPPER_DOI = "10.1000/fix.0003"
SOLID_TITLE = "Solid-state battery interfaces"
COPPER_TITLE = "Copper-silver interface engineering"


def _journal_name(ctx: ServiceContext, ck: str) -> str:
    j = note_of(ctx, ck).paper.journal
    assert j
    return j


def _entry(ctx: ServiceContext, ck: str):  # type: ignore[no-untyped-def]
    e = ctx.vocab.journal(_journal_name(ctx, ck))
    assert e is not None
    return e


def test_journal_abbr_planned_and_applied(ctx: ServiceContext) -> None:
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short="Nat. Energy")
    plan = plan_enrich(ctx, [SOLID])
    entry = _entry(ctx, SOLID)
    assert [(a.journal, a.iso_abbr) for a in plan.journal_abbrs] == [(entry.name, "Nat. Energy")]
    res = apply_enrich(ctx, plan)
    assert [a.iso_abbr for a in res.journal_abbrs] == ["Nat. Energy"]
    assert ctx.vocab.journal(entry.name).iso_abbr == "Nat. Energy"  # type: ignore[union-attr]
    # 已落盘：重新加载词表能读到
    from papernest.core.vocab import Vocab

    reloaded = Vocab.load(ctx.library.root / "vocab")
    assert reloaded.journal(entry.name).iso_abbr == "Nat. Energy"  # type: ignore[union-attr]


def test_journal_abbr_planned_even_when_nothing_else_to_fill(ctx: ServiceContext) -> None:
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, journal_short="Nat. Energy")
    plan = plan_enrich(ctx, [SOLID])
    assert plan.changes == [] and len(plan.journal_abbrs) == 1
    res = apply_enrich(ctx, plan)
    assert len(res.journal_abbrs) == 1


def test_existing_iso_abbr_not_overwritten(ctx: ServiceContext) -> None:
    _entry(ctx, SOLID).iso_abbr = "Mine"
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short="Nat. Energy")
    plan = plan_enrich(ctx, [SOLID])
    assert plan.journal_abbrs == []
    # 计划生成后词表才被填上：apply 也不覆盖
    _entry(ctx, SOLID).iso_abbr = None
    plan = plan_enrich(ctx, [SOLID])
    _entry(ctx, SOLID).iso_abbr = "Mine"
    res = apply_enrich(ctx, plan)
    assert res.journal_abbrs == [] and _entry(ctx, SOLID).iso_abbr == "Mine"


def test_journal_without_entry_not_created(ctx: ServiceContext) -> None:
    name = _entry(ctx, SOLID).name
    ctx.vocab.journals = [j for j in ctx.vocab.journals if j.name != name]
    ctx.vocab._reindex()  # type: ignore[reportPrivateUsage]
    n = len(ctx.vocab.journals)
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short="Nat. Energy")
    plan = plan_enrich(ctx, [SOLID])
    assert plan.journal_abbrs == []
    apply_enrich(ctx, plan)
    assert len(ctx.vocab.journals) == n


def test_short_equal_to_full_name_not_filled(ctx: ServiceContext) -> None:
    name = _entry(ctx, SOLID).name
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short=name.upper())
    assert plan_enrich(ctx, [SOLID]).journal_abbrs == []
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short=" ")
    assert plan_enrich(ctx, [SOLID]).journal_abbrs == []


def test_same_journal_recorded_once_majority_wins(ctx: ServiceContext) -> None:
    # 把两篇的期刊都指到同一词表条目：用别名查找，造出同刊多篇
    a, b = _entry(ctx, SOLID), _entry(ctx, COPPER)
    a.aliases.append(_journal_name(ctx, COPPER))
    ctx.vocab._reindex()  # type: ignore[reportPrivateUsage]
    assert ctx.vocab.journal(_journal_name(ctx, COPPER)) is a and a is not b
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, journal_short="X. A")
    fake(ctx).by[COPPER_DOI] = work(COPPER_TITLE, COPPER_DOI, journal_short="X. B")
    plan = plan_enrich(ctx, [SOLID, COPPER])
    assert [(x.journal, x.iso_abbr) for x in plan.journal_abbrs] == [
        (a.name, "X. A")
    ]  # 平局取第一次
    pull = plan_enrich(ctx, [SOLID, COPPER, SOLID])
    assert pull.journal_abbrs[0].iso_abbr == "X. A"
    fake(ctx).by[COPPER_DOI] = work(COPPER_TITLE, COPPER_DOI, journal_short="X. B")
    plan3 = plan_enrich(ctx, [COPPER, SOLID, COPPER])
    assert plan3.journal_abbrs[0].iso_abbr == "X. B"  # 多数


def test_non_iso_short_titles_rejected(ctx: ServiceContext) -> None:
    # 真实验收：Wiley 的 short-container-title 不是 ISO 4 缩写
    for bad in ("Adv Funct Materials", "Angew Chem Int Ed"):
        fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short=bad)
        assert plan_enrich(ctx, [SOLID]).journal_abbrs == []


def test_looks_like_iso_abbr() -> None:
    from papernest.services.enrich import looks_like_iso_abbr

    assert looks_like_iso_abbr("ACS Catal.", "ACS Catalysis")
    assert looks_like_iso_abbr("2D Mater.", "2D Materials")
    assert not looks_like_iso_abbr("Angew Chem Int Ed", "Angewandte Chemie International Edition")
    assert not looks_like_iso_abbr("Advanced Energy Materials", "Adv. Energy Mater.")
    assert not looks_like_iso_abbr("", "X")


def test_add_iso_periods() -> None:
    from papernest.services.enrich import add_iso_periods

    assert add_iso_periods("Nat Catal", "Nature Catalysis") == "Nat. Catal."
    assert (
        add_iso_periods("Angew Chem Int Ed", "Angewandte Chemie International Edition")
        == "Angew. Chem. Int. Ed."
    )
    assert add_iso_periods("Sci Rep", "Scientific Reports") == "Sci. Rep."
    assert add_iso_periods("Nature Chem", "Nature Chemistry") == "Nature Chem."
    assert add_iso_periods("ACS Catal.", "ACS Catalysis") == "ACS Catal."  # 已有句点不动
    # Wiley 截断：长词原样未缩 → 原样返回（随后被拒）
    assert add_iso_periods("Adv Funct Materials", "Advanced Functional Materials") == (
        "Adv Funct Materials"
    )
    assert add_iso_periods(
        "Intl J of Energy Research", "International Journal of Energy Research"
    ) == ("Intl J of Energy Research")


def test_periodless_crossref_short_gets_periods(ctx: ServiceContext) -> None:
    fake(ctx).by[SOLID_DOI] = work(SOLID_TITLE, SOLID_DOI, volume="7", journal_short="Nat Energy")
    abbrs = plan_enrich(ctx, [SOLID]).journal_abbrs
    assert [a.iso_abbr for a in abbrs] == ["Nat. Energy"]
