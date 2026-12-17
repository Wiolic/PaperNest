# pyright: reportMissingImports=false
"""pywin32 实现的 Word 端口（规格 10 第 4.3 节）。

全仓库只有本文件可 import win32com / pythoncom / pywintypes。

要点：
- 迟绑定（dynamic）连接已在运行的 Word，不用 Dispatch（会启动 Word），也不写 gen_py 缓存。
- 每个 COM 调用都过 `_guard`：忙碌重试至多 10 秒，其余 com_error 转 PaperNestError。
- COM 对象一律包在 `_Proxy` 里（类型 Any），属性读写与调用自动带重试。
- 全进程锁在服务层（`word_lock`），本文件不另建锁；线程初始化见 `com_session`。
- 控件内部的局部偏移换算（给 run 上格式）只在**同一控件 Range 内**进行，且按 UTF-16 单位计；
  跨段落定位一律用 Range 对象。不保存文档。
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from papernest.core.errors import ErrorCode, PaperNestError, word_unavailable
from papernest.services.word.port import (
    BIB_TAG,
    CITE_PREFIX,
    OBJECT_MARK,
    ControlRef,
    DocInfo,
    DocPort,
    FieldRef,
    ParagraphText,
    SelectionInfo,
    WordPort,
)
from papernest.services.word.render import Run, Runs

try:  # 非 Windows 或没装 pywin32：模块仍可导入，get_word_port() 抛 not_supported
    import pythoncom as _pythoncom
    import pywintypes as _pywintypes
    import win32com.client.dynamic as _dynamic

    _HAVE_PYWIN32 = True
    _COM_ERROR: type[BaseException] = _pywintypes.com_error
except ImportError:  # pragma: no cover - 取决于环境
    _pythoncom = None
    _dynamic = None
    _HAVE_PYWIN32 = False

    class _FallbackComError(Exception):
        pass

    _COM_ERROR = _FallbackComError

STORE_NS = "urn:papernest:word:v1"
CITE_TITLE = "PaperNest"
BIB_TITLE = "PaperNest 参考文献"

RPC_E_CALL_REJECTED = -2147418111
RPC_E_SERVERCALL_RETRYLATER = -2147417846
_BUSY = {RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER}
RPC_E_DISCONNECTED = -2147417848
RPC_S_SERVER_UNAVAILABLE = -2147023174
RPC_S_CALL_FAILED = -2147023170
RPC_S_UNKNOWN_IF = -2147023179  # 0x800706B5：进程那头的接口已不在（Word 重启后旧句柄）
RPC_S_INTERNAL_ERROR = -2147023130  # 0x800706E6
_GONE = {
    RPC_E_DISCONNECTED,
    RPC_S_SERVER_UNAVAILABLE,
    RPC_S_CALL_FAILED,
    RPC_S_UNKNOWN_IF,
    RPC_S_INTERNAL_ERROR,
}
MAX_BUSY_WAIT = (
    8.0  # 单个 COM 调用的总等待上限（秒）；留出余量让界面在 10 秒内提示（规格第 13 节第 12 项）
)

# Word 枚举
_WD_COLLAPSE_END = 0
_WD_RICH_TEXT = 0
_WD_MAIN_STORY = 1
_WD_NO_PROTECTION = -1
_WD_WITHIN_TABLE = 12
_WD_SELECTION_IP = 1
_WD_STYLE_NORMAL = -1
_WD_STYLE_HEADING1 = -2
_WD_STYLE_BIBLIOGRAPHY = -266
# 参考文献表的悬挂缩进 0.75 cm（10e 验收：照用户 JACS 投稿稿件）
_BIB_HANG_PT = 21.25
# 找文档里已有的小节标题时，从末尾往前最多看这么多段（Acknowledgments 之类都在文末附近）
_HEADING_SCAN = 300
_WD_FIND_STOP = 0
_MIXED = 9999999  # Font.* 在范围内格式不一致时的返回值
_FIND_MAX = 200  # Find 查找串上限（规格：不超过 200 字符，旧系统 255 字符的坑）
_PUNCT = "。.，,；;！!？?：:"

# 可注入，供测试不真的睡眠
_clock: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep


# ---- 纯函数：文字规范化、UTF-16 长度 ----


def normalize_text(raw: str) -> str:
    """段落/控件文字规范化：去末尾 \\r；\\x07（单元格结束符）、\\x0b（手动换行）→ 空格。"""
    if raw.endswith("\r"):
        raw = raw[:-1]
    return raw.replace("\x07", " ").replace("\x0b", " ")


def u16len(s: str) -> int:
    """Word 的位置以 UTF-16 单位计；Python 的 len 按码点，二者在增补平面字符上不同。"""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _clean_entry(s: str) -> str:
    return s.replace("\r", " ").replace("\n", " ")


def _fmt(r: Run) -> tuple[bool, bool, bool, bool, bool]:
    return (r.italic, r.bold, r.superscript, r.subscript, r.small_caps)


def _clean_runs(runs: Runs) -> Runs:
    return [Run(_clean_entry(r.text), *_fmt(r)) for r in runs]


# ---- 错误与重试 ----


def _hresult(e: BaseException) -> int | None:
    h = getattr(e, "hresult", None)
    if h is None and e.args and isinstance(e.args[0], int):
        h = e.args[0]
    if not isinstance(h, int):
        return None
    return h - (1 << 32) if h >= (1 << 31) else h


_T = TypeVar("_T")


def _guard(fn: Callable[[], _T]) -> _T:
    """执行一次 COM 操作：忙碌则退避重试，超时报 busy；其余 com_error 转 PaperNestError。"""
    deadline = _clock() + MAX_BUSY_WAIT
    delay = 0.1
    while True:
        try:
            return fn()
        except _COM_ERROR as e:
            h = _hresult(e)
            if h in _BUSY:
                if _clock() >= deadline:
                    raise word_unavailable("busy") from e
                _sleep(delay)
                delay = min(delay * 2, 1.0)
                continue
            if h in _GONE:
                raise word_unavailable("not_running") from e
            raise PaperNestError(
                ErrorCode.EXTERNAL_SERVICE,
                "Word 返回了错误，操作没有完成",
                {"adapter": "Word", "hresult": h, "error": str(e)[:300]},
            ) from e


def _resolve(o: Any, name: str) -> None:
    """pywin32 动态绑定按名字查 DISPID 失败时一律抛不带原因的 AttributeError（原 com_error 被吞），
    Word 拒绝调用（用户正在编辑、忙）时也是如此（第 5 段自验发现）。直接再查一次 DISPID
    拿到真正的 com_error，交给 `_guard` 按忙碌/断开处理；查得到就说明是瞬时问题。"""
    ole = getattr(o, "_oleobj_", None)
    if ole is None:
        raise AttributeError(name)
    ole.GetIDsOfNames(name)


def _get(o: Any, name: str) -> Any:
    try:
        return getattr(o, name)
    except AttributeError:
        _resolve(o, name)
        return getattr(o, name)


def _set(o: Any, name: str, v: Any) -> None:
    try:
        setattr(o, name, v)
    except AttributeError:
        _resolve(o, name)
        setattr(o, name, v)


def _unwrap(v: Any) -> Any:
    return v._o if isinstance(v, _Proxy) else v


class _Proxy:
    """COM 对象的薄包装：读写属性、调用方法、迭代都带重试；返回的 COM 对象继续被包装。"""

    __slots__ = ("_o",)

    def __init__(self, obj: Any) -> None:
        object.__setattr__(self, "_o", obj)

    def __getattr__(self, name: str) -> Any:
        o = object.__getattribute__(self, "_o")
        return _wrap(_guard(lambda: _get(o, name)))

    def __setattr__(self, name: str, value: Any) -> None:
        o = object.__getattribute__(self, "_o")
        v = _unwrap(value)
        _guard(lambda: _set(o, name, v))

    def __call__(self, *args: Any) -> Any:
        o = object.__getattribute__(self, "_o")
        a = tuple(_unwrap(x) for x in args)
        return _wrap(_guard(lambda: o(*a)))

    def __iter__(self) -> Iterator[Any]:
        o = object.__getattribute__(self, "_o")
        it = _guard(lambda: iter(o))
        end = object()
        while True:
            v = _guard(lambda: next(it, end))
            if v is end:
                return
            yield _wrap(v)

    def __bool__(self) -> bool:
        return True


def _wrap(v: Any) -> Any:
    if isinstance(v, _Proxy):
        return v
    if hasattr(v, "_oleobj_"):  # win32com 动态对象
        return _Proxy(v)
    if callable(v) and not isinstance(v, type):  # 动态对象上的绑定方法
        return lambda *a: _wrap(_guard(lambda: v(*(_unwrap(x) for x in a))))
    return v


def _items(coll: Any) -> list[Any]:
    """按 1..Count 取集合元素（不依赖枚举器，文档变动时枚举器不稳）。"""
    return [coll.Item(i) for i in range(1, int(coll.Count) + 1)]


def _paras(coll: Any) -> Iterator[Any]:
    """整篇文档逐段走 First/Next（只用于 Document.Paragraphs：Range 上 Next 会走出范围）。
    Paragraphs.Item(i) 在 Word 里每次从头数，长文档上是平方级
    （10c 第 7 段验收时在一篇长论文上卡了几分钟），所以段落集合不用 _items。"""
    p = coll.First
    while p is not None:
        yield p
        p = p.Next()


# ---- 线程 ----


@contextmanager
def com_session() -> Iterator[None]:
    """在当前线程初始化 COM；服务层每次取端口都包一层（FastAPI 同步端点在线程池里跑）。"""
    if not _HAVE_PYWIN32 or _pythoncom is None:
        yield
        return
    _pythoncom.CoInitialize()
    try:
        yield
    finally:
        gc.collect()  # 先释放本线程里的 COM 引用再反初始化
        _pythoncom.CoUninitialize()


# ---- 入口 ----


def _connect() -> Any:
    assert _pythoncom is not None and _dynamic is not None
    try:
        unk = _pythoncom.GetActiveObject("Word.Application")
        disp = unk.QueryInterface(_pythoncom.IID_IDispatch)
    except _COM_ERROR as e:
        raise word_unavailable("not_running") from e
    return _Proxy(_dynamic.Dispatch(disp))


def get_word_port() -> WordPort:
    if not _HAVE_PYWIN32:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED,
            "Word 集成只支持 Windows，且需要安装 pywin32（uv sync --extra word）",
            {"adapter": "Word"},
        )
    return ComWord(_connect())


def _info(doc: Any, app: Any) -> DocInfo:
    path = str(doc.Path or "")
    full = str(doc.FullName)
    name = str(doc.Name)
    try:
        active = str(app.ActiveDocument.FullName) == full
    except PaperNestError:
        active = False
    return DocInfo(
        key=full if path else name,
        name=name,
        path=full if path else None,
        saved=bool(doc.Saved),
        active=active,
        read_only=bool(doc.ReadOnly),
        protected=int(doc.ProtectionType) != _WD_NO_PROTECTION,
    )


class ComWord:
    def __init__(self, app: Any) -> None:
        self._app = app

    def documents(self) -> list[DocInfo]:
        return [_info(d, self._app) for d in _items(self._app.Documents)]

    def open_document(self, key: str) -> DocPort:
        for d in _items(self._app.Documents):
            info = _info(d, self._app)
            if info.key == key:
                return ComDoc(self._app, d, info)
        raise PaperNestError(ErrorCode.NOT_FOUND, f"文档未打开：{key}", {"doc": key})

    def open_file(self, path: str) -> DocPort:
        # 位置参数依次为 FileName、ConfirmConversions、ReadOnly、AddToRecentFiles；
        # 窗口默认可见，不加入"最近文档"
        d = self._app.Documents.Open(path, False, False, False)
        return ComDoc(self._app, d, _info(d, self._app))


# ---- 文档 ----


class ComDoc:
    def __init__(self, app: Any, doc: Any, info: DocInfo) -> None:
        self._app = app
        self._doc = doc
        self.info = info
        self.track_revisions: bool = bool(doc.TrackRevisions)

    # -- 内部：遍历与查找 --

    def _story_ranges(self) -> Iterator[tuple[Any, bool]]:
        """各文字流的 Range（含 NextStoryRange 链），第二项为是否主文。"""
        for sr in self._doc.StoryRanges:
            main = int(sr.StoryType) == _WD_MAIN_STORY
            r: Any = sr
            while r is not None:
                yield r, main
                r = r.NextStoryRange

    def _all_controls(self) -> Iterator[tuple[Any, bool]]:
        for r, main in self._story_ranges():
            for cc in _items(r.ContentControls):
                yield cc, main

    def _find_control(self, handle: str) -> Any:
        for cc, _ in self._all_controls():
            if str(cc.ID) == handle:
                return cc
        raise PaperNestError(ErrorCode.NOT_FOUND, f"没有控件 {handle}", {"handle": handle})

    def _index_of(self, pos: int) -> int:
        """主文位置所在段落的序号（与 paragraphs() 的枚举一致）。

        取 [0, pos+1) 这段范围里的段落数：一次 COM 调用，Word 内部数得很快。逐段取起点
        要每段三次往返，四千段的论文要十几秒（10c 第 7 段验收实测）。"""
        end = int(self._doc.Content.End)
        rng = self._doc.Range(0, max(1, min(pos + 1, end)))
        return max(0, int(rng.Paragraphs.Count) - 1)

    def _paragraph(self, index: int) -> Any:
        if not 0 <= index < int(self._doc.Paragraphs.Count):
            raise PaperNestError(ErrorCode.NOT_FOUND, f"没有第 {index} 段")
        return self._doc.Paragraphs.Item(index + 1)

    @contextmanager
    def _unlocked(self, cc: Any) -> Iterator[None]:
        cc.LockContents = False
        try:
            yield
        finally:
            cc.LockContents = True

    @staticmethod
    def _title_for(tag: str) -> str:
        return BIB_TITLE if tag == BIB_TAG else CITE_TITLE

    @contextmanager
    def _unlock_active_selection(self) -> Iterator[None]:
        """Word 的怪癖（第 5 段自验发现）：活动窗口光标落在锁定内容的控件里时，
        `ContentControls.Add` 在任何文档、任何位置都报"选定内容已被锁定"。
        临时解开光标所在控件链的 LockContents，加完恢复；不移动用户的光标。"""
        unlocked: list[Any] = []
        try:
            cc = self._app.Selection.Range.ParentContentControl
        except PaperNestError:
            cc = None  # 光标在取不到 Range 的地方（如对话框焦点）：按原样尝试
        try:
            while cc is not None:
                if bool(cc.LockContents):
                    cc.LockContents = False
                    unlocked.append(cc)
                cc = cc.ParentContentControl
            yield
        finally:
            for c in unlocked:
                c.LockContents = True

    def _add_control(self, rng: Any, tag: str) -> Any:
        with self._unlock_active_selection():
            cc = rng.ContentControls.Add(_WD_RICH_TEXT, rng)
        cc.Tag = tag
        cc.Title = self._title_for(tag)
        cc.LockContentControl = False
        cc.LockContents = True
        return cc

    @staticmethod
    def _format(rng: Any, start: int, runs: Runs) -> None:
        """从 start 起按 run 长度逐段设字符格式。局部换算，仅限同一控件（或同一段）内部。"""
        pos = start
        for run in runs:
            n = u16len(run.text)
            if n == 0:
                continue
            sub = rng.Duplicate
            sub.SetRange(pos, pos + n)
            f = sub.Font
            f.Italic = -1 if run.italic else 0
            f.Bold = -1 if run.bold else 0
            f.Superscript = -1 if run.superscript else 0
            f.Subscript = -1 if run.subscript else 0
            f.SmallCaps = -1 if run.small_caps else 0
            pos += n

    def _write_runs(self, cc: Any, runs: Runs) -> None:
        # 不设 Font.Name / Size：字体字号跟随所在段落
        clean = _clean_runs(runs)
        with self._unlocked(cc):
            cc.Range.Text = "".join(r.text for r in clean)
            rng = cc.Range
            self._format(rng, int(rng.Start), clean)

    def _control_runs(self, cc: Any) -> Runs:
        """读引用控件当前逐 run 格式，供刷新判断"是否真的变了"。"""
        if bool(cc.ShowingPlaceholderText):
            return []
        rng = cc.Range
        f = rng.Font
        vals = [int(v) for v in (f.Italic, f.Bold, f.Superscript, f.Subscript, f.SmallCaps)]
        if _MIXED not in vals:
            text = normalize_text(str(rng.Text))
            return [Run(text, *(bool(v) for v in vals))] if text else []
        out: Runs = []
        for ch in _items(rng.Characters):
            cf = ch.Font
            raw = (cf.Italic, cf.Bold, cf.Superscript, cf.Subscript, cf.SmallCaps)
            fl = [bool(int(v)) and int(v) != _MIXED for v in raw]
            t = str(ch.Text)
            if out and _fmt(out[-1]) == tuple(fl):
                out[-1] = Run(out[-1].text + t, *fl)
            else:
                out.append(Run(t, *fl))
        return out

    def _control_text(self, cc: Any, tag: str) -> str:
        if bool(cc.ShowingPlaceholderText):
            return ""
        rng = cc.Range
        if tag == BIB_TAG:
            return "\n".join(normalize_text(str(p.Range.Text)) for p in _items(rng.Paragraphs))
        return normalize_text(str(rng.Text))

    # -- DocPort：读 --

    def controls(self) -> list[ControlRef]:
        # 只列 Tag 以 papernest: 开头的控件（用户自己的控件与本软件无关）
        main: list[tuple[int, ControlRef]] = []
        other: list[ControlRef] = []
        for cc, is_main in self._all_controls():
            tag = str(cc.Tag or "")
            if not tag.startswith("papernest:"):
                continue
            text = self._control_text(cc, tag)
            runs = [] if tag == BIB_TAG else self._control_runs(cc)
            handle = str(cc.ID)
            if is_main:
                start = int(cc.Range.Start)
                ref = ControlRef(
                    handle=handle,
                    tag=tag,
                    text=text,
                    para_index=self._index_of(start),
                    runs=runs,
                )
                main.append((start, ref))
            else:
                other.append(
                    ControlRef(
                        handle=handle, tag=tag, text=text, story="other", para_index=-1, runs=runs
                    )
                )
        main.sort(key=lambda t: t[0])
        return [c for _, c in main] + other

    def paragraphs(self) -> list[ParagraphText]:
        return [self._para_text(i, p) for i, p in enumerate(_paras(self._doc.Paragraphs))]

    def paragraph_count(self) -> int:
        return int(self._doc.Paragraphs.Count)

    def paragraphs_at(self, indices: Iterable[int]) -> dict[int, ParagraphText]:
        # 只取有引用的那几段（刷新、状态用）；长文档逐段全读太慢
        return {i: self._para_text(i, self._paragraph(i)) for i in sorted(set(indices))}

    def _marked_text(self, rng: Any) -> tuple[str, list[str]]:
        """范围内的文字（控件内文字以 OBJECT_MARK 占位）与段内控件 handle（按出现顺序）。"""
        p_start, p_end = int(rng.Start), int(rng.End)
        ccs: list[tuple[int, int, Any]] = []
        if int(rng.ContentControls.Count) > 0:
            for cc in _items(rng.ContentControls):
                tag = str(cc.Tag or "")
                cs, ce = int(cc.Range.Start), int(cc.Range.End)
                # 控件起止标记各占一个位置；跨段落的控件（参考文献表）不算段内控件
                if (
                    tag.startswith("papernest:")
                    and tag != BIB_TAG
                    and cs - 1 >= p_start
                    and ce < p_end
                ):
                    ccs.append((cs, ce, cc))
        ccs.sort(key=lambda t: t[0])
        handles: list[str] = []
        if not ccs:
            text = normalize_text(str(rng.Text))
        else:
            # 用 Range 把段落切成「控件外文字」与「控件」交替的片段，不做字符串偏移换算
            parts: list[str] = []
            pos = p_start
            for cs, ce, cc in ccs:
                seg = rng.Duplicate
                seg.SetRange(pos, max(pos, cs - 1))
                parts.append(str(seg.Text))
                parts.append(OBJECT_MARK)
                handles.append(str(cc.ID))
                pos = ce + 1
            seg = rng.Duplicate
            seg.SetRange(min(pos, p_end), p_end)
            parts.append(str(seg.Text))
            text = normalize_text("".join(parts))
        return text, handles

    def _para_text(self, i: int, p: Any) -> ParagraphText:
        rng = p.Range
        text, handles = self._marked_text(rng)
        try:
            style = str(p.Style.NameLocal)
        except PaperNestError:
            style = ""
        return ParagraphText(
            index=i,
            text=text,
            controls=handles,
            style_name=style,
            in_table=bool(rng.Information(_WD_WITHIN_TABLE)),
        )

    def _selection(self) -> Any:
        # 必须取本文档窗口的 Selection：Application.Selection 是当前活动窗口的光标，
        # 指定的文档不是活动文档时会读错位置、甚至把引用插进另一份文档（第 5 段自验发现）。
        return self._doc.ActiveWindow.Selection

    def selection(self) -> SelectionInfo:
        sel = self._selection()
        has_selection = int(sel.Type) != _WD_SELECTION_IP
        caret = sel.Range
        caret.Collapse(_WD_COLLAPSE_END)  # 有选区时以选区末尾为准
        pos = int(caret.Start)
        para_index = -1  # 光标在页眉、脚注等非主文流里时为 -1
        if int(caret.StoryType) == _WD_MAIN_STORY:
            if has_selection:
                # 三击选整段时选区含段落标记，末端已落到下一段开头：按最后一个实际字符算段
                full_rng = sel.Range
                para_index = self._index_of(max(int(full_rng.Start), int(full_rng.End) - 1))
            else:
                para_index = self._index_of(pos)
        in_control: str | None = None
        parent = caret.ParentContentControl
        if parent is not None and str(parent.Tag or "").startswith("papernest:"):
            in_control = str(parent.ID)
        after: str | None = None
        if in_control is None:
            # 控件的内容 Range 不含起止标记：内容为 [Start, End)，结束标记占位置 End。
            # 光标在控件内部末尾时位置等于 End（上面已判为 in_control）；
            # 光标紧挨在结束标记之后（标记外）时位置等于 End + 1，才算"紧邻其后"。
            para_rng = caret.Paragraphs.Item(1).Range
            if int(para_rng.ContentControls.Count) > 0:
                for cc in _items(para_rng.ContentControls):
                    tag = str(cc.Tag or "")
                    if tag.startswith("papernest:") and int(cc.Range.End) + 1 == pos:
                        after = str(cc.ID)
                        break
        text = ""
        single = True
        if has_selection and para_index >= 0:
            full = sel.Range
            text, _ = self._marked_text(full)
            first, last = int(full.Start), int(full.End)
            # 选区末端是排他的：末字符是段落标记时 End 已落到下一段，要退一格再判断
            single = self._index_of(first) == self._index_of(max(first, last - 1))
        return SelectionInfo(
            para_index=para_index,
            in_control=in_control,
            after_control=after,
            has_selection=has_selection,
            text=text,
            single_paragraph=single,
        )

    def sentence_at_caret(self) -> str:
        sel = self._selection()
        caret = sel.Range
        caret.Collapse(_WD_COLLAPSE_END)
        if int(caret.StoryType) != _WD_MAIN_STORY:
            return ""
        sent = caret.Sentences.Item(1)
        text, _ = self._marked_text(sent)
        return text

    def activate(self) -> None:
        # 只提前台：不选中任何东西，不改光标
        self._doc.Activate()
        self._app.Activate()

    # -- DocPort：写控件 --

    def insert_control_at_selection(self, tag: str, runs: Runs) -> str:
        rng = self._selection().Range
        rng.Collapse(_WD_COLLAPSE_END)
        cc = self._add_control(rng, tag)
        self._write_runs(cc, runs)
        self._cursor_after(cc)
        return str(cc.ID)

    def _cursor_after(self, cc: Any) -> None:
        end = int(cc.Range.End) + 1  # 越过结束标记
        self._selection().SetRange(end, end)

    def replace_control(self, handle: str, tag: str, runs: Runs) -> str:
        # 保守：原控件原位改 Tag 与内容，句柄不变（不删建），位置与锁设置都不动
        cc = self._find_control(handle)
        cc.Tag = tag
        self._write_runs(cc, runs)
        self._cursor_after(cc)
        return str(cc.ID)

    def set_control_runs(self, handle: str, runs: Runs) -> None:
        self._write_runs(self._find_control(handle), runs)

    def set_control_tag(self, handle: str, tag: str) -> None:
        self._find_control(handle).Tag = tag

    def delete_control(self, handle: str, keep_text: bool) -> None:
        cc = self._find_control(handle)
        cc.LockContents = False
        cc.LockContentControl = False
        cc.Delete(not keep_text)

    # -- DocPort：参考文献表 --

    def bibliography(self) -> list[str]:
        return [str(cc.ID) for cc, main in self._all_controls() if main and str(cc.Tag) == BIB_TAG]

    def create_bibliography_at_end(self, heading: str) -> str:
        doc = self._doc

        def last_range() -> Any:
            return doc.Paragraphs.Last.Range

        if len(str(last_range().Text)) > 1:  # 最后一段非空：另起一段
            doc.Content.InsertParagraphAfter()
        if heading:
            model = self._section_heading()  # 先找，免得找到刚插进去的这一段
            last_range().InsertBefore(heading)
            # 标题照抄文档里已有的小节标题（如加粗 14 磅的 "Acknowledgments"），没有才用标题 1
            # （10e 验收：用户稿件的小节标题是普通段落加粗，套标题 1 会格格不入）
            if model is None or not self._copy_format(last_range(), model):
                last_range().Style = doc.Styles.Item(
                    _WD_STYLE_HEADING1
                )  # 内置样式常量，不依赖界面语言
            doc.Content.InsertParagraphAfter()
            last_range().Style = doc.Styles.Item(_WD_STYLE_NORMAL)
        # 控件占一整段（块级），其后再留一个空段（Word 要求块级控件之后还有段落）
        doc.Content.InsertParagraphAfter()
        target = doc.Paragraphs.Item(int(doc.Paragraphs.Count) - 1).Range
        cc = self._add_control(target, BIB_TAG)
        return str(cc.ID)

    def move_bibliography_to_selection(self, handle: str) -> None:
        # 不用 FormattedText 复制块级控件（第 5 段自验发现：插入点在下一段开头时，表的最后一条
        # 没有自己的段落标记，会和下一段粘成一段；旧位置还剩一个"书目"空段）。
        # 改为：光标段之后新起一个空段，在其中新建表控件（块级，同 create_bibliography_at_end），
        # 再删旧控件与它留下的空段；内容由随后的刷新重写。句柄会变，调用方随后重新取控件。
        cc = self._find_control(handle)
        caret = self._selection().Range
        caret.Collapse(_WD_COLLAPSE_END)
        para = caret.Paragraphs.Item(1).Range
        if int(cc.Range.Start) - 1 <= int(para.Start) and int(para.End) <= int(cc.Range.End) + 1:
            return  # 光标已在表里
        start = int(cc.Range.Start)
        anchor = self._doc.Range(start, start)  # 折叠的 Range 随文档改动自动平移
        para.InsertParagraphAfter()  # Range 随之扩到新段
        target = para.Paragraphs.Last.Range
        self._add_control(target, BIB_TAG)
        cc.LockContents = False
        cc.LockContentControl = False
        cc.Delete(True)
        old_par = anchor.Paragraphs.Item(1).Range  # 旧控件占的那段，删控件后只剩段落标记
        if str(old_par.Text) == "\r" and int(old_par.End) < int(self._doc.Content.End):
            old_par.Delete()

    def set_bibliography(self, handle: str, entries: list[Runs]) -> None:
        cc = self._find_control(handle)
        clean = [_clean_runs(e) for e in entries]
        text = "\r".join("".join(r.text for r in e) for e in clean)
        with self._unlocked(cc):
            cc.Range.Text = text
            cc.Range.Style = self._doc.Styles.Item(
                _WD_STYLE_BIBLIOGRAPHY
            )  # 先段落样式，再逐段字符格式
            self._match_body(cc.Range)
            # 第一段的段首是控件的起始标记，正文从 cc.Range.Start 开始；按段首算会整条左移一位
            # （10c 第 7 段验收：第一条的斜体、粗体各少一个字）
            body = int(cc.Range.Start)
            for entry, p in zip(clean, _items(cc.Range.Paragraphs), strict=False):
                pr = p.Range
                self._format(pr, max(int(pr.Start), body), entry)

    # -- 参考文献表跟随正文格式（10e 验收：照用户稿件） --

    def _body_paragraph(self) -> Any | None:
        """第一处引用所在的正文段；参考文献表照它的段落格式与字体排。没有引用时返回 None。"""
        for cc, main in self._all_controls():
            if main and str(cc.Tag or "").startswith(CITE_PREFIX):
                return cc.Range.Paragraphs.Item(1)
        return None

    def _match_body(self, rng: Any) -> None:
        """表的行距、对齐、段前段后、字体字号与正文一致，另加悬挂缩进。

        内置"书目"样式只继承"正文"样式，而稿件的 2 倍行距、两端对齐常是直接格式，
        不跟过来就会单倍行距、左对齐。失败（Word 拒绝某项设置）不影响刷新。"""
        body = self._body_paragraph()
        if body is None:
            return
        try:
            src = body.Format
            left = float(src.LeftIndent)
            rng.ParagraphFormat = src.Duplicate
            pf = rng.ParagraphFormat
            # 正文按字符单位缩进（中文首行缩进 2 字）时，字符单位优先于磅值，要先清掉
            pf.CharacterUnitFirstLineIndent = 0
            pf.CharacterUnitLeftIndent = 0
            pf.LeftIndent = left + _BIB_HANG_PT
            pf.FirstLineIndent = -_BIB_HANG_PT
            ch = body.Range.Characters.Item(1).Font
            f = rng.Font
            f.Name = str(ch.Name)
            f.NameFarEast = str(ch.NameFarEast)
            size = float(ch.Size)
            if 0 < size < _MIXED:
                f.Size = size
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise

    def _section_heading(self) -> Any | None:
        """文末往前找一个已有的小节标题：短（2–40 字）、整段加粗、不以句号结尾、不在表格里。"""
        p = self._doc.Paragraphs.Last
        for _ in range(_HEADING_SCAN):
            if p is None:
                return None
            rng = p.Range
            text = str(rng.Text).strip()
            if (
                2 <= len(text) <= 40
                and not text.endswith((".", "。", ":", "："))
                and int(rng.Font.Bold) == -1
                and not bool(rng.Information(_WD_WITHIN_TABLE))
                and int(rng.ContentControls.Count) == 0
            ):
                return p
            p = p.Previous()
        return None

    def _copy_format(self, rng: Any, model: Any) -> bool:
        try:
            rng.Style = model.Style
            rng.ParagraphFormat = model.Format.Duplicate
            rng.Font = model.Range.Font.Duplicate
            return True
        except PaperNestError as e:
            if e.code != ErrorCode.EXTERNAL_SERVICE:
                raise
            return False

    # -- DocPort：数据部件 --

    def read_store(self) -> list[str]:
        return [str(p.XML) for p in _items(self._doc.CustomXMLParts.SelectByNamespace(STORE_NS))]

    def write_store(self, xml: str) -> None:
        for p in _items(self._doc.CustomXMLParts.SelectByNamespace(STORE_NS)):
            p.Delete()
        self._doc.CustomXMLParts.Add(xml)

    # -- 以下第 3 段使用，手工验收覆盖 --

    def fields(self) -> list[FieldRef]:
        # 只含主文流的域；handle 是 Fields 集合里的 0 起序号，解除域后序号会变（见 unlink_fields）
        return [
            FieldRef(handle=str(i), code=str(f.Code.Text)[:120])
            for i, f in enumerate(_items(self._doc.Fields))
        ]

    def unlink_fields(self, handles: list[str]) -> int:
        # 从大序号到小序号解除：解除一个域不影响排在它前面的域的序号（嵌套域内层序号更大，先解内层）
        n = 0
        for i in sorted({int(h) for h in handles}, reverse=True):
            f = self._doc.Fields.Item(i + 1)
            f.Locked = False  # 锁定的域不能解除
            f.Unlink()
            n += 1
        return n

    def delete_store(self) -> None:
        for p in _items(self._doc.CustomXMLParts.SelectByNamespace(STORE_NS)):
            p.Delete()

    def save(self) -> None:
        self._doc.Save()

    def stop_tracking_revisions(self) -> None:
        self._doc.TrackRevisions = False
        self.track_revisions = False

    @staticmethod
    def _find_in(rng: Any, text: str) -> bool:
        """在 rng 内查找 text；找到则 rng 收缩为匹配处。^ 是 Find 的转义前缀，需双写。"""
        f = rng.Find
        f.ClearFormatting()
        return bool(
            f.Execute(
                text.replace("^", "^^"),  # FindText
                True,  # MatchCase
                False,  # MatchWholeWord
                False,  # MatchWildcards
                False,  # MatchSoundsLike
                False,  # MatchAllWordForms
                True,  # Forward
                _WD_FIND_STOP,  # Wrap
            )
        )

    def find_text_in_paragraph(self, para_index: int, text: str) -> list[int]:
        if not text or u16len(text) > _FIND_MAX:
            return []
        para = self._paragraph(para_index).Range
        end = int(para.End)
        hits: list[int] = []
        rng = para.Duplicate
        while self._find_in(rng, text):
            hits.append(len(hits))
            nxt = int(rng.End)
            if nxt >= end:
                break
            rng.SetRange(nxt, end)
        return hits

    def _locate_nth(self, para_index: int, marker: str, occurrence: int) -> Any | None:
        if not marker or u16len(marker) > _FIND_MAX:
            return None
        para = self._paragraph(para_index).Range
        end = int(para.End)
        rng = para.Duplicate
        for k in range(occurrence + 1):
            if not self._find_in(rng, marker):
                return None
            if k == occurrence:
                return rng
            nxt = int(rng.End)
            if nxt >= end:
                return None
            rng.SetRange(nxt, end)
        return None

    def replace_marker_with_control(
        self, para_index: int, occurrence: int, marker: str, tag: str, runs: Runs
    ) -> bool:
        hit = self._locate_nth(para_index, marker, occurrence)
        if hit is None:
            return False
        cc = self._add_control(hit, tag)  # 控件先包住标记文字，再整体换成 runs
        self._write_runs(cc, runs)
        return True

    def insert_control_after_anchor(
        self, para_index: int, anchor: str, before_punct: bool, tag: str, runs: Runs
    ) -> str | None:
        # 控件占位符 U+FFFC 在文档里不是普通字符，Find 找不到：只取最后一个占位符之后的部分
        text = anchor.rsplit(OBJECT_MARK, 1)[-1]
        if not text:
            return None
        para = self._paragraph(para_index).Range
        rng = para.Duplicate
        if u16len(text) <= _FIND_MAX:
            if not self._find_in(rng, text):
                return None
        else:
            # 超长锚点：先找开头 100 字符，再从其起点往后找结尾 100 字符，插入点取结尾处
            if not self._find_in(rng, text[:100]):
                return None
            rest = para.Duplicate
            rest.SetRange(int(rng.Start), int(para.End))
            if not self._find_in(rest, text[-100:]):
                return None
            rng = rest
        end = int(rng.End)
        if before_punct:
            # 匹配到的就是 text，尾部标点个数已知（标点都在 BMP，每个 1 个 UTF-16 单位）
            end -= u16len(text) - u16len(text.rstrip(_PUNCT))
        ins = rng.Duplicate
        ins.SetRange(end, end)
        cc = self._add_control(ins, tag)
        self._write_runs(cc, runs)
        return str(cc.ID)

    def replace_paragraphs_with_bibliography(self, first: int, last: int) -> str:
        a = self._paragraph(first).Range
        b = self._paragraph(last).Range
        rng = a.Duplicate
        rng.SetRange(int(a.Start), int(b.End))
        cc = self._add_control(rng, BIB_TAG)  # 整段包进块级控件，随后由 set_bibliography 重写
        with self._unlocked(cc):
            cc.Range.Text = ""
        return str(cc.ID)

    # -- 光标与撤销 --

    def select_control(self, handle: str) -> None:
        # 只移动光标：选中控件内容并把文档窗口提到前面（写作页"定位到引用"）；不写文档
        cc = self._find_control(handle)
        self._doc.Activate()
        win = self._doc.ActiveWindow
        cc.Range.Select()
        win.ScrollIntoView(cc.Range, True)
        self._app.Activate()

    @contextmanager
    def undo_record(self, name: str) -> Iterator[None]:
        ur = self._app.UndoRecord
        if bool(ur.IsRecordingCustomRecord):  # 已在记录：并入外层，用户一次 Ctrl+Z 撤掉整次操作
            yield
            return
        ur.StartCustomRecord(name)
        screen = bool(self._app.ScreenUpdating)
        self._app.ScreenUpdating = False
        # 本软件的写入一律不记修订（第 5 段自验发现）：锁定内容的控件里的修订记号，
        # "接受"会静默无效，删掉的旧编号永远留在控件文字里；编号与表是生成物，不是作者的修改。
        track = bool(self._doc.TrackRevisions)
        if track:
            self._doc.TrackRevisions = False
        try:
            yield
        finally:
            try:
                if track:
                    self._doc.TrackRevisions = True
                self._app.ScreenUpdating = screen
            finally:
                ur.EndCustomRecord()
