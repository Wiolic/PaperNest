"""WordPort 的内存替身（规格 10 第 4.2 节）：文档是一串块，块是段落或参考文献表。

段落由"槽位"构成：每个槽位是一个字符或一个控件；控件在段落可见文字里占一个 U+FFFC。
光标是（段落，槽位偏移，选区长度），另可标记"在某控件内"。控件锁内容的语义不模拟。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.word.locate import sentence_at
from papernest.services.word.port import (
    BIB_TAG,
    CITE_PREFIX,
    OBJECT_MARK,
    ControlRef,
    DocInfo,
    FieldRef,
    ParagraphText,
    SelectionInfo,
)
from papernest.services.word.render import Run, Runs, runs_text

_PUNCT = "。.，,；;！!？?：:"


# ---- 构造描述 ----


@dataclass
class Ctl:
    """构造文档用：一个控件。handle 不给则自动分配。"""

    tag: str
    text: str = ""
    handle: str | None = None
    runs: Runs | None = None


def cite(cite_id: str, text: str = "[?]") -> Ctl:
    return Ctl(CITE_PREFIX + cite_id, text)


@dataclass
class Para:
    items: list[str | Ctl]
    style_name: str = "正文"
    in_table: bool = False


@dataclass
class Bib:
    entries: list[str] = field(default_factory=list)
    handle: str | None = None


# ---- 内部结构 ----


@dataclass
class FakeControl:
    handle: str
    tag: str
    runs: Runs

    @property
    def text(self) -> str:
        return runs_text(self.runs)


@dataclass
class _Para:
    items: list[str | FakeControl]
    style_name: str = "正文"
    in_table: bool = False

    def text(self) -> str:
        return "".join(OBJECT_MARK if isinstance(i, FakeControl) else i for i in self.items)

    def visible_text(self) -> str:
        return "".join(i.text if isinstance(i, FakeControl) else i for i in self.items)


@dataclass
class _Bib:
    handle: str
    entries: list[Runs]


_Block = _Para | _Bib


class FakeDoc:
    def __init__(
        self,
        name: str = "文档1",
        paragraphs: Sequence[Para | Bib | Sequence[str | Ctl] | str] = (),
        *,
        path: str | None = None,
        footnotes: Sequence[Ctl] = (),
        store_parts: Sequence[str] = (),
    ) -> None:
        self.info = DocInfo(key=path or name, name=name, path=path, saved=True)
        self.track_revisions = False
        self.parts: list[str] = list(store_parts)
        self.field_list: list[FieldRef] = []
        self.undo_records: list[str] = []
        self.calls: list[str] = []  # 每次改文档的端口调用名，按顺序
        self.writes_outside_undo: list[str] = []
        self.saves = 0
        self.selected: list[str] = []  # select_control 选中过的控件 handle
        self.activations = 0  # activate() 被调用的次数
        self.multi_paragraph_selection = False  # 测试用：让选区报告为跨段
        self.caret_sentence_override: str | None = None  # 测试用：Word 自己划的"光标所在句"
        self._depth = 0
        self._next = 0
        self._blocks: list[_Block] = []
        for p in paragraphs:
            self._blocks.append(self._block_from(p))
        if not self._blocks:
            self._blocks.append(_Para([]))
        self.other_controls: list[FakeControl] = [self._control(c) for c in footnotes]
        self._cur: _Para | None = None
        self._off = 0
        self._sel = 0
        self._in_ctl: str | None = None
        first = next((b for b in self._blocks if isinstance(b, _Para)), None)
        if first is not None:
            self._cur = first

    # ---- 构造 ----

    def _new_handle(self) -> str:
        self._next += 1
        return f"fc{self._next}"

    def _control(self, c: Ctl) -> FakeControl:
        runs = c.runs if c.runs is not None else ([Run(c.text)] if c.text else [])
        return FakeControl(c.handle or self._new_handle(), c.tag, list(runs))

    def _block_from(self, p: Para | Bib | Sequence[str | Ctl] | str) -> _Block:
        if isinstance(p, Bib):
            return _Bib(p.handle or self._new_handle(), [[Run(e)] for e in p.entries])
        if isinstance(p, str):
            return _Para(list(p))
        spec = p if isinstance(p, Para) else Para(list(p))
        items: list[str | FakeControl] = []
        for it in spec.items:
            if isinstance(it, Ctl):
                items.append(self._control(it))
            else:
                items.extend(it)
        return _Para(items, spec.style_name, spec.in_table)

    # ---- 内部查找 ----

    def _flat(self) -> list[tuple[_Block, int]]:
        out: list[tuple[_Block, int]] = []
        for b in self._blocks:
            if isinstance(b, _Bib):
                out.extend((b, i) for i in range(max(1, len(b.entries))))
            else:
                out.append((b, 0))
        return out

    def _para_index(self, para: _Para) -> int:
        for i, (b, _) in enumerate(self._flat()):
            if b is para:
                return i
        raise AssertionError("光标段落已不在文档里")

    def _para_at(self, index: int) -> _Para:
        flat = self._flat()
        if not 0 <= index < len(flat) or not isinstance(flat[index][0], _Para):
            raise PaperNestError(ErrorCode.NOT_FOUND, f"没有第 {index} 段（或它不是普通段落）")
        return flat[index][0]

    def _locate(self, handle: str) -> tuple[list[str | FakeControl], int, _Para | None]:
        for b in self._blocks:
            if isinstance(b, _Para):
                for i, it in enumerate(b.items):
                    if isinstance(it, FakeControl) and it.handle == handle:
                        return b.items, i, b
        raise PaperNestError(ErrorCode.NOT_FOUND, f"没有控件 {handle}")

    def _get(self, handle: str) -> FakeControl:
        for c in self.other_controls:
            if c.handle == handle:
                return c
        items, i, _ = self._locate(handle)
        c = items[i]
        assert isinstance(c, FakeControl)
        return c

    def _touch(self, call: str) -> None:
        assert not self.info.read_only and not self.info.protected, "只读文档不应被写"
        self.calls.append(call)
        self.info.saved = False
        if self._depth == 0:
            self.writes_outside_undo.append(call)

    # ---- 光标设置（测试用） ----

    def set_cursor(self, para: int, offset: int, select: int = 0) -> None:
        self._cur = self._para_at(para)
        self._off, self._sel, self._in_ctl = offset, select, None

    def put_cursor_in(self, handle: str) -> None:
        items, i, p = self._locate(handle)
        self._cur, self._off, self._sel, self._in_ctl = p, i, 0, handle

    def put_cursor_after(self, handle: str) -> None:
        items, i, p = self._locate(handle)
        self._cur, self._off, self._sel, self._in_ctl = p, i + 1, 0, None

    # ---- 断言辅助 ----

    def visible_text(self) -> str:
        """全部可见文字（控件显示文字内联），段落以 \\n 分隔。"""
        out: list[str] = []
        for b in self._blocks:
            if isinstance(b, _Bib):
                out.extend(runs_text(e) for e in b.entries)
            else:
                out.append(b.visible_text())
        return "\n".join(out)

    def para_text(self, index: int) -> str:
        return self._para_at(index).visible_text()

    def cite_controls(self) -> list[FakeControl]:
        return [
            it
            for b in self._blocks
            if isinstance(b, _Para)
            for it in b.items
            if isinstance(it, FakeControl) and it.tag.startswith(CITE_PREFIX)
        ]

    def control_runs(self, handle: str) -> Runs:
        return list(self._get(handle).runs)

    def control_by_id(self, cite_id: str) -> FakeControl:
        hits = [c for c in self.cite_controls() if c.tag == CITE_PREFIX + cite_id]
        assert len(hits) == 1, f"cite_id {cite_id} 命中 {len(hits)} 个控件"
        return hits[0]

    def bib_entries(self) -> list[Runs]:
        for b in self._blocks:
            if isinstance(b, _Bib):
                return [list(e) for e in b.entries]
        return []

    def block_kinds(self) -> list[str]:
        """块的概览：段落为其样式名，参考文献表为 'BIB'。"""
        return ["BIB" if isinstance(b, _Bib) else b.style_name for b in self._blocks]

    def paragraph_style(self, index: int) -> str:
        flat = self._flat()
        b, i = flat[index]
        return "书目" if isinstance(b, _Bib) else b.style_name

    # ---- DocPort ----

    def controls(self) -> list[ControlRef]:
        out: list[ControlRef] = []
        pos = 0
        for b in self._blocks:
            if isinstance(b, _Bib):
                out.append(
                    ControlRef(
                        handle=b.handle,
                        tag=BIB_TAG,
                        text="\n".join(runs_text(e) for e in b.entries),
                        para_index=pos,
                    )
                )
                pos += max(1, len(b.entries))
            else:
                for it in b.items:
                    if isinstance(it, FakeControl):
                        out.append(
                            ControlRef(
                                handle=it.handle,
                                tag=it.tag,
                                text=it.text,
                                para_index=pos,
                                runs=list(it.runs),
                            )
                        )
                pos += 1
        for c in self.other_controls:
            out.append(
                ControlRef(
                    handle=c.handle, tag=c.tag, text=c.text, story="other", para_index=-1,
                    runs=list(c.runs),
                )
            )  # fmt: skip
        return out

    def paragraphs(self) -> list[ParagraphText]:
        out: list[ParagraphText] = []
        for b, i in self._flat():
            idx = len(out)
            if isinstance(b, _Bib):
                text = runs_text(b.entries[i]) if b.entries else ""
                out.append(ParagraphText(index=idx, text=text, style_name="书目"))
            else:
                out.append(
                    ParagraphText(
                        index=idx,
                        text=b.text(),
                        controls=[it.handle for it in b.items if isinstance(it, FakeControl)],
                        style_name=b.style_name,
                        in_table=b.in_table,
                    )
                )
        return out

    def paragraph_count(self) -> int:
        return len(self.paragraphs())

    def paragraphs_at(self, indices: Iterable[int]) -> dict[int, ParagraphText]:
        paras = self.paragraphs()
        return {i: paras[i] for i in set(indices) if 0 <= i < len(paras)}

    def _cursor_end(self) -> int:
        assert self._cur is not None
        if self._in_ctl is not None:
            items, i, _ = self._locate(self._in_ctl)
            return i + 1
        return min(self._off + self._sel, len(self._cur.items))

    def selection(self) -> SelectionInfo:
        assert self._cur is not None, "文档没有普通段落，无法放光标"
        end = self._cursor_end()
        after = None
        if self._in_ctl is None and end > 0:
            prev = self._cur.items[end - 1]
            if isinstance(prev, FakeControl):
                after = prev.handle
        text = ""
        if self._sel > 0 and self._in_ctl is None:
            sel_items = self._cur.items[self._off : self._off + self._sel]
            text = "".join(OBJECT_MARK if isinstance(i, FakeControl) else i for i in sel_items)
        return SelectionInfo(
            para_index=self._para_index(self._cur),
            in_control=self._in_ctl,
            after_control=after,
            has_selection=self._sel > 0,
            text=text,
            single_paragraph=not self.multi_paragraph_selection,
        )

    def sentence_at_caret(self) -> str:
        if self._cur is None:
            return ""
        if self.caret_sentence_override is not None:
            return self.caret_sentence_override
        text = self._cur.text()
        sent = sentence_at(text, max(0, min(self._cursor_end(), len(text)) - 1))
        return text[sent.start : sent.end] if sent else ""

    def activate(self) -> None:
        self.activations += 1

    def insert_control_at_selection(self, tag: str, runs: Runs) -> str:
        assert self._cur is not None
        self._touch("insert_control_at_selection")
        end = self._cursor_end()
        c = FakeControl(self._new_handle(), tag, list(runs))
        self._cur.items.insert(end, c)
        self._off, self._sel, self._in_ctl = end + 1, 0, None
        return c.handle

    def replace_control(self, handle: str, tag: str, runs: Runs) -> str:
        self._touch("replace_control")
        items, i, p = self._locate(handle)
        c = FakeControl(self._new_handle(), tag, list(runs))
        items[i] = c
        self._cur, self._off, self._sel, self._in_ctl = p, i + 1, 0, None
        return c.handle

    def insert_control_after_anchor(
        self, para_index: int, anchor: str, before_punct: bool, tag: str, runs: Runs
    ) -> str | None:
        para = self._para_at(para_index)
        at = para.text().find(anchor)
        if at < 0 or not anchor:
            return None
        self._touch("insert_control_after_anchor")
        end = at + len(anchor)
        if before_punct:
            while end > at and para.items[end - 1] in _PUNCT:
                end -= 1
        c = FakeControl(self._new_handle(), tag, list(runs))
        para.items.insert(end, c)
        return c.handle

    def set_control_runs(self, handle: str, runs: Runs) -> None:
        self._touch("set_control_runs")
        self._get(handle).runs = list(runs)

    def set_control_tag(self, handle: str, tag: str) -> None:
        self._touch("set_control_tag")
        self._get(handle).tag = tag

    def delete_control(self, handle: str, keep_text: bool) -> None:
        self._touch("delete_control")
        for at, b in enumerate(self._blocks):
            if isinstance(b, _Bib) and b.handle == handle:
                # 参考文献表是块级控件：留文字时各条变成"书目"样式的普通段落
                keep = [_Para(list(runs_text(e)), "书目") for e in b.entries] if keep_text else []
                self._blocks[at : at + 1] = keep
                if not self._blocks:
                    self._blocks.append(_Para([]))
                return
        for k, oc in enumerate(self.other_controls):  # 脚注等：文字流未建模，直接去掉控件
            if oc.handle == handle:
                del self.other_controls[k]
                return
        items, i, p = self._locate(handle)
        c = items[i]
        assert isinstance(c, FakeControl)
        repl: list[str | FakeControl] = list(c.text) if keep_text else []
        items[i : i + 1] = repl
        if p is self._cur and i < self._off:
            self._off += len(repl) - 1
        if self._in_ctl == handle:
            self._in_ctl = None

    def bibliography(self) -> list[str]:
        return [b.handle for b in self._blocks if isinstance(b, _Bib)]

    def create_bibliography_at_end(self, heading: str) -> str:
        self._touch("create_bibliography_at_end")
        if heading:
            self._blocks.append(_Para(list(heading), "标题 1"))
        b = _Bib(self._new_handle(), [])
        self._blocks.append(b)
        return b.handle

    def _bib(self, handle: str) -> _Bib:
        for b in self._blocks:
            if isinstance(b, _Bib) and b.handle == handle:
                return b
        raise PaperNestError(ErrorCode.NOT_FOUND, f"没有参考文献表 {handle}")

    def move_bibliography_to_selection(self, handle: str) -> None:
        self._touch("move_bibliography_to_selection")
        bib = self._bib(handle)
        assert self._cur is not None
        self._blocks.remove(bib)
        at = self._blocks.index(self._cur)
        self._blocks.insert(at + 1, bib)

    def set_bibliography(self, handle: str, entries: list[Runs]) -> None:
        self._touch("set_bibliography")
        self._bib(handle).entries = [list(e) for e in entries]

    def read_store(self) -> list[str]:
        return list(self.parts)

    def write_store(self, xml: str) -> None:
        self._touch("write_store")
        self.parts = [xml]

    def fields(self) -> list[FieldRef]:
        return list(self.field_list)

    def unlink_fields(self, handles: list[str]) -> int:
        self._touch("unlink_fields")
        gone = set(handles)
        before = len(self.field_list)
        self.field_list = [f for f in self.field_list if f.handle not in gone]
        return before - len(self.field_list)

    def delete_store(self) -> None:
        self._touch("delete_store")
        self.parts = []

    def stop_tracking_revisions(self) -> None:
        self.calls.append("stop_tracking_revisions")
        self.track_revisions = False

    def save(self) -> None:
        # 不走 _touch：保存不是对文档内容的改动
        self.calls.append("save")
        self.saves += 1
        self.info.saved = True

    def find_text_in_paragraph(self, para_index: int, text: str) -> list[int]:
        if not text:
            return []
        t = self._para_at(para_index).text()
        return list(range(t.count(text)))

    def replace_marker_with_control(
        self, para_index: int, occurrence: int, marker: str, tag: str, runs: Runs
    ) -> bool:
        para = self._para_at(para_index)
        t, at = para.text(), -1
        for _ in range(occurrence + 1):
            at = t.find(marker, at + 1)
            if at < 0:
                return False
        self._touch("replace_marker_with_control")
        c = FakeControl(self._new_handle(), tag, list(runs))
        para.items[at : at + len(marker)] = [c]
        return True

    def replace_paragraphs_with_bibliography(self, first: int, last: int) -> str:
        self._touch("replace_paragraphs_with_bibliography")
        targets = {id(self._para_at(i)) for i in range(first, last + 1)}
        pos = next(i for i, b in enumerate(self._blocks) if id(b) in targets)
        self._blocks = [b for b in self._blocks if id(b) not in targets]
        bib = _Bib(self._new_handle(), [])
        self._blocks.insert(pos, bib)
        return bib.handle

    def select_control(self, handle: str) -> None:
        self._get(handle)  # 不存在时报 NOT_FOUND
        self.selected.append(handle)

    @contextmanager
    def undo_record(self, name: str) -> Iterator[None]:
        if self._depth == 0:
            self.undo_records.append(name)
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1


class FakeWord:
    def __init__(self, docs: Sequence[FakeDoc] = ()) -> None:
        self.docs: list[FakeDoc] = []
        self.opened_files: list[FakeDoc] = []  # open_file 新开出来的文档，按顺序
        for d in docs:
            self.add(d)

    def add(self, doc: FakeDoc, *, active: bool | None = None) -> FakeDoc:
        self.docs.append(doc)
        if active or (active is None and len(self.docs) == 1):
            self.activate(doc)
        return doc

    def activate(self, doc: FakeDoc) -> None:
        for d in self.docs:
            d.info.active = d is doc

    def documents(self) -> list[DocInfo]:
        return [d.info.model_copy() for d in self.docs]

    def open_document(self, key: str) -> FakeDoc:
        for d in self.docs:
            if d.info.key == key:
                return d
        raise PaperNestError(ErrorCode.NOT_FOUND, f"文档未打开：{key}")

    def open_file(self, path: str) -> FakeDoc:
        """打开磁盘文件：已打开的同路径文档直接返回；否则找一份"磁盘字节与之相同"的已开文档，
        深拷贝成新文档（模拟 Word 打开刚复制出来的副本）。拷贝与原文档互不影响。"""
        for d in self.docs:
            if d.info.path == path:
                return d
        data = Path(path).read_bytes()
        for src in self.docs:
            if (
                src.info.path
                and Path(src.info.path).is_file()
                and (Path(src.info.path).read_bytes() == data)
            ):
                copy = deepcopy(src)
                copy.info = DocInfo(
                    key=path, name=Path(path).name, path=path, saved=True, active=False
                )
                copy.undo_records, copy.calls, copy.writes_outside_undo = [], [], []
                copy.saves = 0
                self.docs.append(copy)
                self.opened_files.append(copy)
                return copy
        raise PaperNestError(ErrorCode.NOT_FOUND, f"FakeWord 找不到与该文件匹配的文档：{path}")
