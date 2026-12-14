"""com.py 的可测部分：不连接任何真实 Word（COM 行为由规格第 13 节手工清单验证）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.word import com


class FakeComError(Exception):
    def __init__(self, hresult: int) -> None:
        super().__init__(hresult, "fake")
        self.hresult = hresult


@pytest.fixture
def fake_com(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """替换错误类型与时钟：sleep 只推进假时钟，返回睡过的时长。"""
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    monkeypatch.setattr(com, "_COM_ERROR", FakeComError)
    monkeypatch.setattr(com, "_clock", lambda: now[0])
    monkeypatch.setattr(com, "_sleep", sleep)
    return slept


def test_module_importable() -> None:
    assert callable(com.get_word_port)
    assert callable(com.com_session)


def test_not_supported_without_pywin32(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(com, "_HAVE_PYWIN32", False)
    with pytest.raises(PaperNestError) as ei:
        com.get_word_port()
    assert ei.value.code == ErrorCode.NOT_SUPPORTED


def test_session_noop_without_pywin32(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(com, "_HAVE_PYWIN32", False)
    with com.com_session():
        pass


def test_word_not_running(monkeypatch: pytest.MonkeyPatch, fake_com: list[float]) -> None:
    def boom(_: str) -> Any:
        raise FakeComError(-2147221021)  # MK_E_UNAVAILABLE

    monkeypatch.setattr(com, "_HAVE_PYWIN32", True)
    monkeypatch.setattr(com, "_pythoncom", SimpleNamespace(GetActiveObject=boom))
    monkeypatch.setattr(com, "_dynamic", SimpleNamespace())
    with pytest.raises(PaperNestError) as ei:
        com.get_word_port()
    assert ei.value.code == ErrorCode.WORD_UNAVAILABLE
    assert ei.value.details["reason"] == "not_running"


def test_busy_retries_then_succeeds(fake_com: list[float]) -> None:
    calls = []

    def fn() -> str:
        calls.append(1)
        if len(calls) <= 2:
            raise FakeComError(com.RPC_E_CALL_REJECTED)
        return "ok"

    assert com._guard(fn) == "ok"
    assert len(calls) == 3
    assert len(fake_com) == 2


def test_busy_unsigned_hresult_and_retrylater(fake_com: list[float]) -> None:
    calls = []

    def fn() -> int:
        calls.append(1)
        if len(calls) == 1:
            raise FakeComError(com.RPC_E_SERVERCALL_RETRYLATER + (1 << 32))
        return 7

    assert com._guard(fn) == 7


def test_busy_forever_times_out(fake_com: list[float]) -> None:
    def fn() -> None:
        raise FakeComError(com.RPC_E_CALL_REJECTED)

    with pytest.raises(PaperNestError) as ei:
        com._guard(fn)
    assert ei.value.code == ErrorCode.WORD_UNAVAILABLE
    assert ei.value.details["reason"] == "busy"
    assert sum(fake_com) >= com.MAX_BUSY_WAIT


def test_other_com_error_wrapped(fake_com: list[float]) -> None:
    def fn() -> None:
        raise FakeComError(-2146823683)

    with pytest.raises(PaperNestError) as ei:
        com._guard(fn)
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE
    assert not fake_com  # 非忙碌错误不重试


def test_word_gone_is_not_running(fake_com: list[float]) -> None:
    def fn() -> None:
        raise FakeComError(com.RPC_E_DISCONNECTED)

    with pytest.raises(PaperNestError) as ei:
        com._guard(fn)
    assert ei.value.details["reason"] == "not_running"


def test_non_com_exception_passes_through(fake_com: list[float]) -> None:
    def fn() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError):
        com._guard(fn)


def test_proxy_retries_attribute_access(fake_com: list[float]) -> None:
    state = {"n": 0}

    class Obj:
        @property
        def Name(self) -> str:  # noqa: N802
            state["n"] += 1
            if state["n"] == 1:
                raise FakeComError(com.RPC_E_CALL_REJECTED)
            return "doc"

    assert com._Proxy(Obj()).Name == "doc"


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("正文\r", "正文"),
        ("a\x07b", "a b"),
        ("a\x0bb\r", "a b"),
        ("x￼y", "x￼y"),
        ("", ""),
        ("a\rb", "a\rb"),
    ],
)
def test_normalize_text(raw: str, want: str) -> None:
    assert com.normalize_text(raw) == want


def test_u16len() -> None:
    assert com.u16len("abc") == 3
    assert com.u16len("中") == 1
    assert com.u16len("\U0001d49c") == 2


def test_selection_uses_document_window_not_active_window() -> None:
    # 第 5 段自验发现：Application.Selection 属于活动窗口，指定非活动文档时会插错文档
    def sel(name: str) -> SimpleNamespace:
        calls: list[tuple[int, int]] = []
        return SimpleNamespace(name=name, calls=calls, SetRange=lambda a, b: calls.append((a, b)))

    app_sel, doc_sel = sel("app"), sel("doc")
    app = SimpleNamespace(Selection=app_sel)
    doc = SimpleNamespace(TrackRevisions=False, ActiveWindow=SimpleNamespace(Selection=doc_sel))
    cd = com.ComDoc(app, doc, None)  # type: ignore[arg-type]
    assert cd._selection() is doc_sel  # pyright: ignore[reportPrivateUsage]
    cd._cursor_after(SimpleNamespace(Range=SimpleNamespace(End=10)))  # pyright: ignore[reportPrivateUsage]
    assert doc_sel.calls == [(11, 11)]
    assert app_sel.calls == []


def test_add_control_unlocks_locked_control_under_active_selection() -> None:
    # 第 5 段自验发现：活动光标在锁定控件里时 ContentControls.Add 一律失败
    outer = SimpleNamespace(LockContents=True, ParentContentControl=None)
    inner = SimpleNamespace(LockContents=False, ParentContentControl=outer)
    seen: list[bool] = []
    added = SimpleNamespace(Tag="", Title="", LockContentControl=True, LockContents=False)

    def add(_kind: int, _rng: Any) -> SimpleNamespace:
        seen.append(outer.LockContents)
        return added

    app = SimpleNamespace(
        Selection=SimpleNamespace(Range=SimpleNamespace(ParentContentControl=inner))
    )
    doc = SimpleNamespace(TrackRevisions=False)
    cd = com.ComDoc(app, doc, None)  # type: ignore[arg-type]
    rng = SimpleNamespace(ContentControls=SimpleNamespace(Add=add))
    cc = cd._add_control(rng, "papernest:bibliography")  # pyright: ignore[reportPrivateUsage]
    assert seen == [False]  # 加控件时已解锁
    assert outer.LockContents is True and inner.LockContents is False  # 恢复原状
    assert cc.LockContents is True and cc.Tag == "papernest:bibliography"


class _FlakyOle:
    def __init__(self, fails: int, hresult: int) -> None:
        self.fails, self.hresult = fails, hresult

    def GetIDsOfNames(self, name: str) -> int:  # noqa: N802 — COM 方法名
        if self.fails > 0:
            self.fails -= 1
            raise FakeComError(self.hresult)
        return 1


class _FlakyDispatch:
    """模拟 pywin32 dynamic：查名字失败时抛不带原因的 AttributeError。"""

    def __init__(self, fails: int, hresult: int = com.RPC_E_CALL_REJECTED) -> None:
        object.__setattr__(self, "_oleobj_", _FlakyOle(fails, hresult))

    def __getattr__(self, name: str) -> str:
        ole: _FlakyOle = object.__getattribute__(self, "_oleobj_")
        if ole.fails > 0:
            raise AttributeError(f"Item.{name}")
        return "ok"


def test_busy_name_lookup_is_retried(fake_com: list[float]) -> None:
    p = com._Proxy(_FlakyDispatch(fails=2))  # pyright: ignore[reportPrivateUsage]
    assert p.StoryRanges == "ok"
    assert len(fake_com) >= 1  # 退避过


def test_name_lookup_busy_forever_reports_busy(fake_com: list[float]) -> None:
    p = com._Proxy(_FlakyDispatch(fails=10_000))  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(PaperNestError) as ei:
        _ = p.FullName
    assert ei.value.details["reason"] == "busy"


def test_plain_attribute_error_passes_through(fake_com: list[float]) -> None:
    def fn() -> str:
        raise AttributeError("no such member")

    with pytest.raises(AttributeError):
        com._guard(fn)  # pyright: ignore[reportPrivateUsage]


def test_undo_record_suspends_track_revisions() -> None:
    # 第 5 段自验：锁定控件里的修订无法接受，本软件写入期间临时关修订
    events: list[str] = []
    ur = SimpleNamespace(
        IsRecordingCustomRecord=False,
        StartCustomRecord=lambda n: events.append("start"),
        EndCustomRecord=lambda: events.append("end"),
    )
    app = SimpleNamespace(UndoRecord=ur, ScreenUpdating=True)
    doc = SimpleNamespace(TrackRevisions=True)
    cd = com.ComDoc(app, doc, None)  # type: ignore[arg-type]
    with cd.undo_record("x"):
        events.append(f"inside track={doc.TrackRevisions}")
    assert events == ["start", "inside track=False", "end"]
    assert doc.TrackRevisions is True and app.ScreenUpdating is True


def test_activate_only_brings_window_forward() -> None:
    calls: list[str] = []
    app = SimpleNamespace(Activate=lambda: calls.append("app"))
    doc = SimpleNamespace(TrackRevisions=False, Activate=lambda: calls.append("doc"))
    cd = com.ComDoc(app, doc, None)  # type: ignore[arg-type]
    cd.activate()
    assert calls == ["doc", "app"]  # 不选控件、不动选区


def _plain_range(text: str, story: int = 1, start: int = 0) -> SimpleNamespace:
    rng = SimpleNamespace(
        Text=text,
        Start=start,
        End=start + len(text),
        StoryType=story,
        ContentControls=SimpleNamespace(Count=0),
    )
    rng.Collapse = lambda _d: None
    return rng


def test_sentence_at_caret_reads_word_sentence_and_ignores_other_stories() -> None:
    sentence = _plain_range("这是光标所在的一句。\r")
    caret = _plain_range("", story=1)
    caret.Sentences = SimpleNamespace(Item=lambda _n: sentence)
    doc = SimpleNamespace(
        TrackRevisions=False, ActiveWindow=SimpleNamespace(Selection=SimpleNamespace(Range=caret))
    )
    cd = com.ComDoc(SimpleNamespace(), doc, None)  # type: ignore[arg-type]
    assert cd.sentence_at_caret() == "这是光标所在的一句。"
    caret.StoryType = 2  # 脚注
    assert cd.sentence_at_caret() == ""
