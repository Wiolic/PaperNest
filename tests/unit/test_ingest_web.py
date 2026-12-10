"""网址入库服务（规格 10b 第 4、5 节）：全部替身，不触网。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.note_io import read_note
from papernest.services import doctor
from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext
from papernest.services.ingest import build_system_prompt
from papernest.services.ingest_web import (
    IngestUrlReport,
    apply_ingest_urls,
    plan_ingest_urls,
    web_source_line,
)
from papernest.services.job_kinds import JOB_KIND_NAMES, ensure_registered
from papernest.services.jobs import get_kind, run_foreground
from papernest.services.regenerate import RegenParams, RegenResult
from papernest.services.review import resolve
from tests.helpers.web_ingest_env import (
    FETCHED_AT,
    FakeClock,
    FakeWeb,
    WebLLM,
    fail,
    html_page,
    llm_reply,
    make_web_ctx,
    pdf_page,
)

DOC = "https://docs.example.org/guide"
NEWS = "https://news.example.com/2023/pilot"
LANDING = "https://journal.example.org/a/1"
SHELL = "https://spa.example.net/app"
PDF = "https://files.example.org/papers/Fictional-Study.pdf"
FIXED_NOW = datetime(2026, 12, 10, 10, 0)


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb(
        {
            DOC: html_page("tech_doc.html", DOC),
            NEWS: html_page("news.html", NEWS),
            LANDING: html_page("paper_landing.html", LANDING),
            SHELL: html_page("js_shell.html", SHELL),
            PDF: pdf_page(
                PDF,
                "Fictional Study of Things. " + "A fictional body sentence for the pdf. " * 40,
            ),
        }
    )


@pytest.fixture
def llm() -> WebLLM:
    return WebLLM()


@pytest.fixture
def ctx(small_lib_path: Path, web: FakeWeb, llm: WebLLM) -> Iterator[ServiceContext]:
    c = make_web_ctx(small_lib_path, web, llm)
    yield c
    c.close()


def _run(ctx: ServiceContext, plan_id: str, selected: list[int] | None = None) -> IngestUrlReport:
    rec = apply_ingest_urls(ctx, plan_id, selected, now=lambda: FIXED_NOW)
    assert rec.status == "succeeded", rec.error
    assert rec.result is not None
    return IngestUrlReport.model_validate(rec.result)


def _plan(ctx: ServiceContext, urls: list[str], clock: FakeClock | None = None):  # noqa: ANN202
    clock = clock or FakeClock()
    return plan_ingest_urls(
        ctx, urls, now=lambda: FIXED_NOW, monotonic=clock.monotonic, sleep=clock.sleep
    )


def _note(ctx: ServiceContext, ck: str):  # noqa: ANN202
    return read_note(ctx.library.note_path(ck), ctx.library.config.note.sections)


# ---- 计划 ----


def test_plan_routes_and_never_calls_llm(ctx: ServiceContext, llm: WebLLM) -> None:
    plan = _plan(ctx, [DOC, LANDING, SHELL, PDF, NEWS])
    routes = {it.url: it.route for it in plan.items}
    assert routes == {
        DOC: "webpage",
        LANDING: "paper_landing",
        SHELL: "too_short",
        PDF: "pdf",
        NEWS: "webpage",
    }
    assert llm.calls == []
    assert plan.llm_calls == 3  # 两个网页 + 一个 pdf
    doc = plan.items[0]
    assert (doc.title, doc.site_name, doc.selectable) == (
        "Configuration Guide",
        "Example Widget Toolkit Docs",
        True,
    )
    landing = plan.items[1]
    assert landing.doi == "10.5555/example.2022.001" and landing.selectable
    shell = plan.items[2]
    assert not shell.selectable and "另存为 PDF" in (shell.reason or "")
    assert plan.expires_at - plan.created_at == timedelta(hours=1)
    # 页面暂存在 .papernest/cache/web/<plan_id>/，库内容没变
    pdir = ctx.library.state_dir / "cache" / "web" / plan.plan_id
    assert (pdir / "plan.json").is_file() and (pdir / "0.bin").is_file()
    assert list((ctx.library.root / "inbox").rglob("*.html")) == []


def test_more_than_twenty_urls_rejected(ctx: ServiceContext, web: FakeWeb) -> None:
    urls = [f"https://h{i}.example.org/" for i in range(21)]
    with pytest.raises(PaperNestError) as ei:
        _plan(ctx, urls)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert web.log == []
    assert len(_plan(ctx, [DOC] * 20).items) == 20  # 20 个本身可以（重复的记 duplicate）


def test_invalid_urls_become_warnings_not_errors(ctx: ServiceContext, web: FakeWeb) -> None:
    plan = _plan(ctx, ["ftp://x.example.org/a", "not a url", "http:///nohost"])
    assert [it.route for it in plan.items] == ["invalid"] * 3
    assert len(plan.warnings) == 3 and "不合法" in plan.warnings[0]
    assert all(not it.selectable for it in plan.items)
    assert web.log == []
    mixed = _plan(ctx, ["ftp://x.example.org/a", DOC])
    assert [it.route for it in mixed.items] == ["invalid", "webpage"]


def test_empty_list_rejected(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        _plan(ctx, ["  ", ""])
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    ("reason", "message", "status"),
    [
        ("network_error", "连接失败", None),
        ("http_status", "服务器返回 404", 404),
        ("blocked_address", "不允许访问本机或内网地址", None),
        ("unsupported_content", "不支持的内容类型", None),
        ("too_large", "页面超过大小上限", None),
        ("too_many_redirects", "重定向次数过多", None),
    ],
)
def test_fetch_failures_are_recorded_per_item(
    ctx: ServiceContext, web: FakeWeb, reason: str, message: str, status: int | None
) -> None:
    bad = "https://bad.example.org/x"
    web.pages[bad] = fail(reason, message, status)  # type: ignore[arg-type]
    plan = _plan(ctx, [bad, DOC])
    first, second = plan.items
    assert (first.route, first.fail_reason, first.reason) == ("failed", reason, message)
    assert not first.selectable
    assert second.route == "webpage"  # 一条失败不影响后面的


def test_landing_in_library_is_not_selectable(ctx: ServiceContext, web: FakeWeb) -> None:
    owned = "https://journal.example.org/owned"
    html = (
        "<html><head><meta name='citation_doi' content='10.1000/fix.0001'>"
        "<meta name='citation_title' content='Some Title'></head><body><p>x</p></body></html>"
    )
    page = html_page("paper_landing.html", owned).model_copy(update={"body": html.encode()})
    web.pages[owned] = page
    plan = _plan(ctx, [owned])
    it = plan.items[0]
    assert it.route == "paper_landing" and it.in_library and not it.selectable
    assert it.reason == f"已在库中：{it.in_library}"


def test_url_already_in_library_is_duplicate_without_fetching(
    ctx: ServiceContext, web: FakeWeb
) -> None:
    first = _plan(ctx, [DOC])
    _run(ctx, first.plan_id)
    web.log.clear()
    again = _plan(ctx, [DOC + "#section", DOC])  # 归一后相同：片段被去掉
    assert [it.route for it in again.items] == ["duplicate", "duplicate"]
    assert again.items[0].in_library is not None
    assert web.log == []  # 已在库的网址不再抓取


# ---- 同主机限速 ----


def test_same_host_interval_uses_injected_clock(ctx: ServiceContext, web: FakeWeb) -> None:
    a, b, c = (f"https://docs.example.org/p{i}" for i in range(3))
    other = "https://other.example.net/p"
    for u in (a, b, c):
        web.pages[u] = html_page("tech_doc.html", u)
    web.pages[other] = html_page("news.html", other)
    clock = FakeClock()
    orig = web.fetch

    def slow_fetch(url: str):  # noqa: ANN202
        page = orig(url)
        clock.advance(0.5)  # 一次抓取本身耗时 0.5 秒，间隔从抓取结束算起
        return page

    web.fetch = slow_fetch  # type: ignore[method-assign]
    plan_ingest_urls(
        ctx,
        [a, other, b, c],
        now=lambda: FIXED_NOW,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )
    # other 是另一个主机，不等；b 与 a 同主机，间隔 2s 里已过 0.5（other 的抓取），补 1.5；
    # c 紧接 b 之后，补满 2
    assert clock.sleeps == [pytest.approx(1.5), pytest.approx(2.0)]
    assert web.log[0] == a  # 顺序抓取


# ---- apply：网页 ----


def test_apply_webpage_writes_files_and_metadata(
    ctx: ServiceContext, web: FakeWeb, llm: WebLLM
) -> None:
    plan = _plan(ctx, [DOC])
    report = _run(ctx, plan.plan_id)
    (res,) = report.results
    assert res.outcome == "ingested" and res.citekey
    ck = res.citekey
    lib = ctx.library
    assert "-Web-" in ck  # 站点不在 journals.yaml：中段为 Web
    # 文件集合：html 原始字节、txt、md
    assert {p.name for p in lib.files_of(ck)} == {f"{ck}.md", f"{ck}.html", f"{ck}.txt"}
    assert (lib.papers_dir / f"{ck}.html").read_bytes() == web.pages[DOC].body  # type: ignore[union-attr]
    assert lib.main_file(ck) == lib.papers_dir / f"{ck}.html"
    assert lib.text_path(ck).read_text(encoding="utf-8").strip()
    p = _note(ctx, ck).paper
    assert p.entry_type.value == "webpage"  # P01 判成 article，代码强制
    assert p.doi is None  # P01 给的 DOI 丢弃
    assert p.title == "Configuration Guide"  # 抽取结果压过 P01
    assert p.authors == ["LLM Author"]  # 抽取没有作者才用 P01
    assert p.year == 2024
    assert p.journal == "Example Widget Toolkit Docs"
    assert p.url == DOC
    assert p.accessed == date(2026, 12, 10)
    # 暂存与 inbox 清理
    assert not (lib.state_dir / "cache" / "web" / plan.plan_id).exists()
    assert list((lib.root / "inbox").rglob("*.html")) == []
    assert report.llm_calls == 1 and len(llm.calls) == 1
    # webpage 条目 doctor 不报缺失
    assert not [i for i in doctor.check(ctx).issues if ck in i.citekeys]


def test_p01_user_message_prefix_and_system_unchanged(ctx: ServiceContext, llm: WebLLM) -> None:
    system_before = build_system_prompt(ctx)
    plan = _plan(ctx, [DOC])
    _run(ctx, plan.plan_id)
    system, user = llm.calls[0]
    first_line = user.split("\n", 1)[0]
    assert first_line == (
        f"来源：网页快照（Example Widget Toolkit Docs，{DOC}，访问于 2026-12-10）。"
        "这不是期刊论文，请按网页内容写笔记。"
    )
    assert user.split("\n")[1] == ""  # 空一行再接原有的正文说明
    assert user.split("\n")[2].startswith("以下是论文的全文文字。")
    assert system == system_before  # system 不变
    assert web_source_line("S", "U", date(2026, 1, 2)) == (
        "来源：网页快照（S，U，访问于 2026-01-02）。这不是期刊论文，请按网页内容写笔记。"
    )


def test_second_ingest_of_same_url_is_duplicate(ctx: ServiceContext) -> None:
    # 两个计划都在入库前制作，所以第二个计划不知道库里已有；落盘时由查重拦下
    p1 = _plan(ctx, [DOC])
    p2 = _plan(ctx, [DOC])
    first = _run(ctx, p1.plan_id).results[0]
    second = _run(ctx, p2.plan_id).results[0]
    assert first.outcome == "ingested"
    assert second.outcome == "duplicate" and second.citekey == first.citekey
    assert len(ctx.library.list_citekeys()) == 13  # 样例库 12 篇 + 1


def test_unselected_items_are_not_ingested(ctx: ServiceContext) -> None:
    plan = _plan(ctx, [DOC, NEWS])
    report = _run(ctx, plan.plan_id, [1])
    assert [r.url for r in report.results] == [NEWS]
    assert ctx.index.find_by_url(DOC) == []


def test_unselectable_items_are_skipped_with_reason(ctx: ServiceContext, llm: WebLLM) -> None:
    web_bad = "https://bad.example.org/x"
    ctx.web.pages[web_bad] = fail("http_status", "服务器返回 404", 404)  # type: ignore[union-attr]
    plan = _plan(ctx, [SHELL, web_bad, "ftp://x.example.org/a"])
    report = _run(ctx, plan.plan_id, [0, 1, 2])
    assert [r.outcome for r in report.results] == ["skipped"] * 3
    assert "另存为 PDF" in report.results[0].message
    assert report.results[1].message == "服务器返回 404"
    assert "不合法" in report.results[2].message
    assert llm.calls == []


def test_plan_expires_after_one_hour(ctx: ServiceContext) -> None:
    plan = _plan(ctx, [DOC])
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_urls(ctx, plan.plan_id, None, now=lambda: FIXED_NOW + timedelta(minutes=61))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert ei.value.details["reason"] == "plan_expired"
    # 59 分钟时仍有效
    rec = apply_ingest_urls(ctx, plan.plan_id, None, now=lambda: FIXED_NOW + timedelta(minutes=59))
    assert rec.status == "succeeded"


def test_apply_rejects_unknown_plan_and_bad_index(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as ei:
        apply_ingest_urls(ctx, "0123456789ab", None)
    assert ei.value.details["reason"] == "plan_expired"
    with pytest.raises(PaperNestError) as ei2:
        apply_ingest_urls(ctx, "../../etc/passwd", None)
    assert ei2.value.code == ErrorCode.INVALID_ARGUMENT
    plan = _plan(ctx, [DOC])
    with pytest.raises(PaperNestError) as ei3:
        apply_ingest_urls(ctx, plan.plan_id, [7], now=lambda: FIXED_NOW)
    assert ei3.value.code == ErrorCode.INVALID_ARGUMENT


def test_stale_plan_dirs_are_swept_on_next_plan(ctx: ServiceContext) -> None:
    old = _plan(ctx, [DOC])
    later = FIXED_NOW + timedelta(hours=2)
    clock = FakeClock()
    plan_ingest_urls(ctx, [NEWS], now=lambda: later, monotonic=clock.monotonic, sleep=clock.sleep)
    assert not (ctx.library.state_dir / "cache" / "web" / old.plan_id).exists()


def test_webpage_without_title_goes_to_review_and_can_be_accepted(
    ctx: ServiceContext, web: FakeWeb, llm: WebLLM
) -> None:
    url = "https://untitled.example.org/page"
    body = "<html><body><article>" + "<p>Fictional untitled text for a long page body. </p>" * 30
    web.pages[url] = html_page("tech_doc.html", url).model_copy(
        update={"body": (body + "</article></body></html>").encode()}
    )
    llm.reply = llm_reply(entry_type="other", title=None)
    plan = _plan(ctx, [url])
    assert plan.items[0].route == "webpage"
    res = _run(ctx, plan.plan_id).results[0]
    assert res.outcome == "review" and res.review_kind == "metadata_missing", res.message
    item = ctx.state.review_get(res.review_id)  # type: ignore[arg-type]
    assert item is not None and item.payload["source"]["web"]["kind"] == "webpage"
    # 裁决：接受缺失。网页审核同样能还原请求并落盘
    done = resolve(ctx, res.review_id, {"action": "ingest", "year": 2020}, "user:cli")  # type: ignore[arg-type]
    assert done.citekey and done.ledger_outcome == "ingested", done
    p = _note(ctx, done.citekey).paper
    assert (p.entry_type.value, p.url, p.accessed) == ("webpage", url, date(2026, 12, 10))
    assert (ctx.library.papers_dir / f"{done.citekey}.html").is_file()
    assert list((ctx.library.root / "inbox").rglob("*.html")) == []  # 裁决后快照也从 inbox 清走


# ---- apply：pdf 与落地页 ----


def test_pdf_route_ingests_with_url_and_no_accessed(ctx: ServiceContext, llm: WebLLM) -> None:
    llm.reply = llm_reply(
        title="Fictional Study of Things",
        year=2024,
        journal="Journal of Fictional Studies",
        journal_abbr="JFS",
        doi=None,
        authors=["Ann Author"],
    )
    plan = _plan(ctx, [PDF])
    res = _run(ctx, plan.plan_id).results[0]
    assert res.outcome == "ingested" and res.citekey
    p = _note(ctx, res.citekey).paper
    assert p.entry_type.value == "article"
    assert p.url == PDF and p.accessed is None
    assert (ctx.library.papers_dir / f"{res.citekey}.pdf").is_file()
    assert "来源：网页快照" not in llm.calls[0][1]  # pdf 走普通 P01，不加网页来源行


def test_landing_added_to_wanted_and_in_library_skipped(ctx: ServiceContext, web: FakeWeb) -> None:
    owned = "https://journal.example.org/owned"
    html = (
        "<html><head><meta name='citation_doi' content='10.1000/fix.0001'></head>"
        "<body><p>x</p></body></html>"
    )
    web.pages[owned] = html_page("paper_landing.html", owned).model_copy(
        update={"body": html.encode()}
    )
    plan = _plan(ctx, [LANDING, owned])
    report = _run(ctx, plan.plan_id, [0, 1])
    assert [r.outcome for r in report.results] == ["wanted", "in_library"]
    wanted = ctx.state.wanted_list()
    assert [w.doi for w in wanted] == ["10.5555/example.2022.001"]


# ---- regenerate ----


def test_regenerate_webpage_keeps_fields_and_uses_prefix(ctx: ServiceContext, llm: WebLLM) -> None:
    ck = _run(ctx, _plan(ctx, [DOC]).plan_id).results[0].citekey
    assert ck
    before = _note(ctx, ck).paper
    llm.calls.clear()
    llm.reply = llm_reply(entry_type="other", title="Changed", doi="10.5555/x.y")
    rec = run_foreground(
        ctx,
        "regenerate",
        RegenParams(force=True).model_dump(mode="json"),
        console=False,
    )
    assert rec.status == "succeeded", rec.error
    result = RegenResult.model_validate(rec.result)
    assert result.regenerated == [ck]
    # 只有这一篇网页被重写的调用带来源行
    web_calls = [u for _s, u in llm.calls if u.startswith("来源：网页快照")]
    assert web_calls and web_calls[0].split("\n", 1)[0] == (
        f"来源：网页快照（Example Widget Toolkit Docs，{DOC}，访问于 2026-12-10）。"
        "这不是期刊论文，请按网页内容写笔记。"
    )
    after = _note(ctx, ck).paper
    for f in ("entry_type", "url", "accessed", "title", "authors", "year", "journal", "doi"):
        assert getattr(after, f) == getattr(before, f), f


def test_regenerate_webpage_without_text_skips_instead_of_parsing_html(
    ctx: ServiceContext, llm: WebLLM
) -> None:
    ck = _run(ctx, _plan(ctx, [DOC]).plan_id).results[0].citekey
    assert ck
    ctx.library.text_path(ck).unlink()
    llm.calls.clear()
    rec = run_foreground(
        ctx,
        "regenerate",
        RegenParams(selection={"citekeys": [ck]}).model_dump(mode="json"),  # type: ignore[arg-type]
        console=False,
    )
    result = RegenResult.model_validate(rec.result)
    assert result.regenerated == [] and [s.reason for s in result.skipped] == ["no_text"]
    assert llm.calls == []


# ---- 维护与 doctor ----


def test_rename_merge_delete_carry_html(ctx: ServiceContext) -> None:
    lib = ctx.library
    ck = _run(ctx, _plan(ctx, [DOC]).plan_id).results[0].citekey
    ck2 = _run(ctx, _plan(ctx, [NEWS]).plan_id).results[0].citekey
    assert ck and ck2
    new = "2024-Web-Configuration-Guide-Renamed"
    plan = mt.plan_rename(ctx, ck, new)
    assert {m.src for m in plan.renames[0].moves} == {
        f"notes/{ck}.md",
        f"papers/{ck}.html",
        f"text/{ck}.txt",
    }
    mt.apply_rename(ctx, plan)
    assert not lib.files_of(ck)
    assert [p.name for p in lib.files_of(new)] == [f"{new}.md", f"{new}.html", f"{new}.txt"]
    assert _note(ctx, new).paper.url == DOC

    merge = mt.plan_merge(ctx, new, ck2)
    res = mt.apply_merge(ctx, merge)
    trash = lib.state_dir / "trash" / res.trash_id
    assert (trash / "papers" / f"{ck2}.html").is_file()
    assert not lib.files_of(ck2)

    dplan = mt.plan_delete(ctx, [new])
    assert f"papers/{new}.html" in dplan.items[0].files
    dres = mt.apply_delete(ctx, dplan)
    assert (lib.state_dir / "trash" / dres.trash_id / "papers" / f"{new}.html").is_file()
    assert not lib.files_of(new)


def test_doctor_reports_missing_html_main_file(ctx: ServiceContext) -> None:
    lib = ctx.library
    ck = _run(ctx, _plan(ctx, [DOC]).plan_id).results[0].citekey
    assert ck
    assert not [
        i for i in doctor.check(ctx).issues if i.code == "missing_main_file" and ck in i.citekeys
    ]
    (lib.papers_dir / f"{ck}.html").unlink()
    issues = [i for i in doctor.check(ctx).issues if i.code == "missing_main_file"]
    assert any(ck in i.citekeys for i in issues)


# ---- 任务种类 ----


def test_ingest_url_job_kind_registered() -> None:
    ensure_registered()
    assert "ingest_url" in JOB_KIND_NAMES
    assert get_kind("ingest_url").name == "ingest_url"


def test_fetched_at_date_is_local_date() -> None:
    assert FETCHED_AT.date() == date(2026, 12, 10)


def test_review_title_fills_missing_webpage_title(
    ctx: ServiceContext, web: FakeWeb, llm: WebLLM
) -> None:
    url = "https://untitled2.example.org/page"
    body = "<html><body><article>" + "<p>Fictional untitled text for a long page body. </p>" * 30
    web.pages[url] = html_page("tech_doc.html", url).model_copy(
        update={"body": (body + "</article></body></html>").encode()}
    )
    llm.reply = llm_reply(entry_type="other", title=None)
    res = _run(ctx, _plan(ctx, [url]).plan_id).results[0]
    assert res.outcome == "review" and res.review_kind == "metadata_missing"
    done = resolve(
        ctx,
        res.review_id,  # type: ignore[arg-type]
        {"action": "ingest", "title": "  虚构的网页标题  "},
        "user:cli",
    )
    assert done.citekey
    assert _note(ctx, done.citekey).paper.title == "虚构的网页标题"


def test_overview_pdf_count_excludes_webpages(ctx: ServiceContext) -> None:
    from papernest.services.overview import overview

    first = overview(ctx)
    before = first.papers_with_pdf
    _run(ctx, _plan(ctx, [DOC]).plan_id)
    after = overview(ctx)
    assert after.papers_with_pdf == before  # 网页的主文件是 html，不算 PDF
    assert after.papers_total == first.papers_total + 1
