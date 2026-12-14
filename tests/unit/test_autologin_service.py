"""自动登录的用户级设置、凭据与上次结果（规格 08c 第 2、3、6、8.2 节）。

全部用替身 keyring（根 conftest）与隔离的用户配置目录，不触网。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from papernest.adapters import secrets
from papernest.adapters.browser import (
    build_sso_url,
    load_rules,
    load_sso_platforms,
    parse_rules,
    parse_sso_platforms,
    sso_url_allowed,
)
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import (
    load_user_config,
    render_user_config,
    save_user_config,
    user_config_dir,
    user_config_path,
)
from papernest.core.models import AutologinCfg, UserConfig
from papernest.services import autologin as svc

FAKE_USER = "fakeuser-zz9"
FAKE_PW = "fake-pw-Zz!9-never-real"
CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "sso_cases.json").read_text("utf-8")
)
GOOD = {"auth_host": "auth.example.edu.cn", "idp_entity_id": "https://idp.example.edu.cn/idp"}


# ---- AutologinCfg 校验 ----


def test_defaults_match_spec() -> None:
    c = AutologinCfg()
    assert c.enabled is False and c.submit_mode == "auto"
    assert c.submit_texts == ["登录", "登 录", "log in", "login", "sign in", "登入"]
    assert c.second_factor_markers == ["短信验证码", "动态码", "二次认证", "二次验证", "captcha"]
    assert c.error_markers == []
    assert (c.login_wait_seconds, c.form_wait_seconds, c.submit_settle_seconds) == (120, 10, 15)
    assert not c.config_complete


@pytest.mark.parametrize(
    "bad",
    [
        {"auth_host": "https://auth.example.edu.cn"},
        {"auth_host": "auth.example.edu.cn/path"},
        {"auth_host": "auth.example.edu.cn:8443"},
        {"auth_host": "*.example.edu.cn"},
        {"auth_host": "a b"},
        {"idp_entity_id": "http://idp.example.edu.cn/idp"},
        {"idp_entity_id": "idp.example.edu.cn"},
        {"username_selector": "x" * 201},
        {"submit_mode": "other"},
        {"submit_texts": ["x" * 21]},
        {"submit_texts": ["a"] * 11},
        {"error_markers": ["x" * 41]},
        {"second_factor_markers": ["a"] * 21},
        {"error_markers": [""]},
        {"login_wait_seconds": 0},
        {"form_wait_seconds": 0},
        {"submit_settle_seconds": 0},
        {"unknown_field": 1},
    ],
)
def test_invalid_values_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AutologinCfg.model_validate(bad)


def test_valid_forms_accepted() -> None:
    c = AutologinCfg(auth_host="Auth.Example.EDU.cn", idp_entity_id="urn:mace:example.edu.cn:idp")
    assert c.auth_host == "auth.example.edu.cn"  # 小写归一，与请求里的主机逐字比较
    assert c.config_complete


def test_click_mode_needs_selector() -> None:
    c = AutologinCfg(**GOOD, submit_mode="click")
    assert not c.config_complete
    assert AutologinCfg(**GOOD, submit_mode="click", submit_selector="#go").config_complete


# ---- 用户级配置读写 ----


def test_old_user_config_file_without_autologin_loads() -> None:
    p = user_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("recent_libraries = []\n\n[serve]\nport = 8765\n", encoding="utf-8")
    assert load_user_config().autologin == AutologinCfg()


def test_user_config_roundtrip_with_autologin() -> None:
    cfg = UserConfig(
        autologin=AutologinCfg(
            enabled=True,
            **GOOD,
            submit_mode="click",
            submit_selector="button.go",
            submit_texts=["登录", "Sign in"],
            error_markers=["密码错误"],
        )
    )
    save_user_config(cfg)
    text = user_config_path().read_text("utf-8")
    assert "[autologin]" in text
    assert load_user_config() == cfg
    assert render_user_config(cfg) == text


# ---- 凭据只写不读 ----


def test_credentials_set_status_delete_never_expose_plaintext() -> None:
    assert not svc.autologin_status().username_set
    svc.set_institution_credentials(f"  {FAKE_USER} ", FAKE_PW)
    st = svc.autologin_status()
    assert st.username_set and st.password_set
    dumped = st.model_dump_json() + svc.autologin_summary().model_dump_json()
    assert FAKE_USER not in dumped and FAKE_PW not in dumped
    assert secrets.get_institution_credentials() == (FAKE_USER, FAKE_PW)  # 去掉账号两端空白
    svc.delete_institution_credentials()
    st = svc.autologin_status()
    assert not st.username_set and not st.password_set
    assert secrets.get_institution_credentials() is None
    svc.delete_institution_credentials()  # 本来就没有也不报错


@pytest.mark.parametrize("user,pw", [("", FAKE_PW), (FAKE_USER, ""), ("  ", "x"), ("u", "p" * 201)])
def test_credentials_rejected_without_leaking(user: str, pw: str) -> None:
    with pytest.raises(PaperNestError) as ei:
        svc.set_institution_credentials(user, pw)
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert pw not in ei.value.message or not pw
    assert secrets.get_institution_credentials() is None


def test_credentials_not_in_config_or_files() -> None:
    svc.set_institution_credentials(FAKE_USER, FAKE_PW)
    svc.apply_autologin_config(svc.AutologinConfigPatch(**GOOD))
    for p in user_config_dir().rglob("*"):
        if p.is_file():
            text = p.read_text("utf-8", errors="replace")
            assert FAKE_USER not in text and FAKE_PW not in text


def test_no_env_override_for_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERNEST_INSTITUTION_PASSWORD", FAKE_PW)
    monkeypatch.setenv("PAPERNEST_INSTITUTION_USERNAME", FAKE_USER)
    assert secrets.get_institution_credentials() is None
    assert svc.autologin_status().password_set is False


# ---- plan / apply ----


def test_plan_does_not_write_and_apply_does() -> None:
    patch = svc.AutologinConfigPatch(**GOOD)
    plan = svc.plan_autologin_config(patch)
    assert plan.changed == ["auth_host", "idp_entity_id"]
    assert not user_config_path().exists()
    st = svc.apply_autologin_config(patch)
    assert st.auth_host == GOOD["auth_host"] and not st.enabled
    assert load_user_config().autologin.idp_entity_id == GOOD["idp_entity_id"]


def test_apply_can_clear_a_field_with_empty_string() -> None:
    svc.apply_autologin_config(svc.AutologinConfigPatch(**GOOD, username_selector="#u"))
    svc.apply_autologin_config(svc.AutologinConfigPatch(username_selector=""))
    assert load_user_config().autologin.username_selector == ""


def test_invalid_patch_is_invalid_argument_and_not_saved() -> None:
    with pytest.raises(PaperNestError) as ei:
        svc.apply_autologin_config(svc.AutologinConfigPatch(auth_host="https://x.example"))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert not user_config_path().exists()


def test_cannot_enable_incomplete_config() -> None:
    with pytest.raises(PaperNestError) as ei:
        svc.apply_autologin_config(svc.AutologinConfigPatch(enabled=True))
    assert ei.value.code == ErrorCode.INVALID_ARGUMENT
    assert "认证主机" in ei.value.message
    with pytest.raises(PaperNestError):
        svc.apply_autologin_config(
            svc.AutologinConfigPatch(enabled=True, submit_mode="click", **GOOD)
        )  # click 缺 submit_selector


def test_enable_without_credentials_warns_and_status_not_ready() -> None:
    plan = svc.plan_autologin_config(svc.AutologinConfigPatch(enabled=True, **GOOD))
    assert plan.warnings
    st = svc.apply_autologin_config(svc.AutologinConfigPatch(enabled=True, **GOOD))
    assert st.enabled and not st.complete and not st.ready
    assert st.missing == ["学校账号", "学校密码"]
    svc.set_institution_credentials(FAKE_USER, FAKE_PW)
    st = svc.autologin_status()
    assert st.complete and st.ready and st.missing == []


# ---- autologin.json ----


def test_last_login_roundtrip_has_no_account() -> None:
    svc.set_institution_credentials(FAKE_USER, FAKE_PW)
    assert svc.read_last_login() is None
    svc.write_last_login(
        at=datetime(2026, 12, 14, 10, 0, 0, 123),
        auth_host="auth.example.edu.cn",
        outcome="failed",
        publisher="Wiley",
    )
    last = svc.read_last_login()
    assert last is not None and last.outcome == "failed" and last.publisher == "Wiley"
    assert last.at == "2026-12-14T10:00:00"
    raw = (user_config_dir() / svc.AUTOLOGIN_JSON).read_text("utf-8")
    assert set(json.loads(raw)) == {"at", "auth_host", "outcome", "publisher"}
    assert FAKE_USER not in raw and FAKE_PW not in raw and "?" not in raw
    assert svc.autologin_status().last == last


def test_last_login_corrupt_file_is_ignored() -> None:
    p = user_config_dir() / svc.AUTOLOGIN_JSON
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    assert svc.read_last_login() is None
    p.write_text('{"at": "x", "auth_host": "h", "outcome": "weird"}', encoding="utf-8")
    assert svc.read_last_login() is None


def test_summary_states() -> None:
    assert svc.autologin_summary().state == "unconfigured"
    svc.set_institution_credentials(FAKE_USER, FAKE_PW)
    svc.apply_autologin_config(svc.AutologinConfigPatch(enabled=True, **GOOD))
    assert svc.autologin_summary().state == "ready"
    now = datetime(2026, 12, 14, 9, 0, 0)
    svc.write_last_login(at=now, auth_host=GOOD["auth_host"], outcome="second_factor")
    assert svc.autologin_summary().state == "ready"  # 等用户验证不算失败
    svc.write_last_login(at=now, auth_host=GOOD["auth_host"], outcome="failed")
    s = svc.autologin_summary()
    assert s.state == "last_failed" and s.last_outcome == "failed" and s.last_at


# ---- 出版商规则：平台模板与拼接（共享样例） ----


def test_shared_cases_platforms_equal_packaged_file() -> None:
    assert CASES["platforms"] == load_sso_platforms()


@pytest.mark.parametrize("case", CASES["build"], ids=lambda c: c["name"])
def test_build_sso_url_shared_cases(case: dict[str, Any]) -> None:
    template = case.get("template") or CASES["platforms"][case["platform"]]
    got = build_sso_url(
        template, idp=case["idp"], landing=case["landing"], rule_hosts=case["rule_hosts"]
    )
    assert got == case["expect"]


@pytest.mark.parametrize("case", CASES["allowed"], ids=lambda c: c["url"][:50])
def test_sso_url_allowed_shared_cases(case: dict[str, Any]) -> None:
    assert sso_url_allowed(case["url"], case["rule_hosts"]) is case["expect"]


def test_build_rejects_port_in_landing_and_userinfo() -> None:
    tpl = CASES["platforms"]["atypon"]
    hosts = ["onlinelibrary.wiley.com"]
    idp = "urn:x:y"
    ok = "https://onlinelibrary.wiley.com/doi/10.1/x"
    assert build_sso_url(tpl, idp=idp, landing=ok, rule_hosts=hosts) is not None
    for bad in (
        "https://onlinelibrary.wiley.com:8443/doi/10.1/x",
        "https://user@onlinelibrary.wiley.com/doi/10.1/x",
        "https://evil.example/doi/10.1/x",
    ):
        assert build_sso_url(tpl, idp=idp, landing=bad, rule_hosts=hosts) is None


def test_packaged_rules_have_expected_sso_platforms() -> None:
    by = {r.name: r for r in load_rules()}
    assert by["Wiley"].sso_platform == "atypon" and by["AAAS"].sso_platform == "atypon"
    assert by["ACS"].sso_platform == "shibboleth_sp"
    assert by["Springer Nature (Nature)"].sso_platform == "springer_nature"
    for name in ("Wiley", "ACS"):  # 08c ★ 验收通过（2026-12-15）
        assert by[name].sso_calibrated is True
    for name in ("AAAS", "Springer Nature (Nature)"):
        assert by[name].sso_calibrated is False
    for name in ("Elsevier", "Springer Nature (SpringerLink)", "RSC", "Cell Press"):
        assert by[name].sso_platform is None


def test_loader_rejects_unknown_platform_and_idp_less_template() -> None:
    rule = "- name: X\n  hosts: [x.example]\n  sso_platform: nope\n"
    with pytest.raises(PaperNestError) as ei:
        parse_rules(rule)
    assert ei.value.code == ErrorCode.CONFIG_INVALID and "nope" in ei.value.message
    bad_tpl = "- name: X\n  hosts: [x.example]\n  sso_url_template: 'https://{host}/s?t={target}'\n"
    with pytest.raises(PaperNestError):
        parse_rules(bad_tpl)
    good = "- name: X\n  hosts: [x.example]\n  sso_url_template: 'https://{host}/s?i={idp}'\n"
    assert parse_rules(good)[0].sso_url_template is not None
    with pytest.raises(PaperNestError):
        parse_sso_platforms("p: 'https://h.example/login?x={target}'\n")


def test_template_override_wins_in_build() -> None:
    tpl = "https://{host}/own?i={idp}&t={target_path}"
    got = build_sso_url(
        tpl, idp="urn:a:b", landing="https://x.example/p?q=1", rule_hosts=["x.example"]
    )
    assert got == "https://x.example/own?i=urn%3Aa%3Ab&t=%2Fp%3Fq%3D1"
