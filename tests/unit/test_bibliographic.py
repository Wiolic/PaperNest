from __future__ import annotations

from datetime import date
from pathlib import Path

import httpx
import pytest

from papernest.adapters.base import AuthorName
from papernest.adapters.crossref import CrossrefApi, select_year
from papernest.adapters.http import HttpClient
from papernest.adapters.openalex import OpenAlexApi, restore_abstract
from papernest.adapters.unpaywall import UnpaywallApi
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi
from tests.helpers.replay import ReplayTransport, SequenceTransport, load_replay


def client(tr: httpx.BaseTransport) -> HttpClient:
    return HttpClient(
        cache_dir=None,
        transport=tr,
        min_interval={"api.crossref.org": 0, "api.openalex.org": 0, "api.unpaywall.org": 0},
        sleep=lambda s: None,
    )


def test_crossref_title_html_tags_stripped_on_ingest() -> None:
    w = CrossrefApi(client(load_replay("crossref"))).by_doi("10.5555/abc.2024.001")
    assert w is not None
    assert w.title == "Hybrid Membrane Design for Electrolysis"
    assert w.abstract == "An abstract here."


def test_crossref_fields() -> None:
    w = CrossrefApi(client(load_replay("crossref"))).by_doi("https://doi.org/10.5555/ABC.2024.001")
    assert w is not None
    assert w.source == "crossref" and w.doi == "10.5555/abc.2024.001"
    assert w.authors == [
        AuthorName(given="Ada", family="Lovelace"),
        AuthorName(literal="Fictional Consortium"),
    ]
    assert [a.display() for a in w.authors] == ["Ada Lovelace", "Fictional Consortium"]
    assert (w.journal, w.journal_short) == ("Journal of Imaginary Chemistry", "J. Imag. Chem.")
    assert (w.volume, w.issue, w.pages, w.year) == ("12", "3", "101-110", 2024)
    assert w.work_type == "journal-article" and w.issn == ["1234-5678"]


def test_crossref_article_number_and_year_not_from_created() -> None:
    w = CrossrefApi(client(load_replay("crossref"))).by_doi("10.5555/num.2024.9")
    assert w is not None and w.pages == "e0042" and w.year == 2022


def test_year_selection_consistent_across_ingest_and_discovery() -> None:
    msg = {
        "created": {"date-parts": [[2019]]},
        "published-online": {"date-parts": [[2021]]},
        "issued": {"date-parts": [[2020]]},
    }
    assert select_year(msg) == 2021
    assert select_year({"published-print": {"date-parts": [[2022]]}, **msg}) == 2022
    assert select_year({"created": {"date-parts": [[2019]]}}) is None
    assert select_year({"issued": {"date-parts": [[None]]}}) is None


def test_crossref_by_doi_missing_and_invalid() -> None:
    api = CrossrefApi(client(load_replay("crossref")))
    assert api.by_doi("10.5555/missing.1") is None
    assert api.by_doi("n/a") is None  # 占位值不发请求


def test_crossref_adopts_only_journal_articles() -> None:
    api = CrossrefApi(client(load_replay("crossref")))
    m = api.search_title("Hybrid Membrane Design for Electrolysis", threshold=0.9)
    assert m is not None and m.work.work_type == "journal-article"
    assert m.work.doi == "10.5555/abc.2024.001"
    assert api.search_title("Only Preprints Exist Here", threshold=0.9) is None


def test_crossref_search_below_threshold_and_missing_title() -> None:
    api = CrossrefApi(client(load_replay("crossref")))
    assert api.search_title("Completely Unrelated Query Words", threshold=0.9) is None
    assert api.search_title("unknown", threshold=0.9) is None


def test_crossref_network_failure_propagates() -> None:
    api = CrossrefApi(client(SequenceTransport([httpx.Response(503)] * 4)))
    with pytest.raises(PaperNestError) as ei:
        api.by_doi("10.5555/x")
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE


def test_doi_normalization_for_candidates(small_lib_path: Path) -> None:
    w = OpenAlexApi(client(load_replay("openalex"))).work_by_doi("10.5555/oa.2024.1")
    assert w is not None and w.doi == "10.5555/oa.2024.1"
    assert normalize_doi("https://doi.org/10.5555/OA.2024.1.") == "10.5555/oa.2024.1"
    # 贴 DOI 列表（规格 08 第 5.3 节）：前缀、尾标点、URL 编码都归一到同一个 DOI
    from papernest.services.acquire import wanted_from_dois
    from papernest.services.context import ServiceContext

    ctx = ServiceContext.open(small_lib_path)
    res = wanted_from_dois(
        ctx,
        [
            "https://doi.org/10.5555/OA.2024.1.",
            "doi:10.5555/oa.2024.1,",
            "10.5555%2Foa.2024.1",
            "10.5555/b.2)",
        ],
    )
    assert [x.doi for x in res.added] == ["10.5555/oa.2024.1", "10.5555/b.2"]
    assert res.invalid == []


