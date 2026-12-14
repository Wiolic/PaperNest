"""Word 端口协议与数据类（规格 10 第 4.2 节）。纯模块：不出现 Range/Find/偏移量等 COM 概念。"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import AbstractContextManager
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from papernest.services.word.render import Run, Runs

CITE_PREFIX = "papernest:cite:"
BIB_TAG = "papernest:bibliography"
OBJECT_MARK = "￼"  # 段落文字里控件内文字的占位字符


class DocInfo(BaseModel):
    key: str  # FullName；未保存的新文档为 Name
    name: str
    path: str | None = None  # 未保存过为 None
    saved: bool = True  # Document.Saved
    active: bool = False
    read_only: bool = False
    protected: bool = False  # 增：ProtectionType != wdNoProtection（规格只在 4.3 提到）


class ControlRef(BaseModel):
    handle: str  # ContentControl.ID（Word 会话内唯一）
    tag: str
    text: str
    story: Literal["main", "other"] = "main"
    para_index: int = 0  # 主文中的段落序号（0 起）；other 为 -1
    # 增：控件当前的逐 run 格式，供刷新判断"是否真的变了"；空表示端口没有提供，只比文字
    runs: list[Run] = Field(default_factory=list)


class ParagraphText(BaseModel):
    index: int
    text: str  # 控件内文字用 OBJECT_MARK 单字符占位；控件 handle 按出现顺序列在 controls
    controls: list[str] = Field(default_factory=list)
    style_name: str = ""
    in_table: bool = False


class SelectionInfo(BaseModel):
    para_index: int  # 光标（选区末尾）所在的主文段落
    in_control: str | None = None  # 光标在某控件内部时的 handle
    after_control: str | None = None  # 紧邻其后（中间无字符）的控件 handle
    has_selection: bool = False
    # 10g：选中的文字（控件内文字用 OBJECT_MARK 占位，同 ParagraphText.text）；无选区为 ""
    text: str = ""
    single_paragraph: bool = True  # 选区起止在同一主文段落


class FieldRef(BaseModel):
    handle: str
    code: str  # 域代码前 120 字符


class DocPort(Protocol):
    info: DocInfo
    track_revisions: bool

    def controls(self) -> list[ControlRef]: ...  # 文档顺序，含主文与其他文字流（含参考文献表控件）
    def paragraphs(self) -> list[ParagraphText]: ...  # 只主文
    def paragraph_count(self) -> int: ...  # 主文段落数
    def paragraphs_at(self, indices: Iterable[int]) -> dict[int, ParagraphText]: ...  # 只取这几段
    def selection(self) -> SelectionInfo: ...
    def insert_control_at_selection(self, tag: str, runs: Runs) -> str: ...  # 选区末尾
    def replace_control(self, handle: str, tag: str, runs: Runs) -> str: ...  # 增：原位换成新控件
    def insert_control_after_anchor(
        self, para_index: int, anchor: str, before_punct: bool, tag: str, runs: Runs
    ) -> str | None: ...
    def set_control_runs(self, handle: str, runs: Runs) -> None: ...
    def set_control_tag(self, handle: str, tag: str) -> None: ...
    def delete_control(self, handle: str, keep_text: bool) -> None: ...
    def bibliography(self) -> list[str]: ...  # 参考文献表控件 handle
    # heading 为空串则不加标题段（第 5.5 节"没有表时在光标处新建"：先建再 move）
    def create_bibliography_at_end(self, heading: str) -> str: ...
    def move_bibliography_to_selection(self, handle: str) -> None: ...
    def set_bibliography(self, handle: str, entries: list[Runs]) -> None: ...
    def read_store(self) -> list[str]: ...  # 本命名空间的部件 XML
    def write_store(self, xml: str) -> None: ...  # 整体替换：删旧部件、加新部件
    def fields(self) -> list[FieldRef]: ...
    # 增（第 3 段，纯文本副本）：把这些域转成纯文字（留显示结果）。handle 取自 fields()，
    # 实现自行处理"删一个后序号变化"（com 按序号从大到小解除）；返回实际解除的个数
    def unlink_fields(self, handles: list[str]) -> int: ...
    def delete_store(self) -> None: ...  # 增：删除本命名空间的全部数据部件
    def save(self) -> None: ...  # 增：保存文档（只用于刚生成的副本）
    def stop_tracking_revisions(self) -> None: ...  # 增：关修订（只用于刚生成的副本）
    def find_text_in_paragraph(self, para_index: int, text: str) -> list[int]: ...
    def replace_marker_with_control(
        self, para_index: int, occurrence: int, marker: str, tag: str, runs: Runs
    ) -> bool: ...
    def replace_paragraphs_with_bibliography(self, first: int, last: int) -> str: ...
    def undo_record(self, name: str) -> AbstractContextManager[None]: ...
    # 增（10c 第 5 段）：选中控件并把 Word 窗口提到前面，供写作页"定位到引用"；不改文档
    def select_control(self, handle: str) -> None: ...
    # 增（10g）：光标所在句（Selection.Sentences(1)，控件占位同 paragraphs()）；不在主文为 ""
    def sentence_at_caret(self) -> str: ...
    # 增（10g）：把这份文档的 Word 窗口提到前台，不改文档、不动选区
    def activate(self) -> None: ...


class WordPort(Protocol):
    def documents(self) -> list[DocInfo]: ...
    def open_document(self, key: str) -> DocPort: ...  # 只连接已打开的文档
    # 增（第 3 段）：打开磁盘上的文件并可见（唯一例外：纯文本副本，规格 7 节）
    def open_file(self, path: str) -> DocPort: ...
