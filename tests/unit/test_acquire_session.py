"""浏览器会话的接入：context 装配、acquire status/login/logout（规格 08 第 7.2、9 节）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from typer.testing import CliRunner

from papernest.adapters.browser import EdgeSession
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.main import app
from papernest.services import acquire as svc
from papernest.services.context import ServiceContext
from tests.helpers.fake_browser import FakeBrowserSession
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    monkeypatch.setattr("papernest.adapters.secrets.get_secret", lambda name: None)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


def _env(monkeypatch: pytest.MonkeyPatch, *, pw: bool = True, edge: str | None = "C:/e/msedge.exe"):
    monkeypatch.setattr("papernest.services.acquire.playwright_installed", lambda: pw)
    monkeypatch.setattr(
        "papernest.services.acquire.find_edge", lambda: Path(edge) if edge else None
    )


# ---- context ----


def test_online_context_builds_idle_edge_session(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path, adapters="online")
    try:
        assert isinstance(ctx.browser, EdgeSession)
        assert ctx.browser._thread is None and ctx.browser._queue is None  # 没起线程
        assert not ctx.library.browser_dir.joinpath("profile").exists()  # 没碰配置目录
    finally:
        ctx.close()


def test_offline_and_none_context_have_no_browser(small_lib_path: Path) -> None:
    for mode in ("none", "offline"):
        ctx = ServiceContext.open(small_lib_path, adapters=mode)  # type: ignore[arg-type]
        try:
            assert ctx.browser is None
        finally:
            ctx.close()


def test_context_close_closes_browser(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    fake = FakeBrowserSession()
    ctx.browser = fake
    ctx.close()
    assert fake.close_count == 1


def test_browser_dir_is_under_state_dir(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        assert ctx.library.browser_dir == ctx.library.state_dir / "browser"
    finally:
        ctx.close()


# ---- status ----


def test_status_reports_playwright_and_edge(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        _env(monkeypatch, pw=False, edge=None)
        st = svc.acquire_status(ctx)
        assert st.playwright_installed is False and st.edge_path is None
        # 没开机构下载时只报字段，不提示
        assert not any("uv sync" in h or "Edge" in h for h in st.hints)
        ctx.library.config.acquire.institutional = True
        st = svc.acquire_status(ctx)
        assert any("uv sync --extra acquire" in h for h in st.hints)
        assert any("Edge" in h for h in st.hints)
        _env(monkeypatch, pw=True, edge="C:/e/msedge.exe")
        st = svc.acquire_status(ctx)
        assert st.playwright_installed is True and st.edge_path.endswith("msedge.exe")  # type: ignore[union-attr]
        assert not any("uv sync" in h or "Edge" in h for h in st.hints)
    finally:
        ctx.close()


# ---- open_login ----


def test_open_login_uses_config_url_by_default(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        fake = FakeBrowserSession()
        ctx.browser = fake
        svc.open_login(ctx)
        svc.open_login(ctx, "https://login.example.test/")
        assert fake.opened_urls == [None, "https://login.example.test/"]
        ctx.library.config.acquire.login_url = "https://lib.example.test/"
        svc.open_login(ctx)
        assert fake.opened_urls[-1] == "https://lib.example.test/"
    finally:
        ctx.close()


def test_open_login_errors(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        with pytest.raises(PaperNestError) as ei:
            svc.open_login(ctx)  # 没装配浏览器
        assert ei.value.code == ErrorCode.NOT_SUPPORTED
        ctx.browser = FakeBrowserSession(available=False)
        _env(monkeypatch, pw=False)
        with pytest.raises(PaperNestError) as ei:
            svc.open_login(ctx)
        assert ei.value.code == ErrorCode.NOT_SUPPORTED and "uv sync" in ei.value.message
        _env(monkeypatch, pw=True, edge=None)
        with pytest.raises(PaperNestError) as ei:
            svc.open_login(ctx)
        assert "Edge" in ei.value.message and "uv sync" not in ei.value.message
    finally:
        ctx.close()


# ---- logout ----


def _seed_session(ctx: ServiceContext) -> None:
    prof = ctx.library.browser_dir / "profile" / "Default"
    prof.mkdir(parents=True)
    (prof / "Cookies").write_text("secret-cookie")
    (ctx.library.browser_dir / "downloads").mkdir()
    (ctx.library.browser_dir / "downloads" / "tmp.pdf").write_bytes(b"%PDF-")


def test_plan_and_apply_logout(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        fake = FakeBrowserSession()
        ctx.browser = fake
        plan = svc.plan_logout(ctx)
        assert plan.files == 0 and "不进回收区" in plan.message
        _seed_session(ctx)
        plan = svc.plan_logout(ctx)
        assert plan.files == 2 and plan.exists and plan.path.endswith("browser")
        assert fake.close_count == 0  # 预览不关浏览器、不删文件
        assert (ctx.library.browser_dir / "profile").exists()
        res = svc.apply_logout(ctx)
        assert res.removed_files == 2 and fake.close_count == 1
        assert list(ctx.library.browser_dir.iterdir()) == []  # 目录重建为空
        assert not (ctx.library.state_dir / "trash").exists() or not any(
            "Cookies" in str(p) for p in (ctx.library.state_dir / "trash").rglob("*")
        )
    finally:
        ctx.close()


def test_apply_logout_without_browser_or_directory(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        import shutil

        shutil.rmtree(ctx.library.browser_dir, ignore_errors=True)
        plan = svc.plan_logout(ctx)
        assert plan.exists is False and plan.files == 0
        assert svc.apply_logout(ctx).removed_files == 0
    finally:
        ctx.close()


def test_backup_skips_browser_dir(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        _seed_session(ctx)
        dest = ctx.library.backup()
        assert not any("Cookies" in p.name or p.name == "browser" for p in dest.rglob("*"))
    finally:
        ctx.close()


# ---- CLI ----


def run(lib: Path, *args: str, input: str | None = None) -> tuple[int, str, str]:
    r = runner.invoke(app, ["--library", str(lib), *args], input=input)
    return r.exit_code, r.stdout, r.stderr


def j(out: str) -> Any:
    return json.loads(out)


@pytest.fixture
def fake_edge(monkeypatch: pytest.MonkeyPatch) -> list[FakeBrowserSession]:
    made: list[FakeBrowserSession] = []

    def build(root: Path, *, login_url: str | None, rules: Any = None) -> FakeBrowserSession:
        f = FakeBrowserSession()
        made.append(f)
        return f

    monkeypatch.setattr("papernest.adapters.browser.EdgeSession", build)
    return made


def test_cli_login_non_tty_does_not_block(
    small_lib_path: Path, fake_edge: list[FakeBrowserSession]
) -> None:
    code, out, err = run(small_lib_path, "acquire", "login", "--url", "https://x.example.test/")
    assert code == 0, (out, err)
    assert "已打开 Edge 窗口" in out and "按回车" in out and "不等待" in out
    assert fake_edge[0].opened_urls == ["https://x.example.test/"]
    assert fake_edge[0].close_count == 1  # 上下文退出时关闭


def test_cli_login_tty_waits_for_enter(
    small_lib_path: Path, fake_edge: list[FakeBrowserSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("papernest.interfaces.cli.commands.acquire._stdin_is_tty", lambda: True)
    code, out, _ = run(small_lib_path, "acquire", "login", input="\n")
    assert code == 0 and "不等待" not in out
    assert fake_edge[0].opened_urls == [None] and fake_edge[0].close_count == 1
    # 输入流结束（EOF）也不报错
    code, _, _ = run(small_lib_path, "acquire", "login", input="")
    assert code == 0


def test_cli_login_unavailable(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, pw=False)
    # 换成不可用的替身，免得测试机上真有 Edge 时被拉起
    monkeypatch.setattr(
        "papernest.adapters.browser.EdgeSession",
        lambda root, *, login_url, rules=None: FakeBrowserSession(available=False),
    )
    code, out, _ = run(small_lib_path, "acquire", "login", "--json")
    assert code == 1 and j(out)["error"]["code"] == "not_supported"


def test_cli_logout_preview_then_apply(
    small_lib_path: Path, fake_edge: list[FakeBrowserSession]
) -> None:
    ctx = ServiceContext.open(small_lib_path)
    _seed_session(ctx)
    ctx.close()
    code, out, _ = run(small_lib_path, "acquire", "logout")
    assert code == 0 and "将清除浏览器登录会话（直接删除，不进回收区）" in out
    assert "加 --apply" in out and (small_lib_path / ".papernest/browser/profile").exists()
    code, out, _ = run(small_lib_path, "acquire", "logout", "--json")
    assert j(out)["files"] == 2
    code, out, _ = run(small_lib_path, "acquire", "logout", "--apply")
    assert code == 0 and "已清除浏览器登录会话" in out
    assert not (small_lib_path / ".papernest/browser/profile").exists()
    assert fake_edge[-1].close_count >= 1  # apply 先关一次，上下文退出再关一次
    code, out, _ = run(small_lib_path, "acquire", "logout", "--apply", "--json")
    assert code == 0 and j(out)["removed_files"] == 0


def test_cli_status_json_has_playwright_and_edge(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch, fake_edge: list[FakeBrowserSession]
) -> None:
    _env(monkeypatch, pw=True, edge="C:/e/msedge.exe")
    code, out, _ = run(small_lib_path, "acquire", "status", "--json")
    body = j(out)
    assert code == 0 and body["playwright_installed"] is True
    assert body["edge_path"].endswith("msedge.exe")
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert "playwright：已安装" in out and "msedge.exe" in out
    _env(monkeypatch, pw=False, edge=None)
    code, out, _ = run(small_lib_path, "acquire", "status", "--json")
    assert j(out)["playwright_installed"] is False and j(out)["edge_path"] is None
    code, out, _ = run(small_lib_path, "acquire", "status")
    assert "playwright：未安装" in out and "Edge：未找到" in out
