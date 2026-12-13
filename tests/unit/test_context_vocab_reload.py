"""常驻上下文在 vocab/ 被外部改动后重读词表（阶段 10 验收：服务里 Word 刷新仍用旧期刊缩写）。"""

from __future__ import annotations

import os
from pathlib import Path

from papernest.core.vocab import Vocab
from papernest.services.context import ServiceContext


def _bump(p: Path) -> None:
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))


def test_reload_after_external_change(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        assert ctx.reload_vocab_if_changed() is False  # 没改动不重读
        old = ctx.vocab
        # 另一个进程（如 CLI paper enrich）改了 journals.yaml
        other = Vocab.load(small_lib_path / "vocab")
        entry = other.journals[0]
        entry.iso_abbr = "Test. Abbr."
        other.save()
        _bump(small_lib_path / "vocab" / "journals.yaml")
        assert ctx.reload_vocab_if_changed() is True
        assert ctx.vocab is not old
        assert ctx.vocab.journal(entry.name).iso_abbr == "Test. Abbr."  # type: ignore[union-attr]
        assert ctx.reload_vocab_if_changed() is False
    finally:
        ctx.close()


def test_broken_vocab_keeps_old(small_lib_path: Path) -> None:
    ctx = ServiceContext.open(small_lib_path)
    try:
        old = ctx.vocab
        p = small_lib_path / "vocab" / "journals.yaml"
        p.write_text("- : : [broken", encoding="utf-8")
        _bump(p)
        assert ctx.reload_vocab_if_changed() is False
        assert ctx.vocab is old
    finally:
        ctx.close()
