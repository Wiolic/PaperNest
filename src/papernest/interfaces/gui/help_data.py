"""使用说明的章节（无 Qt）：assets/help/NN-*.md，第一行 `# 章名`。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from papernest.interfaces.gui.paths import assets_dir

QUICKSTART = "quickstart"
# 从哪一页点"使用说明"就打开哪一章
PAGE_CHAPTER = {
    "library": "library",
    "inbox": "inbox",
    "writing": "writing",
    "settings": "settings",
}
_COMMENT = re.compile(r"<!--.*?-->", re.S)


@dataclass(frozen=True)
class Chapter:
    key: str  # 文件名去掉序号与扩展名：01-quickstart.md → quickstart
    title: str
    text: str  # 去掉首行标题与 HTML 注释后的 Markdown


def help_dir() -> Path:
    return assets_dir() / "help"


def load_chapters(folder: Path | None = None) -> list[Chapter]:
    out: list[Chapter] = []
    for f in sorted((folder or help_dir()).glob("[0-9][0-9]-*.md")):
        raw = _COMMENT.sub("", f.read_text(encoding="utf-8")).strip()
        first, _, rest = raw.partition("\n")
        title = first.lstrip("#").strip() if first.startswith("#") else f.stem
        out.append(Chapter(key=f.stem.split("-", 1)[1], title=title, text=rest.strip()))
    return out


def chapter_for_page(page: str) -> str:
    return PAGE_CHAPTER.get(page, QUICKSTART)
