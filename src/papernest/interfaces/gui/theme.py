"""色板、字体与全局样式表：界面颜色与字号的唯一来源（规格 10c 第 3.1 节）。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase

from papernest.interfaces.gui.paths import asset_path
from papernest.services.tag_manage import default_color_index

_log = logging.getLogger(__name__)

# ---- 色板 ----

WINDOW_BG = "#F0EEE6"
WINDOW_DOT = "#E2DDD1"
CARD = "#FFFFFF"
PANEL = "#FAF9F5"
PANEL_2 = "#FCFBF8"
LINE = "#E7E3D9"
LINE_2 = "#EBE6DB"
COL_RULE = "#E4DFD3"  # 列头分隔线
INK = "#1F1E1B"
INK_2 = "#6B6A63"  # 次要字
INK_3 = "#8A877E"  # 弱字
INK_NAV = "#4A4943"
PRIMARY = "#9CC3E6"
ON_PRIMARY = "#14324F"
SEL_BG = "#E9F2FB"
NAV_ON_BG = "#E3EEFA"
SEL_BAR = "#9CC3E6"
DEEP_BLUE = "#2C5A86"
ACCENT = "#D97757"  # 星、红点、徽标
STAR_OFF = "#E3DED3"
NOTE_BG = "#FFFAF6"
NOTE_LINE = "#E7B59C"
NOTE_INK = "#9A5B3F"
DANGER = "#A33A3A"
DANGER_BG = "#F6DCDC"
SUCCESS = "#2D6655"
SUCCESS_BG = "#DCEFE9"
# 结论块与详情头：左上 → 右下
KEY_GRADIENT = ("#FBEEE6", "#F6EFE6", "#EEF4FB")
RING_TRACK = "#EBE7DE"

# 圆角
R_BIG = 20
R_CARD = 14
R_CTRL = 9

# 标签调色板（底, 字, 色点）：设计稿 10c-directions.html 的 PAL 表原样照搬，顺序固定
TAG_PALETTE: tuple[tuple[str, str, str], ...] = (
    ("#E2EEF9", "#2C5A86", "#7FB0DE"),
    ("#DCEFE9", "#2D6655", "#7CC0AA"),
    ("#EFE7F7", "#62478C", "#B39AD8"),
    ("#ECEAE4", "#55524A", "#B5B0A3"),
    ("#FBE4DA", "#9A4A2C", "#E8A088"),
    ("#F6ECD2", "#7F6420", "#D8BD70"),
    ("#E5ECF6", "#3C5476", "#94ABD0"),
    ("#F9E3EA", "#8D3D57", "#DC9BB0"),
    ("#E3F0DF", "#3F6A37", "#99C58C"),
    ("#FDE7CF", "#8A5418", "#EEB070"),
    ("#E6F1F1", "#2F6464", "#86BCBC"),
    ("#E8E6F4", "#4A4785", "#A5A1D6"),
    ("#F3EEE2", "#6B5A2E", "#C8B88C"),
)
# 标签菜单里给用户挑的 7 色（调色板的下标）
TAG_PICKER = (0, 1, 2, 4, 5, 7, 8)


@dataclass(frozen=True)
class TagStyle:
    bg: str
    fg: str
    dot: str


def _mix(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    r = round(ca.red() + (cb.red() - ca.red()) * t)
    g = round(ca.green() + (cb.green() - ca.green()) * t)
    bl = round(ca.blue() + (cb.blue() - ca.blue()) * t)
    return QColor(r, g, bl).name().upper()


def tag_style(name: str, stored: str | None) -> TagStyle:
    """标签的底/字/点色。stored 是 state 里存的 #RRGGBB（调色板某组的色点色）；
    没存时按名字哈希落到一组；反查不到时以它为点色推出底和字（裁决见规格 3.1）。"""
    if stored:
        key = stored.upper()
        for bg, fg, dot in TAG_PALETTE:
            if dot == key:
                return TagStyle(bg, fg, dot)
        return TagStyle(_mix(key, "#FFFFFF", 0.88), _mix(key, "#000000", 0.45), key)
    bg, fg, dot = TAG_PALETTE[default_color_index(name, len(TAG_PALETTE))]
    return TagStyle(bg, fg, dot)


TagStyleLookup = Callable[[str], TagStyle]


def tag_styler(colors: dict[str, str]) -> TagStyleLookup:
    """按一份颜色表（state 的 tag_colors）查标签样式，结果缓存；颜色表变了就换一个新的。"""
    cache: dict[str, TagStyle] = {}

    def lookup(name: str) -> TagStyle:
        s = cache.get(name)
        if s is None:
            s = cache[name] = tag_style(name, colors.get(name))
        return s

    return lookup


# ---- 字体 ----

# 用户定（2026-12-11，看过字体比较页）：拉丁一律 Inter（打开等宽数字），Unbounded 只用于
# "PaperNest" 字标，中文用系统雅黑；页面标题是中文，用雅黑粗体。
# 中文为主的文字：中文字体打头（拉丁字体打头时汉字被顶高，见规格 3.3）
CJK_FAMILIES = ["Microsoft YaHei UI", "PingFang SC", "Inter"]
LATIN_FAMILIES = ["Inter", "Microsoft YaHei UI", "PingFang SC"]
WORDMARK_FAMILIES = ["Unbounded", "Inter", "Microsoft YaHei UI"]

# 字号（px）
FS_BODY = 14
FS_LIST_TITLE = 14
FS_META = 12
FS_BUTTON = 12
FS_TAG = 11.5
FS_DETAIL_TITLE = 22
FS_PAGE_TITLE = 22

_loaded_fonts: list[str] = []


def load_fonts(font_dir: Path | None = None) -> list[str]:
    """加载随程序打包的字体，返回加载到的字体族名；缺文件时什么也不做。"""
    folder = font_dir or asset_path("fonts")
    families: list[str] = []
    if folder.is_dir():
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() not in (".ttf", ".otf"):
                continue
            fid = QFontDatabase.addApplicationFont(str(f))
            if fid < 0:
                _log.warning("字体加载失败：%s", f.name)
                continue
            families.extend(QFontDatabase.applicationFontFamilies(fid))
    _loaded_fonts[:] = sorted(set(families))
    return list(_loaded_fonts)


def font(
    size: float = FS_BODY,
    *,
    weight: QFont.Weight = QFont.Weight.Normal,
    kind: str = "cjk",
) -> QFont:
    """kind: cjk（中文为主）、latin（英文标题、期刊、数字、citekey）、wordmark（只用于
    "PaperNest" 字标）。字号单位 px。数字一律等宽（tnum），列表里上下对齐。"""
    families = {"cjk": CJK_FAMILIES, "latin": LATIN_FAMILIES, "wordmark": WORDMARK_FAMILIES}[kind]
    f = QFont()
    f.setFamilies(families)
    # 设计稿以 CSS px 计；Qt 逻辑 DPI 为 96，1px = 0.75pt（11.5px 这类小数字号也能表达）
    f.setPointSizeF(size * 0.75)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setFeature(QFont.Tag("tnum"), 1)
    return f


def qss_font(f: QFont) -> str:
    """把 QFont 写成 QSS 片段：全局 QSS 的 font-size 会盖过 setFont，带样式表的控件要用它。"""
    fams = ", ".join(f'"{x}"' for x in f.families())
    px = f.pointSizeF() / 0.75
    return f"font-family: {fams}; font-size: {px:.2f}px; font-weight: {int(f.weight())};"


def app_stylesheet() -> str:
    """QSS 控件的全局样式；自绘控件不靠它。

    不写 min-height、不在 padding 里补上下偏移：min-height 管的是内容框，加上边框后
    比控件本身高，会把字顶下去（实测 2px）；高度一律在代码里 setFixedHeight。
    Qt 里雅黑在按钮/输入框中按字体度量居中，实测与墨迹居中相差 ≤ 1px，不需补正
    （网页版的"顶部垫 1px"不适用于 Qt）。居中由 tests/gui/test_text_centering.py 量。
    """
    cjk = ", ".join(f'"{f}"' for f in CJK_FAMILIES)
    return f"""