def test_openalex_work_conversion() -> None:
    w = OpenAlexApi(client(load_replay("openalex"))).work_by_doi("10.5555/OA.2024.1")
    assert w is not None
    assert w.source == "openalex" and w.title == "An Open Work" and w.year == 2024
    assert w.authors == [AuthorName(literal="Grace Hopper")]
    assert (w.volume, w.issue, w.pages) == ("5", "2", "10-20")
    assert w.abstract == "Hello world big world"
    assert w.journal == "Journal of Imaginary Chemistry" and w.work_type == "article"


def test_openalex_missing_and_abstract_helper() -> None:
    api = OpenAlexApi(client(load_replay("openalex")))
    assert api.work_by_doi("10.5555/none.1") is None
    assert restore_abstract(None) is None and restore_abstract({}) is None


def test_openalex_find_source() -> None:
    api = OpenAlexApi(client(load_replay("openalex")))
    assert api.find_source("Nonexistent Journal") is None
    s = api.find_source("The J. Imaginary Chemistry")
    assert s is None  # 归一化后与 display_name / alternate_titles 都不相等


def test_openalex_find_source_hit() -> None:
    tr = load_replay("openalex")
    tr.entries.append(
        {
            "request": {
                "method": "GET",
                "url": "https://api.openalex.org/sources",
                "params": {"search": "the journal of imaginary chemistry"},
            },
            "response": {"status": 200, "json": tr.entries[2]["response"]["json"]},
        }
    )
    s = OpenAlexApi(client(tr)).find_source("the journal of imaginary chemistry")
    assert s is not None and (s.id, s.issn_l) == ("S42", "1234-5678")


class _Job:
    def __init__(self) -> None:
        self.checks = 0

    def check_cancelled(self) -> None:
        self.checks += 1


def test_openalex_iter_works_paginates_and_checks_cancel() -> None:
    api = OpenAlexApi(client(load_replay("openalex")), contact_email="someone@example.org")
    job = _Job()
    works = list(
        api.iter_works(
            search="membrane",
            source_ids=["S42", "S43"],
            from_date=date(2024, 1, 1),
            to_date=date(2024, 12, 31),
            search_scope="all",
            job=job,
        )
    )
    assert [w.title for w in works] == ["An Open Work", "Second Work"]
    assert works[1].doi is None and job.checks == 1


def _page(n: int, count: int | None, start: int = 0) -> httpx.Response:
    results = [
        {"id": f"https://openalex.org/W{start + i}", "title": f"T{start + i}"} for i in range(n)
    ]
    meta = {} if count is None else {"count": count}
    return httpx.Response(200, json={"meta": meta, "results": results})


_KW = {"search": "x", "source_ids": ["S1"], "from_date": None, "to_date": None}


def test_openalex_iter_works_uses_page_not_cursor() -> None:
    tr = SequenceTransport([_page(200, 230), _page(30, 230, 200)])
    job = _Job()
    works = list(OpenAlexApi(client(tr)).iter_works(**_KW, job=job))  # type: ignore[arg-type]
    assert len(works) == 230 and job.checks == 1
    assert [r.url.params["page"] for r in tr.requests] == ["1", "2"]
    assert all("cursor" not in r.url.params for r in tr.requests)


def test_openalex_iter_works_short_page_without_count_stops() -> None:
    tr = SequenceTransport([_page(200, None), _page(5, None, 200)])
    works = list(OpenAlexApi(client(tr)).iter_works(**_KW))  # type: ignore[arg-type]
    assert len(works) == 205 and len(tr.requests) == 2


def test_openalex_iter_works_caps_at_10000() -> None:
    tr = SequenceTransport([_page(200, 50000, i * 200) for i in range(60)])
    job = _Job()
    works = list(OpenAlexApi(client(tr)).iter_works(**_KW, job=job))  # type: ignore[arg-type]
    assert len(works) == 10000 and len(tr.requests) == 50
    assert job.checks == 49


def test_openalex_sends_mailto() -> None:
    tr: ReplayTransport = load_replay("openalex")
    OpenAlexApi(client(tr), contact_email="someone@example.org").work_by_doi("10.5555/oa.2024.1")
    assert tr.requests[0].url.params["mailto"] == "someone@example.org"


def test_unpaywall_lookup() -> None:
    api = UnpaywallApi(client(load_replay("unpaywall")), "someone@example.org")
    r = api.lookup("10.5555/OA.2024.1")
    assert r is not None and r.is_oa and r.pdf_url == "https://example.org/a.pdf"
    assert (r.license, r.host_type) == ("cc-by", "publisher")
    closed = api.lookup("10.5555/closed.1")
    assert closed is not None and not closed.is_oa and closed.pdf_url is None
    assert api.lookup("10.5555/none.1") is None


