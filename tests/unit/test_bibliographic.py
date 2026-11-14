from __future__ import annotations

from datetime import date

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


def test_doi_normalization_for_candidates() -> None:
    w = OpenAlexApi(client(load_replay("openalex"))).work_by_doi("10.5555/oa.2024.1")
    assert w is not None and w.doi == "10.5555/oa.2024.1"
    assert normalize_doi("https://doi.org/10.5555/OA.2024.1.") == "10.5555/oa.2024.1"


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
            job=job,
        )
    )
    assert [w.title for w in works] == ["An Open Work", "Second Work"]
    assert works[1].doi is None and job.checks == 1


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


def test_unpaywall_requires_email() -> None:
    api = UnpaywallApi(client(load_replay("unpaywall")), "")
    with pytest.raises(PaperNestError) as ei:
        api.lookup("10.5555/oa.2024.1")
    assert ei.value.code == ErrorCode.CREDENTIALS_MISSING
