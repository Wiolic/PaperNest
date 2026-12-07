"""adapters/browser.py 的纯函数与静态约束（规格 08 第 7、10 节）；不 import playwright。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from papernest.adapters import browser as br
from papernest.adapters.browser import (
    EdgeSession,
    PublisherRule,
    apply_profile_prefs,
    classify_denied,
    clean_url,
    detect_challenge,
    extract_pdf_meta,
    find_edge,
    load_rules,
    match_rule,
    parse_rules,
    prepare_profile,
)
from papernest.core.errors import ErrorCode, PaperNestError

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "browser"
SRC = Path(br.__file__)


def page(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


# ---- detect_challenge ----


@pytest.mark.parametrize(
    "name",
    [
        "challenge_cloudflare.html",
        "challenge_recaptcha.html",
        "challenge_hcaptcha.html",
        "challenge_turnstile.html",
        "challenge_perimeterx.html",
        "challenge_unusual_traffic.html",
    ],
)
def test_detect_challenge_positive(name: str) -> None:
    assert detect_challenge(page(name), "https://pubs.example-chem.test/doi/10.5555/x")


@pytest.mark.parametrize(
    "name",
    [
        "landing_meta_relative.html",
        "landing_meta_absolute.html",
        "landing_no_meta.html",
        "denied_institution.html",
        "login_required.html",
        "article_mentions_captcha.html",
    ],
)
def test_detect_challenge_negative(name: str) -> None:
    assert not detect_challenge(page(name), "https://pubs.example-chem.test/doi/10.5555/x")


def test_detect_challenge_url_marker_and_invisible_badge() -> None:
    assert detect_challenge("<html><body>x</body></html>", "https://a.test/?__cf_chl_tk=1")
    # 带文章元数据的正常页里不可见的验证码徽标不算挑战
    badge = (
        '<html><head><meta name="citation_title" content="T"></head><body>'
        '<iframe src="https://www.google.com/recaptcha/api2/anchor?size=invisible"></iframe>'
        "</body></html>"
    )
    assert not detect_challenge(badge, "https://a.test/x")
    assert not detect_challenge('<div class="g-recaptcha" data-size="invisible"></div>', "u")


def test_detect_challenge_cloudflare_beacon_is_not_challenge() -> None:
    # 普通 Cloudflare 站点每页都带这个统计脚本
    html = (
        "<html><head><title>Paper</title></head><body>"
        '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body></html>'
    )
    assert not detect_challenge(html, "https://a.test/x")


# ---- extract_pdf_meta ----


def test_extract_pdf_meta_relative_absolute_none() -> None:
    base = "https://pubs.example-chem.test/doi/10.5555/demo.2024.0001"
    assert (
        extract_pdf_meta(page("landing_meta_relative.html"), base)
        == "https://pubs.example-chem.test/doi/pdf/10.5555/demo.2024.0001"
    )
    # 属性顺序颠倒、NAME= 大写
    assert (
        extract_pdf_meta(page("landing_meta_absolute.html"), "https://other.test/x")
        == "https://pubs.example-chem.test/doi/pdf/10.5555/demo.2024.0002"
    )
    assert extract_pdf_meta(page("landing_no_meta.html"), base) is None
    assert extract_pdf_meta('<meta name="citation_pdf_url" content=" ">', base) is None


# ---- match_rule ----


def test_match_rule_exact_subdomain_case_and_no_substring() -> None:
    assert match_rule("pubs.acs.org").name == "ACS"  # type: ignore[union-attr]
    assert match_rule("www.sciencedirect.com").name == "Elsevier"  # type: ignore[union-attr]
    assert match_rule("WWW.ScienceDirect.COM").name == "Elsevier"  # type: ignore[union-attr]
    assert match_rule("sciencedirect.com.").name == "Elsevier"  # type: ignore[union-attr]
    assert match_rule("evilsciencedirect.com") is None
    assert match_rule("sciencedirect.com.evil.test") is None
    assert match_rule("unknown.example.org") is None
    assert match_rule("") is None
    custom = [PublisherRule(name="X", hosts=["x.test"])]
    assert match_rule("a.x.test", custom) is not None and match_rule("pubs.acs.org", custom) is None


# ---- classify_denied ----

_RULE = PublisherRule(
    name="R",
    hosts=["example-chem.test"],
    denied_markers=["Log in to access", "Purchase PDF", "Get access"],
    login_markers=["Log in to access"],
)


def test_classify_denied() -> None:
    assert classify_denied(page("login_required.html"), _RULE, has_pdf_entry=False) == (
        "login_required"
    )
    assert classify_denied(page("denied_institution.html"), _RULE, has_pdf_entry=False) == (
        "no_access"
    )
    assert classify_denied(page("denied_institution.html"), _RULE, has_pdf_entry=True) is None
    assert classify_denied(page("denied_institution.html"), None, has_pdf_entry=False) is None
    assert classify_denied(page("landing_no_meta.html"), _RULE, has_pdf_entry=False) is None


# ---- parse_rules / load_rules ----


def _bad(text: str, needle: str) -> None:
    with pytest.raises(PaperNestError) as ei:
        parse_rules(text)
    assert ei.value.code == ErrorCode.CONFIG_INVALID and needle in ei.value.message


def test_parse_rules_validation() -> None:
    assert parse_rules("") == []
    _bad("a: 1", "列表")
    _bad("- [unclosed", "YAML")
    _bad("- {name: A, hosts: [a.test], bogus: 1}", "bogus")
    _bad("- {name: A, hosts: []}", "没有主机")
    _bad("- {name: A, hosts: [a.test]}\n- {name: B, hosts: [A.test]}", "a.test")
    _bad("- {name: A, hosts: [a.test], pdf_url_template: 'https://a.test/x'}", "{doi}")
    _bad(
        "- {name: A, hosts: [a.test], denied_markers: [x], login_markers: [y]}",
        "子集",
    )
    ok = parse_rules("- {name: A, hosts: [A.Test], pdf_url_template: 'https://a.test/{doi}'}")
    assert ok[0].hosts == ["a.test"] and ok[0].calibrated is False


def test_load_rules_packaged_file() -> None:
    rules = load_rules()
    names = " | ".join(r.name for r in rules)
    for vendor in ("ACS", "Wiley", "Elsevier", "Springer Nature", "RSC", "AAAS", "Cell Press"):
        assert vendor in names
    hosts = {h for r in rules for h in r.hosts}
    assert {"nature.com", "link.springer.com", "science.org", "cell.com"} <= hosts
    # 8b ★ 验收校准了 ACS、Wiley，其余仍未校准
    assert {r.name for r in rules if r.calibrated} == {"ACS", "Wiley"}
    assert [r.name for r in rules if r.prefer_template] == ["Wiley"]
    assert load_rules() == rules  # 缓存后内容不变


# ---- 配置目录预处理 ----

_OFF = {
    "credentials_enable_service": False,
    "profile": {"password_manager_enabled": False},
    "autofill": {"profile_enabled": False, "credit_card_enabled": False},
}


def test_apply_profile_prefs_keeps_other_keys() -> None:
    src = {"a": 1, "profile": {"name": "x", "password_manager_enabled": True}, "autofill": 5}
    out = apply_profile_prefs(src)
    assert out["a"] == 1 and out["profile"]["name"] == "x"  # type: ignore[index]
    assert out["profile"]["password_manager_enabled"] is False  # type: ignore[index]
    assert out["autofill"] == {"profile_enabled": False, "credit_card_enabled": False}
    assert out["credentials_enable_service"] is False
    assert src["profile"]["password_manager_enabled"] is True  # type: ignore[index]  # 不改入参


def test_prepare_profile_new_existing_and_corrupt(tmp_path: Path) -> None:
    prefs = tmp_path / "p" / "Default" / "Preferences"
    prepare_profile(tmp_path / "p")
    assert json.loads(prefs.read_text(encoding="utf-8")) == _OFF
    prefs.write_text(json.dumps({"keep": [1, 2], "profile": {"x": 1}}), encoding="utf-8")
    prepare_profile(tmp_path / "p")
    got = json.loads(prefs.read_text(encoding="utf-8"))
    assert got["keep"] == [1, 2] and got["profile"] == {"x": 1, "password_manager_enabled": False}
    prefs.write_text("{not json", encoding="utf-8")
    prepare_profile(tmp_path / "p")
    assert json.loads(prefs.read_text(encoding="utf-8")) == _OFF
    prefs.write_text("[1]", encoding="utf-8")
    prepare_profile(tmp_path / "p")
    assert json.loads(prefs.read_text(encoding="utf-8")) == _OFF
    assert [p.name for p in prefs.parent.iterdir()] == ["Preferences"]  # 临时文件已替换掉


# ---- 环境检测与日志清洗 ----


def test_find_edge_injected_candidates(tmp_path: Path) -> None:
    exe = tmp_path / "msedge.exe"
    exe.write_text("x")
    assert find_edge([tmp_path / "nope.exe", exe]) == exe
    assert find_edge([tmp_path / "nope.exe"]) is None
    assert find_edge([]) is None


def test_clean_url_drops_query_and_fragment() -> None:
    assert clean_url("https://Pubs.Example.org/doi/pdf/10.5555/x?token=SECRET#frag") == (
        "https://pubs.example.org/doi/pdf/10.5555/x"
    )
    assert "SECRET" not in clean_url("https://a.test/p?token=SECRET")
    assert clean_url("about:blank") == ""


# ---- EdgeSession：不启动就能验证的部分 ----


def test_edge_session_constructor_does_not_start(tmp_path: Path) -> None:
    s = EdgeSession(tmp_path / "browser", login_url=None)
    assert s._thread is None and s._queue is None and not (tmp_path / "browser").exists()
    s.close()  # 没启动过也能关，可重复
    s.close()


def test_edge_session_missing_dependencies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = EdgeSession(tmp_path / "b", login_url=None)
    monkeypatch.setattr(br, "playwright_installed", lambda: False)
    assert not s.is_available()
    with pytest.raises(PaperNestError) as ei:
        s.open_login(None)
    assert (
        ei.value.code == ErrorCode.NOT_SUPPORTED and "uv sync --extra acquire" in ei.value.message
    )
    monkeypatch.setattr(br, "playwright_installed", lambda: True)
    monkeypatch.setattr(br, "find_edge", lambda candidates=None: None)
    assert not s.is_available()
    with pytest.raises(PaperNestError) as ei:
        s.fetch_pdf("10.5555/x", max_bytes=1, timeout_s=1, challenge_wait_s=0, job=None)
    assert ei.value.code == ErrorCode.NOT_SUPPORTED and "Edge" in ei.value.message
    assert s._thread is None


# ---- 源码静态检查 ----


def test_source_has_no_evasion_code() -> None:
    text = SRC.read_text(encoding="utf-8").lower()
    for bad in ("stealth", "webdriver", "user_agent=", "proxy", "headless=true"):
        assert bad not in text, bad
    assert "headless=false" in text


def test_source_never_touches_password_fields() -> None:
    text = SRC.read_text(encoding="utf-8").lower()
    for bad in ('type="password"', "input[type=password]", ".fill(", ".type("):
        assert bad not in text, bad


def test_browser_module_imports_only_allowed() -> None:
    import ast

    mods: set[str] = set()
    for node in ast.walk(ast.parse(SRC.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
    mine = {m for m in mods if m.startswith("papernest")}
    assert mine <= {"papernest.adapters.base", "papernest.core.errors"}


def test_unretrieved_future_noise_is_filtered() -> None:
    import logging

    from papernest.adapters.browser import silence_unretrieved_future_noise

    silence_unretrieved_future_noise()
    silence_unretrieved_future_noise()  # 幂等
    log = logging.getLogger("asyncio")
    noise = logging.LogRecord(
        "asyncio",
        logging.ERROR,
        __file__,
        1,
        "Future exception was never retrieved\nfoo",
        None,
        None,
    )
    other = logging.LogRecord("asyncio", logging.ERROR, __file__, 1, "other error", None, None)
    assert not log.filter(noise)
    assert log.filter(other)
    assert len([f for f in log.filters if type(f).__name__ == "_UnretrievedFutureFilter"]) == 1