QWidget {{ color: {INK}; font-family: {cjk}; font-size: {FS_BODY}px; }}
QToolTip {{ background: {CARD}; color: {INK}; border: 1px solid {LINE}; padding: 4px 8px; }}
QPushButton {{
    background: {PANEL}; border: 1px solid {LINE}; border-radius: {R_CTRL}px;
    padding: 0 12px; font-size: {FS_BUTTON}px;
}}
QPushButton:hover {{ background: {SEL_BG}; border-color: {PRIMARY}; }}
QPushButton[primary="true"] {{
    background: {PRIMARY}; border-color: {PRIMARY}; color: {ON_PRIMARY};
}}
QPushButton:disabled {{ color: {INK_3}; }}
QLineEdit, QPlainTextEdit, QTextBrowser {{
    background: {CARD}; border: 1px solid {LINE}; border-radius: {R_CTRL}px;
    selection-background-color: {SEL_BG}; selection-color: {INK};
}}
QLineEdit {{ padding: 0 10px; font-size: 13px; }}
QListWidget, QListView, QTableView {{
    background: {CARD}; border: none; outline: 0;
}}
QListWidget::item {{ padding: 6px 8px; border-radius: 8px; }}
QListWidget::item:selected {{ background: {SEL_BG}; color: {INK}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {LINE}; border-radius: 4px; min-width: 30px; }}
QSplitter::handle {{ background: transparent; }}
QProgressBar {{ background: {RING_TRACK}; border: none; border-radius: 3px; height: 6px; }}
QProgressBar::chunk {{ background: {PRIMARY}; border-radius: 3px; }}
"""