def test_unpaywall_locations_repository_first() -> None:
    api = UnpaywallApi(client(load_replay("unpaywall")), "someone@example.org")
    r = api.lookup("10.5555/multi.1")
    assert r is not None
    # best 字段不变；locations 仓储在前、出版商在后，组内保持原顺序
    assert r.pdf_url == "https://pub.example.org/m.pdf"
    assert [x.pdf_url for x in r.locations] == [
        "https://repo-a.example.org/m.pdf",
        "https://repo-b.example.org/m.pdf",
        "https://pub.example.org/m.pdf",
        None,
    ]
    assert r.locations[0].version == "acceptedVersion"
    # 旧样例没有 oa_locations：locations 为空
    old = api.lookup("10.5555/OA.2024.1")
    assert old is not None and old.locations == []


def test_unpaywall_requires_email() -> None:
    api = UnpaywallApi(client(load_replay("unpaywall")), "")
    with pytest.raises(PaperNestError) as ei:
        api.lookup("10.5555/oa.2024.1")
    assert ei.value.code == ErrorCode.CREDENTIALS_MISSING


# ---- 阶段 8：查新用的 iter_works / count_works / 新字段 ----

_A = {
    "search": "iridium oxygen evolution acidic",
    "source_ids": ["S100", "S200"],
    "from_date": date(2022, 1, 1),
    "to_date": None,
    "work_types": ["article", "review"],
}
_B = {
    "search": "ruthenium oxide",
    "source_ids": ["S100"],
    "from_date": date(2023, 6, 1),
    "to_date": date(2024, 12, 31),
    "search_scope": "all",
}
_C = {
    "search": "acidic, OER catalyst",
    "source_ids": ["S200"],
    "from_date": date(2025, 1, 1),
    "to_date": None,
    "work_types": ["article"],
}


def test_discovery_two_pages_unfiltered_and_new_fields() -> None:
    api = OpenAlexApi(client(load_replay("openalex_discovery")))
    works = list(api.iter_works(**_A))  # type: ignore[arg-type]
    assert [w.openalex_id for w in works] == ["W1001", "W1002", "W1003", "W1004", "W1005"]
    assert works[1].doi is None  # 适配器不过滤，由服务层处理
    assert works[2].work_type == "paratext"
    assert works[3].doi == works[4].doi == "10.5555/disc.2023.010"
    w1, w4 = works[0], works[3]
    assert w1.oa_url == "https://example.org/pdf/w1001.pdf"
    assert w4.oa_url == "https://example.org/oa/w1004"
    assert w1.publication_date == date(2024, 3, 15)
    assert w1.is_oa is True and works[1].is_oa is False
    assert w1.landing_url == "https://example.org/w1001"


def test_discovery_scope_all_with_to_date() -> None:
    api = OpenAlexApi(client(load_replay("openalex_discovery")))
    works = list(api.iter_works(**_B))  # type: ignore[arg-type]
    assert len(works) == 1


def test_discovery_query_commas_removed() -> None:
    api = OpenAlexApi(client(load_replay("openalex_discovery")))
    assert list(api.iter_works(**_C)) == []  # type: ignore[arg-type]


def test_count_works_and_cached(tmp_path: Path) -> None:
    tr = load_replay("openalex_discovery")
    http = HttpClient(
        cache_dir=tmp_path,
        transport=tr,
        min_interval={"api.openalex.org": 0},
        sleep=lambda s: None,
    )
    api = OpenAlexApi(http)
    assert api.count_works(**_A) == 5  # type: ignore[arg-type]
    assert api.count_works(**_A) == 5  # type: ignore[arg-type]
    assert len(tr.requests) == 1
    assert api.count_works(**_B) == 1  # type: ignore[arg-type]
    assert len(tr.requests) == 2
    assert "cursor" not in tr.requests[0].url.params


def test_too_many_source_ids_rejected() -> None:
    api = OpenAlexApi(client(load_replay("openalex_discovery")))
    ids = [f"S{i}" for i in range(51)]
    with pytest.raises(PaperNestError) as ei:
        list(api.iter_works(search=None, source_ids=ids, from_date=None, to_date=None))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    with pytest.raises(PaperNestError):
        api.count_works(search=None, source_ids=ids, from_date=None, to_date=None)


def test_discovery_find_source() -> None:
    api = OpenAlexApi(client(load_replay("openalex_discovery")))
    s100 = api.find_source("Journal of Imaginary Catalysis")
    s200 = api.find_source("Fictional Energy Letters")
    assert s100 is not None and s100.id == "S100"
    assert s200 is not None and s200.id == "S200"
    assert api.find_source("Nonexistent Journal") is None
