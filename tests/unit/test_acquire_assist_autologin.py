"""协助下载的自动登录（规格 08c 第 4、8.2 节）：begin 各分支、凭据下发六个前提、结果、不泄露。

用 `FakeReceiver` 直接调用处理器，不开端口、不触网；账号密码是替身字符串。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from papernest.adapters import secrets
from papernest.adapters.base import LoginCredentials
from papernest.core.library import save_user_config, user_config_dir
from papernest.core.models import AutologinCfg, UserConfig
from papernest.services.acquire_assist import AssistParams, AssistResult, plan_assist
from papernest.services.autologin import AUTOLOGIN_JSON, read_last_login
from tests.helpers.fake_receiver import Rejected
from tests.unit.test_acquire_assist_extension import DOIS, Rig, _pdf

FAKE_USER = "fakeuser-zz9"
FAKE_PW = "fake-pw-Zz!9-never-real"
AUTH = "auth.example.edu.cn"
IDP = "https://idp.example.edu.cn/idp/shibboleth"
ACS = "pubs.acs.org"
WILEY = "onlinelibrary.wiley.com"


def landing(host: str, n: int = 0) -> str:
    return f"https://{host}/doi/{DOIS[n]}"


def configure(**over: Any) -> None:
    kw: dict[str, Any] = {"enabled": True, "auth_host": AUTH, "idp_entity_id": IDP}
    kw.update(over)
    save_user_config(UserConfig(autologin=AutologinCfg(**kw)))


@pytest.fixture
def rig(small_lib_path: Path, tmp_path: Path) -> Rig:
    return Rig(small_lib_path, tmp_path)


@pytest.fixture
def ready() -> None:
    configure()
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)


def in_session(rig: Rig, n: int = 2, **kw: Any) -> list[Any]:
    """起 assist，在第一次 sleep 里取出处理器并跑脚本；返回脚本里收集的东西。"""
    for i in range(n):
        rig.want(i)
    box: list[Any] = []
    rig.steps = [lambda: box.append(rig.rcv)]
    rig.run(**kw)
    return box


def run_script(rig: Rig, script: Any, n: int = 2, **kw: Any) -> AssistResult:
    for i in range(n):
        rig.want(i)
    rig.steps = [script]
    return rig.run(**kw)


# ---- 会话装配与计划 ----


def test_plan_states(rig: Rig, ready: None) -> None:
    rig.want(0)
    params = AssistParams(watch_dir=str(rig.dl))
    assert plan_assist(rig.ctx, params).autologin == "ready"
    off = AssistParams(watch_dir=str(rig.dl), autologin=False)
    assert plan_assist(rig.ctx, off).autologin == "off"
    no_ext = AssistParams(watch_dir=str(rig.dl), extension=False)
    assert plan_assist(rig.ctx, no_ext).autologin == "off"
    assert AssistParams().autologin is True


def test_plan_off_when_not_enabled(rig: Rig) -> None:
    rig.want(0)
    assert plan_assist(rig.ctx, AssistParams(watch_dir=str(rig.dl))).autologin == "off"


def test_plan_incomplete_lists_what_is_missing(rig: Rig) -> None:
    configure()  # 开了但没存账号密码
    rig.want(0)
    plan = plan_assist(rig.ctx, AssistParams(watch_dir=str(rig.dl)))
    assert plan.autologin == "incomplete"
    assert any("自动登录未配置完整" in w and "学校账号" in w for w in plan.warnings)


def test_disabled_session_has_no_autologin_and_begin_stops(rig: Rig) -> None:
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)  # 凭据在，但没启用
    seen: dict[str, Any] = {}

    def step() -> None:
        seen["session"] = rig.rcv.session()
        seen["begin"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        with pytest.raises(Rejected):
            rig.rcv.login_credentials(DOIS[0], AUTH)

    res = run_script(rig, step, n=1)
    assert seen["session"].autologin is None
    assert seen["begin"].go is False and seen["begin"].stop == "login_required"
    assert res.autologin == "unused"


def test_no_autologin_param_degrades_to_8b(rig: Rig, ready: None) -> None:
    seen: dict[str, Any] = {}

    def step() -> None:
        seen["session"] = rig.rcv.session()
        seen["begin"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))

    run_script(rig, step, n=1, autologin=False)
    assert seen["session"].autologin is None and seen["begin"].stop == "login_required"


def test_incomplete_config_warns_in_result_and_acts_like_off(rig: Rig) -> None:
    configure()
    seen: dict[str, Any] = {}
    res = run_script(rig, lambda: seen.update(s=rig.rcv.session()), n=1)
    assert seen["s"].autologin is None
    assert any("自动登录未配置完整" in w for w in res.warnings)


def test_session_autologin_object_is_non_secret(rig: Rig, ready: None) -> None:
    seen: dict[str, Any] = {}

    def step() -> None:
        s = rig.rcv.session()
        seen["al"] = s.autologin
        seen["json"] = s.model_dump_json()

    run_script(rig, step, n=1)
    al = seen["al"]
    assert (al.auth_host, al.login_wait_s, al.state) == (AUTH, 120, "idle")
    assert (al.submit_settle_s, al.form_wait_s) == (15, 10)
    assert FAKE_USER not in seen["json"] and FAKE_PW not in seen["json"]
    assert IDP not in seen["json"]  # entityID 与选择器等不下发
    assert "sso_platform" not in seen["json"] and "sso_calibrated" not in seen["json"]


# ---- login/begin 各分支 ----


def test_begin_go_builds_direct_url_and_marks_running(rig: Rig, ready: None) -> None:
    seen: dict[str, Any] = {}

    def step() -> None:
        seen["d"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        seen["state"] = rig.rcv.session().autologin.state  # type: ignore[union-attr]

    run_script(rig, step)
    d = seen["d"]
    assert d.go is True and d.wait is False and d.stop is None
    assert d.sso_url == (
        "https://pubs.acs.org/Shibboleth.sso/Login?entityID="
        "https%3A%2F%2Fidp.example.edu.cn%2Fidp%2Fshibboleth&target="
        f"https%3A%2F%2Fpubs.acs.org%2Fdoi%2F{DOIS[0].replace('/', '%2F')}"
    )
    assert seen["state"] == "running"


def test_begin_stop_reasons_before_gate(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        # 主机没有 SSO 入口的规则
        out["no_sso_rule"] = rig.rcv.login_begin(
            DOIS[0], "sciencedirect.com", landing("sciencedirect.com")
        )
        # 不在任何规则里的主机
        out["no_rule"] = rig.rcv.login_begin(DOIS[0], "unknown.example", landing("unknown.example"))
        # landing 主机与 host 不一致
        out["mismatch"] = rig.rcv.login_begin(DOIS[0], ACS, landing(WILEY))
        # landing 是 http
        out["http"] = rig.rcv.login_begin(DOIS[0], ACS, f"http://{ACS}/doi/x")
        # 第二篇已有结论（claim 后报了 not_pdf）：既不是 pending 也不是 claimed
        rig.rcv.claim(DOIS[1])
        rig.rcv.report(DOIS[1], "not_pdf")
        out["done"] = rig.rcv.login_begin(DOIS[1], ACS, landing(ACS, 1))
        # 之后第一篇仍可正常 begin（前面的拒绝没有消耗名额）
        out["ok"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))

    run_script(rig, step)
    for k in ("no_sso_rule", "no_rule", "mismatch", "http", "done"):
        assert (out[k].go, out[k].stop) == (False, "login_required"), k
    assert out["ok"].go is True


def test_each_doi_begins_at_most_once(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        out["a"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        out["b"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))

    run_script(rig, step)
    assert out["a"].go and out["b"].stop == "login_required"


def test_other_doi_waits_while_running_then_already_logged_in_after_done(
    rig: Rig, ready: None
) -> None:
    """同一家出版商登录成功后，同家另一篇 begin 得 already_logged_in。"""
    out: dict[str, Any] = {}

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        out["wait"] = rig.rcv.login_begin(DOIS[1], ACS, landing(ACS, 1))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")
        out["done"] = rig.rcv.login_begin(DOIS[1], ACS, landing(ACS, 1))
        out["state"] = rig.rcv.session().autologin.state  # type: ignore[union-attr]
        out["paused"] = rig.rcv.session().paused

    res = run_script(rig, step)
    assert (out["wait"].go, out["wait"].wait, out["wait"].stop) == (False, True, None)
    assert (out["done"].go, out["done"].stop) == (False, "already_logged_in")
    assert out["state"] == "done" and out["paused"] is None
    assert res.autologin == "ok" and res.paused is None


def test_other_publisher_after_done_opens_new_running(rig: Rig, ready: None) -> None:
    """学校会话按认证主机共享，但每家出版商要各走一次 SAML：换一家再开一次 running。

    第二次 running 若又到认证页，可再下发一次凭据（每会话至多 2 次）；之后第三家被挡。
    """
    out: dict[str, Any] = {}

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")
        out["wiley"] = rig.rcv.login_begin(DOIS[1], WILEY, landing(WILEY, 1))
        out["cred2"] = rig.rcv.login_credentials(DOIS[1], AUTH)
        rig.rcv.login_result(DOIS[1], "ok")
        out["acs_again"] = rig.rcv.login_begin(DOIS[2], ACS, landing(ACS, 2))
        out["nature"] = rig.rcv.login_begin(
            DOIS[3], "www.nature.com", f"https://www.nature.com/articles/x{3}"
        )

    run_script(rig, step, n=4)
    assert out["wiley"].go and out["wiley"].sso_url.startswith(f"https://{WILEY}/action/ssostart?")
    assert out["cred2"] is not None
    assert out["acs_again"].stop == "already_logged_in"
    assert (out["nature"].go, out["nature"].stop) == (False, "login_failed")  # 已下发 2 次


def test_failed_pauses_batch_and_blocks_everything_after(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "failed")
        out["session"] = rig.rcv.session()
        out["begin"] = rig.rcv.login_begin(DOIS[1], WILEY, landing(WILEY, 1))
        out["claim"] = rig.rcv.claim(DOIS[1])

    res = run_script(rig, step)
    assert out["session"].autologin.state == "failed"
    assert out["session"].paused.reason == "login_failed"
    assert "检查账号密码" in out["session"].paused.hint
    assert out["begin"].stop == "login_failed" and out["claim"].stop == "login_failed"
    assert res.paused is not None and res.paused.reason == "login_failed"
    assert res.autologin == "failed"
    last = read_last_login()
    assert last is not None and last.outcome == "failed" and last.publisher == "ACS"
    assert last.auth_host == AUTH


def test_second_factor_pauses_gate_not_batch_then_ok_resumes(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "second_factor")
        s = rig.rcv.session()
        out["gate"], out["paused"] = s.autologin.state, s.paused  # type: ignore[union-attr]
        out["other"] = rig.rcv.login_begin(DOIS[1], WILEY, landing(WILEY, 1))
        out["claim"] = rig.rcv.claim(DOIS[1])  # 整批没暂停：别的篇仍可 claim
        rig.rcv.login_result(DOIS[0], "ok")
        out["after"] = rig.rcv.session().autologin.state  # type: ignore[union-attr]

    res = run_script(rig, step)
    assert out["gate"] == "paused" and out["paused"] is None
    assert out["other"].stop == "second_factor"
    assert out["claim"].go is True
    assert out["after"] == "done" and res.autologin == "ok"


def test_captcha_maps_to_second_factor_in_result(rig: Rig, ready: None) -> None:
    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "captcha")

    res = run_script(rig, step, n=1)
    assert res.autologin == "second_factor" and res.paused is None
    last = read_last_login()
    assert last is not None and last.outcome == "captcha"


@pytest.mark.parametrize("outcome,hint_part", [("timeout", "重新运行"), ("no_permission", "授权")])
def test_timeout_and_no_permission_pause_login_required(
    rig: Rig, ready: None, outcome: Any, hint_part: str
) -> None:
    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_result(DOIS[0], outcome)

    res = run_script(rig, step, n=1)
    assert res.paused is not None and res.paused.reason == "login_required"
    assert hint_part in res.paused.hint
    assert res.autologin == "timeout"
    last = read_last_login()
    assert last is not None and last.outcome == outcome


def test_ok_writes_last_login_and_non_owner_result_is_ignored(rig: Rig, ready: None) -> None:
    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_result(DOIS[1], "failed")  # 不是正在登录的那篇：忽略
        assert rig.rcv.session().paused is None
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")

    res = run_script(rig, step)
    assert res.autologin == "ok" and res.paused is None
    last = read_last_login()
    assert last is not None and last.outcome == "ok" and last.publisher == "ACS"


# ---- 第 4.3 节六个前提：缺一个 credentials 就是 409 ----


def begin_ok(rig: Rig) -> None:
    assert rig.rcv.login_begin(DOIS[0], ACS, landing(ACS)).go


def test_credentials_happy_path_payload(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        begin_ok(rig)
        out["c"] = rig.rcv.login_credentials(DOIS[0], AUTH)

    run_script(rig, step)
    c: LoginCredentials = out["c"]
    assert (c.username, c.password) == (FAKE_USER, FAKE_PW)
    sel = c.selectors.model_dump()
    assert sel == {
        "username": "",
        "password": "",
        "submit": "",
        "submit_mode": "auto",
        "submit_texts": ["登录", "登 录", "log in", "login", "sign in", "登入"],
        "form_wait_ms": 10000,
        "submit_settle_ms": 15000,
    }
    assert "短信验证码" in c.second_factor_markers and c.error_markers == []
    assert FAKE_PW not in repr(c) and FAKE_USER not in repr(c)  # repr 不带明文


def test_credentials_use_configured_selectors(rig: Rig) -> None:
    configure(
        username_selector="#u",
        password_selector="#p",
        submit_mode="click",
        submit_selector="button.go",
        error_markers=["密码错误"],
        form_wait_seconds=7,
        submit_settle_seconds=9,
    )
    secrets.set_institution_credentials(FAKE_USER, FAKE_PW)
    out: dict[str, Any] = {}

    def step() -> None:
        begin_ok(rig)
        out["c"] = rig.rcv.login_credentials(DOIS[0], AUTH)

    run_script(rig, step)
    s = out["c"].selectors
    assert (s.username, s.password, s.submit, s.submit_mode) == ("#u", "#p", "button.go", "click")
    assert (s.form_wait_ms, s.submit_settle_ms) == (7000, 9000)
    assert out["c"].error_markers == ["密码错误"]


def test_premise_gate_not_running_before_begin(rig: Rig, ready: None) -> None:
    def step() -> None:
        with pytest.raises(Rejected) as ei:
            rig.rcv.login_credentials(DOIS[0], AUTH)
        assert (ei.value.status, ei.value.code) == (409, "not_in_session")

    run_script(rig, step)


def test_premise_doi_must_be_owner(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        with pytest.raises(Rejected) as ei:
            rig.rcv.login_credentials(DOIS[1], AUTH)
        assert ei.value.status == 409
        with pytest.raises(Rejected):
            rig.rcv.login_credentials("10.5555/not.in.session", AUTH)

    run_script(rig, step)


@pytest.mark.parametrize(
    "bad_host",
    [
        "AUTH.example.edu.cn",
        "sub.auth.example.edu.cn",
        "example.edu.cn",
        "evil.example",
        "x" + AUTH,
    ],
)
def test_premise_auth_host_must_equal_config_exactly(rig: Rig, ready: None, bad_host: str) -> None:
    def step() -> None:
        begin_ok(rig)
        with pytest.raises(Rejected) as ei:
            rig.rcv.login_credentials(DOIS[0], bad_host)
        assert ei.value.status == 409
        # 没有因为一次错误请求消耗名额
        assert rig.rcv.login_credentials(DOIS[0], AUTH).username == FAKE_USER

    run_script(rig, step)


def test_premise_issued_once_per_running(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        rig.rcv.login_credentials(DOIS[0], AUTH)
        with pytest.raises(Rejected):
            rig.rcv.login_credentials(DOIS[0], AUTH)

    run_script(rig, step)


def test_premise_no_credentials_after_result(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")
        with pytest.raises(Rejected):
            rig.rcv.login_credentials(DOIS[0], AUTH)

    run_script(rig, step)


def test_premise_per_session_cap_of_two(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        handler = rig.rcv.handler
        gate = handler.login_gates[AUTH]  # type: ignore[union-attr]
        gate.attempts = 2  # 模拟本会话已下发过两次
        with pytest.raises(Rejected):
            rig.rcv.login_credentials(DOIS[0], AUTH)
        gate.state = "idle"
        assert rig.rcv.login_begin(DOIS[1], WILEY, landing(WILEY, 1)).stop == "login_failed"

    run_script(rig, step)


def test_premise_session_closed_after_assist_ends(rig: Rig, ready: None) -> None:
    box: list[Any] = []

    def step() -> None:
        begin_ok(rig)
        box.append(rig.rcv.handler)

    run_script(rig, step)
    assert not rig.rcv.running
    handler = box[0]
    assert handler.login_credentials(DOIS[0], AUTH) is None  # 任务结束后不再下发


def test_premise_credentials_missing_in_store(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        secrets.delete_institution_credentials()  # 会话中途被删
        with pytest.raises(Rejected):
            rig.rcv.login_credentials(DOIS[0], AUTH)

    run_script(rig, step)


def test_attempts_counted_per_issue(rig: Rig, ready: None) -> None:
    def step() -> None:
        begin_ok(rig)
        gate = rig.rcv.handler.login_gates[AUTH]  # type: ignore[union-attr]
        assert gate.attempts == 0
        rig.rcv.login_credentials(DOIS[0], AUTH)
        assert gate.attempts == 1

    run_script(rig, step)


# ---- 不泄露 ----


class RecordingJob:
    job_id: str | None = "job-rec"

    def __init__(self) -> None:
        self.logs: list[str] = []
        self.progress_msgs: list[str] = []
        self.snapshots: list[str] = []

    def progress(self, done: int, total: int, message: str = "") -> None:
        self.progress_msgs.append(message)

    def log(self, text: str) -> None:
        self.logs.append(text)

    def check_cancelled(self) -> None:
        return None

    def snapshot(self, data: dict[str, Any]) -> None:
        self.snapshots.append(json.dumps(data, ensure_ascii=False))


def test_no_plaintext_credentials_anywhere(
    rig: Rig, ready: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    job = RecordingJob()
    rig.want(0)
    rig.want(1)

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        c = rig.rcv.login_credentials(DOIS[0], AUTH)
        assert c.password == FAKE_PW
        rig.rcv.login_result(DOIS[0], "ok")
        # 登录后照常 claim 并交一个 PDF，让 acquire_log 与清单都有内容
        rig.rcv.claim(DOIS[0])
        rig.rcv.deliver(DOIS[0], _pdf(0))

    rig.steps = [step]
    res = rig.run(job=job)  # type: ignore[arg-type]
    assert res.caught == 1 and res.autologin == "ok"

    haystacks: dict[str, str] = {
        "job.logs": "\n".join(job.logs),
        "job.progress": "\n".join(job.progress_msgs),
        "job.snapshots": "\n".join(job.snapshots),
        "AssistResult": res.model_dump_json(),
        "caplog": caplog.text,
        "acquire_log": json.dumps(rig.log_rows(), ensure_ascii=False, default=str),
        "wanted": json.dumps(
            [w.model_dump(mode="json") for w in rig.ctx.state.wanted_list()], ensure_ascii=False
        ),
    }
    for p in user_config_dir().rglob("*"):
        if p.is_file():
            haystacks[f"file:{p.name}"] = p.read_text("utf-8", errors="replace")
    assert (user_config_dir() / AUTOLOGIN_JSON).is_file()
    for name, text in haystacks.items():
        assert FAKE_USER not in text, name
        assert FAKE_PW not in text, name
    assert job.snapshots and job.logs  # 确实有内容可查


def test_login_is_not_an_acquire_log_row(rig: Rig, ready: None) -> None:
    job = RecordingJob()
    rig.want(0)

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_result(DOIS[0], "failed")

    rig.steps = [step]
    res = rig.run(job=job)  # type: ignore[arg-type]
    assert res.autologin == "failed"
    # 登录不是下载请求：不写 acquire_log
    assert rig.log_rows() == []


def test_session_carries_markers_and_wait_has_retry_hint(rig: Rig, ready: None) -> None:
    out: dict[str, Any] = {}

    def step() -> None:
        out["al"] = rig.rcv.session().autologin
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        out["wait"] = rig.rcv.login_begin(DOIS[1], WILEY, landing(WILEY, 1))

    run_script(rig, step)
    assert "短信验证码" in out["al"].second_factor_markers and out["al"].error_markers == []
    assert out["wait"].wait and out["wait"].retry_after_s == 30


@pytest.mark.parametrize(
    "outcome,verdict", [("failed", "login_failed"), ("timeout", "login_required")]
)
def test_owner_item_gets_verdict_without_extension_report(
    rig: Rig, ready: None, outcome: Any, verdict: str
) -> None:
    w0 = rig.want(0)
    rig.want(1)

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_result(DOIS[0], outcome)

    rig.steps = [step]
    res = rig.run()
    assert res.paused is not None and res.paused.reason == verdict
    row = rig.ctx.state.wanted_get(w0.id)
    assert row is not None and row.failure_reason == verdict and row.attempts == 1


# ---- 取回的不是 PDF 再转登录（规格 08c 5.2 第 2 条，10d ★ 验收发现） ----


def test_claimed_item_can_begin_login_and_claim_again(rig: Rig, ready: None) -> None:
    """未登录页也带 citation_pdf_url：先 claim、取回网页，再 begin。

    那次请求记 not_pdf，登录后再领一次。
    """
    out: dict[str, Any] = {}

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], ACS).go
        out["begin"] = rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        out["state"] = {i.doi: i.state for i in rig.rcv.session().items}[DOIS[0]]
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")
        out["claim2"] = rig.rcv.claim(DOIS[0], ACS)
        rig.rcv.deliver(DOIS[0], _pdf(0))

    res = run_script(rig, step, n=1)
    assert out["begin"].go and out["state"] == "pending"
    assert out["claim2"].go
    assert res.caught == 1 and res.autologin == "ok"
    rows = rig.log_rows("extension")
    assert [r["outcome"] for r in rows] == ["not_pdf", "ok"]
    assert "转自动登录" in rows[0]["detail"]


def test_claimed_item_after_publisher_done_is_reopened_for_retry(rig: Rig, ready: None) -> None:
    """同家已登录过：回 already_logged_in，且把本篇放回 pending，扩展重载后可再领一次。"""
    out: dict[str, Any] = {}

    def step() -> None:
        rig.rcv.login_begin(DOIS[0], ACS, landing(ACS))
        rig.rcv.login_credentials(DOIS[0], AUTH)
        rig.rcv.login_result(DOIS[0], "ok")
        assert rig.rcv.claim(DOIS[1], ACS).go
        out["begin"] = rig.rcv.login_begin(DOIS[1], ACS, landing(ACS, 1))
        out["state"] = {i.doi: i.state for i in rig.rcv.session().items}[DOIS[1]]

    run_script(rig, step)
    assert out["begin"].stop == "already_logged_in"
    assert out["state"] == "pending"


def test_claimed_item_without_sso_rule_stays_claimed(rig: Rig, ready: None) -> None:
    """规则没有 SSO 入口：begin 回 login_required，不动那次领取，扩展照原结论报 not_pdf。"""
    out: dict[str, Any] = {}

    def step() -> None:
        assert rig.rcv.claim(DOIS[0], "www.sciencedirect.com").go
        out["begin"] = rig.rcv.login_begin(
            DOIS[0], "www.sciencedirect.com", f"https://www.sciencedirect.com/science/article/{0}"
        )
        out["state"] = {i.doi: i.state for i in rig.rcv.session().items}[DOIS[0]]

    run_script(rig, step, n=1)
    assert out["begin"].stop == "login_required"
    assert out["state"] == "claimed"
