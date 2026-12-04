"""维护类测试的小助手：往样例库里造状态（全部虚构）。"""

from __future__ import annotations

from pathlib import Path

from papernest.core.note_io import read_note
from papernest.services import maintenance as mt
from papernest.services.context import ServiceContext

X = "2022-Nature-Hybrid-Membrane-Design"  # 与 X-2 互为前缀
X2 = "2022-Nature-Hybrid-Membrane-Design-2"
OTHER = "2023-JACS-Nickel-Catalyst-Selective"
NEW = "2022-Nature-Hybrid-Membrane-Redesign"


def note_citekeys(root: Path) -> list[str]:
    return [p.stem for p in sorted((root / "notes").glob("*.md"))]


def set_characterization(root: Path, ck: str, mapped: list[str], unmapped: list[str]) -> None:
    ctx = ServiceContext.open(root)
    try:
        lib = ctx.library
        n = read_note(lib.note_path(ck), lib.config.note.sections)
        lib.atomic_write(
            lib.note_path(ck),
            mt.note_bytes_with(n, characterization=mapped, characterization_unmapped=unmapped),
        )
        ctx.index.sync()
    finally:
        ctx.close()


def put_inbox(root: Path, n: int) -> list[Path]:
    inbox = root / "inbox"
    inbox.mkdir(exist_ok=True)
    out = []
    for i in range(n):
        f = inbox / f"scan-{i}.pdf"
        f.write_bytes(b"%PDF-1.4 fake " + str(i).encode())
        out.append(f)
    return out
