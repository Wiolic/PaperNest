"""开发者脚本：用虚构样例库离屏渲染 10g（Word 选中文字引文献）的界面截图到 docs/screens/10g-*.png。

    uv run --no-sync python tools/selcite_screens.py [--out docs/screens]

只用 tests/gui/sample_library.py 的虚构数据与 FakeWord，不碰真实库、不连 Word、不调 LLM；
全局快捷键换成替身后端，不向系统注册；用户级配置与凭据库都指向临时目录或内存。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from papernest.interfaces.gui import hotkey  # noqa: E402
from papernest.interfaces.gui.app import Launcher, prepare_app  # noqa: E402
from papernest.interfaces.gui.dialogs.selcite import SelCiteDialog  # noqa: E402
from papernest.interfaces.gui.main_window import MainWindow  # noqa: E402
from papernest.interfaces.gui.pages.settings import SettingsPage  # noqa: E402
from papernest.interfaces.gui.pages.writing import WritingPage  # noqa: E402
from papernest.services.citations import ClaimResult, Judged  # noqa: E402
from papernest.services.word import (  # noqa: E402
    SelCitePartResult,
    SelCiteResult,
    insert_citation,
    read_selection_target,
)
from tests.fakes.word import FakeDoc, FakeWord  # noqa: E402
from tests.gui.sample_library import FEATURED, make_sample_library  # noqa: E402

S1 = "配位环境的不对称会削弱中间体吸附。"
S2 = "低铱载量的阳极仍可维持工业电流密度。"


def wait(ms: int) -> None:
    app = QApplication.instance()
    assert app is not None
    t = QTimer()
    t.setSingleShot(True)
    done = [False]
    t.timeout.connect(lambda: done.__setitem__(0, True))
    t.start(ms)
    while not done[0]:
        app.processEvents()


class _Backend:
    taken: set[tuple[int, int]] = set()

    def register(self, hotkey_id: int, mods: int, vk: int) -> bool:
        return (mods, vk) not in self.taken

    def unregister(self, hotkey_id: int) -> None:
        return None


def shot(widget: QWidget, path: Path, margin: int = 0, bg: str | None = None) -> None:
    pm = widget.grab()
    if margin:
        canvas = QPixmap(pm.width() + margin * 2, pm.height() + margin * 2)
        canvas.fill(QColor(bg or "#F3F1EA"))
        p = QPainter(canvas)
        p.drawPixmap(margin, margin, pm)
        p.end()
        pm = canvas
    pm.save(str(path))
    print("saved", path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "screens")
    args = ap.parse_args()
    prepare_app([])
    tmp = Path(tempfile.mkdtemp(prefix="papernest-screens-"))
    os.environ["PAPERNEST_CONFIG_DIR"] = str(tmp / "user-config")
    os.environ.pop("PAPERNEST_LLM_API_KEY", None)
    import keyring

    from tests.conftest import _MemoryKeyring

    keyring.set_keyring(_MemoryKeyring())
    backend = _Backend()
    hotkey.default_backend = lambda: backend  # type: ignore[assignment]
    lib = make_sample_library(tmp / "示例库", 60)
    settings = QSettings(str(tmp / "gui.ini"), QSettings.Format.IniFormat)
    launcher = Launcher(
        lib, adapters="none", settings=settings, interactive=False, min_show_ms=0, on_screen=False
    )
    got: list[MainWindow] = []
    launcher.ready.connect(lambda w: got.append(w))
    launcher.start()
    while not got:
        wait(50)
    win = got[0]
    win.resize(1240, 800)
    wait(400)
    assert win.session is not None
    ctx = win.session.ctx
    doc = FakeDoc("论文草稿.docx", [f"{S1}{S2}", "后面还有一段正文用来占位，长度足够。"])
    doc.set_cursor(0, 0, select=len(S1))
    fake = FakeWord([doc])
    ctx.word = lambda: fake
    args.out.mkdir(parents=True, exist_ok=True)

    def judged(key: str, verdict: str, reason: str) -> Judged:
        item = ctx.index.get(key)
        assert item is not None
        return Judged(
            citekey=key,
            title=item.title,
            journal=item.journal,
            year=item.year,
            verdict=verdict,  # type: ignore[arg-type]
            reason=reason,
        )

    keys = [f[0] for f in FEATURED[:4]]
    target = read_selection_target(ctx, None)
    support = [
        judged(keys[0], "support", "报告了配位不对称对中间体吸附的削弱，机理与这句一致。"),
        judged(keys[1], "support", "DFT 结果给出类似的吸附能变化趋势。"),
        judged(keys[2], "support", "实验上观察到相同方向的活性变化。"),
    ]
    contra = [judged(keys[3], "contradict", "认为该效应在高载量下不成立。")]
    res = SelCiteResult(
        target=target,
        claim=ClaimResult(text=target.sentence, needs_citation=True, judged=[*support, *contra]),
        support=support,
        contradict=contra,
        default_keys=[keys[0]],
        llm_calls=4,
    )

    def dialog() -> SelCiteDialog:
        d = SelCiteDialog(win.session, win.word_pool())
        d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        d.show()
        return d

    insert_citation(ctx, None, [keys[1]])  # 先引一篇，小窗里它标"文中已引 [1]"
    d = dialog()
    d.show_result(res)
    win.word_pool().waitForDone(5000)
    wait(300)
    shot(d, args.out / "10g-selcite-result.png", 24)
    d.close()

    d = dialog()
    d.show_result(
        res.model_copy(update={"target": target.model_copy(update={"already_cited": True})})
    )
    d.insert_picked()
    win.word_pool().waitForDone(5000)
    wait(300)
    shot(d, args.out / "10g-selcite-inserted.png", 24)
    d.close()

    d = dialog()
    d.fail_text("一次只选一句（选区跨段了）。整段或多段请用 Word 页的自动建议")
    wait(200)
    shot(d, args.out / "10g-selcite-error.png", 24)
    d.close()

    # 多句（★ 验收用户定：整段选中时分句插）
    doc.set_cursor(0, 0, select=len(S1) + len(S2))
    mt = read_selection_target(ctx, None)
    parts = [
        SelCitePartResult(
            part=i,
            claim=ClaimResult(text=p.sentence, needs_citation=True, judged=[]),
            support=sup,
            default_keys=[sup[0].citekey],
        )
        for i, (p, sup) in enumerate(zip(mt.parts, [support[:3], support[1:3]], strict=True))
    ]
    d = dialog()
    d.show_result(
        SelCiteResult(
            target=mt,
            claim=parts[-1].claim,
            support=parts[-1].support,
            default_keys=parts[-1].default_keys,
            parts=parts,
        )
    )
    wait(200)
    shot(d, args.out / "10g-selcite-multi.png", 24)
    d.close()
    doc.set_cursor(0, 0, select=len(S1))

    win.show_page("settings")
    page = win.pages["settings"]
    assert isinstance(page, SettingsPage)
    page.request_section("writing")
    wait(400)
    shot(win, args.out / "10g-settings-hotkey.png")
    backend.taken.add((3, 0x78))
    panel = page.panels["writing"]
    panel.edit.setText("Ctrl+Alt+F9")  # type: ignore[attr-defined]
    panel.commit()  # type: ignore[attr-defined]
    wait(200)
    shot(win, args.out / "10g-settings-hotkey-taken.png")

    win.show_page("writing")
    wpage = win.pages["writing"]
    assert isinstance(wpage, WritingPage)
    wpage.set_section("cite")
    wait(300)
    wpage.cite.fetch_selection()
    wpage.word_pool.waitForDone(5000)
    wait(300)
    shot(win, args.out / "10g-cite-card-source.png")
    win.close()
    launcher.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
