"""开发者脚本：由 logo.svg 生成各尺寸 PNG 与多尺寸 papernest.ico（产物进 git）。

用法：uv run python tools/make_icons.py
"""

from __future__ import annotations

import struct
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QGuiApplication, QImage

from papernest.interfaces.gui.paths import asset_path
from papernest.interfaces.gui.widgets.icons import render_logo

SIZES = (16, 24, 32, 48, 64, 128, 256)


def png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, b"PNG")  # type: ignore[call-overload]
    buf.close()
    return bytes(data.data())


def build_ico(pngs: list[tuple[int, bytes]]) -> bytes:
    """多尺寸 ICO，每项用 PNG 压缩（Windows Vista 起支持）。"""
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries = b""
    blobs = b""
    for size, blob in pngs:
        dim = 0 if size >= 256 else size  # 256 在目录里写 0
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        blobs += blob
    return header + entries + blobs


def main() -> int:
    _app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    out = asset_path("icons")
    out.mkdir(parents=True, exist_ok=True)
    pngs: list[tuple[int, bytes]] = []
    for size in SIZES:
        blob = png_bytes(render_logo(size))
        (out / f"papernest-{size}.png").write_bytes(blob)
        pngs.append((size, blob))
    asset_path("papernest.ico").write_bytes(build_ico(pngs))
    print(f"已生成 {len(SIZES)} 个 PNG 与 papernest.ico → {out.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
