"""开发者脚本：用虚构样例库打开界面并截图到 docs/screens/10c-seg{2,3,4,5,6}-*.png。

    uv run --no-sync python tools/gui_screens.py [--out docs/screens] [--seg 2|3|4|5|6]

只用 tests/gui/sample_library.py 生成的虚构数据，不碰真实库。界面状态、用户级配置（最近的库）
写到临时目录；凭据库换成内存后端（不读写真实密钥与扩展令牌）。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from papernest.interfaces.gui.app import Launcher, prepare_app  # noqa: E402
from papernest.interfaces.gui.main_window import MainWindow  # noqa: E402
from papernest.interfaces.gui.pages.library import LibraryPage  # noqa: E402
from tests.gui.sample_library import add_inbox_sample, make_sample_library  # noqa: E402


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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "screens")
    ap.add_argument("-n", type=int, default=412)
    ap.add_argument("--seg", type=int, default=2, choices=(2, 3, 4, 5, 6))
    args = ap.parse_args()
    prepare_app([])
    tmp = Path(tempfile.mkdtemp(prefix="papernest-screens-"))
    os.environ["PAPERNEST_CONFIG_DIR"] = str(tmp / "user-config")
    os.environ.pop("PAPERNEST_LLM_API_KEY", None)
    import keyring

    from tests.conftest import _MemoryKeyring

    keyring.set_keyring(_MemoryKeyring())
    lib = make_sample_library(tmp / "示例库", args.n)
    if args.seg == 4:
        add_inbox_sample(lib)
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
    page = win.pages["library"]
    assert isinstance(page, LibraryPage)
    while page.result is None:
        wait(50)
    wait(400)
    args.out.mkdir(parents=True, exist_ok=True)
    if args.seg == 6:
        seg6(win, args.out, tmp)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0
    if args.seg == 5:
        seg5(win, args.out)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0
    if args.seg == 4:
        seg4(win, args.out)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0
    if args.seg == 3:
        seg3(win, page, args.out)
        win.close()
        launcher.shutdown()
        print("截图已存到", args.out)
        return 0

    # 1 全宽列表，悬停第 3 行与"年份"列头
    page.table.hover_row = 2
    page.table.header_view.hover = 2
    page.table.viewport().update()
    page.table.header_view.viewport().update()
    wait(100)
    win.grab().save(str(args.out / "10c-seg2-list.png"))
    page.table.hover_row = -1
    page.table.header_view.hover = -1

    # 2 按标签筛选
    page.set_tag("析氧")
    wait(600)
    win.grab().save(str(args.out / "10c-seg2-tag.png"))
    page.set_tag(None)
    wait(600)

    # 3 详情（固定）
    page.detail.set_pinned(True)
    page.open_paper(page.model.rows()[0].citekey)
    wait(800)
    win.grab().save(str(args.out / "10c-seg2-detail.png"))

    # 4 标签"⋯"菜单
    tl = page.tag_list
    idx = tl.tag_model.index(1, 0)
    tl.hover_row = 1
    tl.viewport().update()
    name = tl.tag_model.shown()[1].name
    from papernest.interfaces.gui.dialogs.tags import TagMenu

    menu = TagMenu(name, tl.tag_model.shown()[1].count, tl.tag_model.styler(name).dot, win)
    rect = tl.visualRect(idx)
    pos = tl.viewport().mapTo(win, QPoint(rect.right() - 24, rect.bottom() + 2))
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    menu.popup(win.mapToGlobal(pos))
    wait(300)
    shot = win.grab()
    p = QPainter(shot)
    p.drawPixmap(pos, menu.grab())
    p.end()
    shot.save(str(args.out / "10c-seg2-tagmenu.png"))
    menu.close()

    win.close()
    launcher.shutdown()
    print("截图已存到", args.out)
    return 0


def _overlay(win: MainWindow, popup: QWidget, global_pos: QPoint) -> QPixmap:
    """不上屏的弹窗单独抓图，再贴到窗口截图上。"""
    shot = win.grab()
    p = QPainter(shot)
    p.drawPixmap(win.mapFromGlobal(global_pos), popup.grab())
    p.end()
    return shot


def seg3(win: MainWindow, page: LibraryPage, out: Path) -> None:
    """第 3 段：标签候选弹窗、研究笔记编辑、"更多"菜单、保存后（打星 + 降级警告）。"""
    page.detail.set_pinned(True)
    ck = page.model.rows()[0].citekey
    page.open_paper(ck)
    wait(900)

    # 1 "+ 标签"候选弹窗，输入"配位"
    page.open_tag_picker()
    picker = page.picker
    assert picker is not None
    picker.edit.setText("配位")
    wait(200)
    _overlay(win, picker, picker.pos()).save(str(out / "10c-seg3-picker.png"))
    picker.edit.clear()
    wait(100)
    _overlay(win, picker, picker.pos()).save(str(out / "10c-seg3-picker-common.png"))
    picker.close()
    wait(200)

    # 2 研究笔记编辑中
    note = page.detail.note
    note.start_edit()
    note.editor.setPlainText(
        note.text() + "\n\n## 待核实\n对照样品的 Ni 载量要去 SI 表 S2 查原始数据。"
    )
    wait(200)
    win.grab().save(str(out / "10c-seg3-note-edit.png"))

    # 3 保存（## 降级出警告）+ 打 5 星
    note.request_save()
    page.detail.stars.click_star(5)
    while not page.edits_idle():
        wait(50)
    wait(900)
    win.grab().save(str(out / "10c-seg3-saved.png"))

    # 4 "更多"菜单
    menu = page.build_more_menu(ck)
    pos = page.more_menu_pos(menu)
    menu.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    menu.popup(pos)
    wait(300)
    _overlay(win, menu, pos).save(str(out / "10c-seg3-more.png"))
    menu.close()


def seg4(win: MainWindow, out: Path) -> None:
    """收件页：新入库（全部）、疑似重复、元数据缺失、查新、待下载、入库失败、空状态。"""
    from papernest.interfaces.gui.pages.inbox import InboxPage

    win.show_page("inbox")
    page = win.pages["inbox"]
    assert isinstance(page, InboxPage)
    while page.snapshot is None or page.loading:
        wait(50)

    def shot(ident_kind: str, name: str, index: int = 0) -> None:
        assert page.snapshot is not None
        rows = [r for r in page.rows() if r.kind == ident_kind]
        page.select(rows[index].ident)
        for _ in range(100):
            wait(30)
            if (
                page.current == rows[index].ident
                and page.detail_stack.currentWidget() is not page.placeholder
            ):
                break
        wait(300)
        win.grab().save(str(out / f"10c-seg4-{name}.png"))

    shot("new", "new")
    review = [r for r in page.rows() if r.kind == "review"]
    dup = next(i for i, r in enumerate(review) if r.sub_kind == "疑似重复")
    meta = next(i for i, r in enumerate(review) if r.sub_kind == "元数据缺失")
    page.set_category("review")
    wait(200)
    shot("review", "review-dup", dup)
    shot("review", "review-meta", meta)
    page.set_category("all")
    wait(200)
    shot("hit", "hit")
    shot("want", "want", 1)
    shot("error", "error")
    page.set_category("want")
    wait(100)
    page.categories.hover = 3
    page.categories.update()
    wait(100)
    win.grab().save(str(out / "10c-seg4-category.png"))


def _settle_word(panel: object) -> None:
    for _ in range(4):
        panel.word_pool.waitForDone(10000)  # type: ignore[attr-defined]
        wait(60)
        while panel.loading:  # type: ignore[attr-defined]
            wait(30)


def seg5(win: MainWindow, out: Path) -> None:
    """写作页：Word（未连接、有文档）、自动建议对话框、引文献结果、综述编辑。"""
    from papernest.interfaces.gui.dialogs.autocite import AutociteDialog
    from papernest.interfaces.gui.pages.writing import WritingPage
    from papernest.services.citations import CiteResult, ClaimResult, Judged
    from papernest.services.word import AutociteResult, Suggestion
    from tests.fakes.word import FakeDoc, FakeWord, cite
    from tests.gui.sample_library import FEATURED

    assert win.session is not None
    ctx = win.session.ctx
    fake = FakeWord()
    ctx.word = lambda: fake
    page = win.pages["writing"]
    assert isinstance(page, WritingPage)
    win.show_page("writing")
    page.set_section("word")
    panel = page.word
    _settle_word(panel)
    win.grab().save(str(out / "10c-seg5-word-offline.png"))

    keys = [f[0] for f in FEATURED[:6]]
    for i, k in enumerate(keys):
        ctx.state.add_word_cite(f"{i:012x}", [k])
    ctx.state.add_word_cite("f" * 12, [keys[0], "2023-AdvMater-Ionomer-Cryo-Tomography"])
    paras = [
        ["单原子 Ni 的配位换成 N3C 后 CO 选择性显著提高", cite(f"{0:012x}"), "。"],
        ["低铱载量的阳极仍可维持工业电流密度", cite(f"{1:012x}"), cite(f"{2:012x}"), "。"],
        ["晶格应变稳定了酸性析氧中的氧化钌", cite(f"{3:012x}"), "。"],
        ["拉曼光谱显示晶格氧参与反应", cite(f"{4:012x}"), cite("f" * 12), "。"],
        ["双极膜界面催化剂加快水解离", cite(f"{5:012x}"), cite(f"{0:012x}"), "。"],
    ]
    doc = fake.add(
        FakeDoc("第三章 单原子催化 v4.docx", paras, path="D:/样例/第三章 单原子催化 v4.docx")
    )
    fake.add(FakeDoc("组会汇报.docx", ["占位"], path="D:/样例/组会汇报.docx"), active=False)
    doc.track_revisions = True
    from papernest.services import word as word_svc

    word_svc.refresh_document(ctx, doc.info.key)
    panel.reload()
    _settle_word(panel)
    panel.search.setText("ionomer")
    panel.run_search()
    for _ in range(100):
        wait(30)
        if panel.hits:
            break
    if panel.hits:
        panel.toggle_pending(panel.hits[0])
    wait(300)
    win.grab().save(str(out / "10c-seg5-word.png"))

    # 自动建议：直接放一个已完成的任务
    rec = ctx.state.job_create("word_autocite", {})
    j1 = Judged(
        citekey=keys[0],
        title=FEATURED[0][1],
        journal=FEATURED[0][2],
        year=FEATURED[0][3],
        verdict="support",
        reason="N3C 让中间体吸附减弱到刚好能脱附。",
    )
    j2 = Judged(
        citekey=keys[2],
        title=FEATURED[2][1],
        journal=FEATURED[2][2],
        year=FEATURED[2][3],
        verdict="contradict",
        reason="认为低铱下稳定性不足。",
    )
    sugs = [
        Suggestion(
            sid="s1",
            para_index=0,
            sentence="单原子 Ni 的配位换成 N3C 后 CO 选择性显著提高。",
            anchor="CO 选择性显著提高",
            claim="",
            needs_citation=True,
            located=True,
            support=[j1],
            contradict=[j2],
            default_keys=[keys[0]],
        ),
        Suggestion(
            sid="s2",
            para_index=1,
            sentence="低铱载量的阳极仍可维持工业电流密度。",
            anchor="仍可维持工业电流密度",
            claim="",
            needs_citation=True,
            located=True,
            already_cited=True,
            support=[j1],
        ),
        Suggestion(
            sid="s3",
            para_index=-1,
            sentence="这一结论在中性电解液中同样成立。",
            anchor=None,
            claim="",
            needs_citation=True,
            located=False,
            support=[j1],
        ),
    ]
    res = AutociteResult(
        doc_key=doc.info.key, doc_fingerprint="", suggestions=sugs, skipped_paragraphs=2
    )
    ctx.state.job_update(rec.id, status="running")
    ctx.state.job_update(rec.id, status="succeeded", result=res.model_dump(mode="json"))
    dlg = AutociteDialog(panel, parent=win)
    for _ in range(100):
        wait(30)
        if dlg.result is not None:
            break
    dlg.resize(720, 640)
    dlg.show()
    wait(300)
    dlg.grab().save(str(out / "10c-seg5-autocite.png"))
    dlg.close()

    # 引文献
    cres = CiteResult(
        claims=[
            ClaimResult(
                text="配位环境的不对称会削弱中间体吸附，从而提高 CO 选择性",
                needs_citation=True,
                judged=[
                    j1,
                    Judged(
                        citekey=keys[1],
                        title=FEATURED[1][1],
                        journal=FEATURED[1][2],
                        year=FEATURED[1][3],
                        verdict="unclear",
                        reason="讲的是另一类体系，只能部分支持。",
                    ),
                ],
            ),
            ClaimResult(
                text="低铱载量的阳极仍可维持工业电流密度",
                needs_citation=True,
                judged=[
                    Judged(
                        citekey=keys[1],
                        title=FEATURED[1][1],
                        journal=FEATURED[1][2],
                        year=FEATURED[1][3],
                        verdict="support",
                        reason="低载量下长时间稳定运行。",
                    ),
                    j2,
                ],
            ),
        ],
        llm_calls=3,
    )
    crec = ctx.state.job_create(
        "cite",
        {
            "text": "配位环境的不对称会削弱中间体吸附，从而提高 CO 选择性。"
            "低铱载量的阳极仍可维持工业电流密度。"
        },
    )
    ctx.state.job_update(crec.id, status="running")
    ctx.state.job_update(crec.id, status="succeeded", result=cres.model_dump(mode="json"))
    page.set_section("cite")
    cp = page.cite
    cp.load_recent()
    cp.open_job(crec.id)
    for _ in range(100):
        wait(30)
        if cp.view is not None and cp.cards:
            break
    wait(300)
    win.grab().save(str(out / "10c-seg5-cite.png"))

    seg5_topics(win, page, out)


def seg5_topics(win: MainWindow, page: object, out: Path) -> None:
    """综述：建一个主题文件（虚构），打开编辑。"""
    from papernest.services import topics
    from tests.gui.sample_library import FEATURED

    assert win.session is not None
    ctx = win.session.ctx
    md = (
        "# 单原子 CO2RR\n\n## 配位环境与选择性\n\n"
        f"单原子 Ni 的配位从 N4 换成 N3C 后，CO 法拉第效率升到 97% [[{FEATURED[0][0]}]]。"
        "这一提升只在 −0.5 至 −0.8 V 的窗口内成立。\n\n"
        f"另一条思路见 [[{FEATURED[1][0]}]]，但它针对的是 C2 产物。\n\n"
        "## 原位表征\n\n原位红外 [[2024-ChemSci-Ni-ATR-IR]] 显示……\n"
    )
    topics.apply_save_topic(ctx, topics.plan_save_topic(ctx, "单原子 CO2RR", md))
    page.set_section("topic")  # type: ignore[attr-defined]
    tp = page.topics  # type: ignore[attr-defined]
    opener = getattr(tp, "open_topic", None)
    for _ in range(60):
        wait(50)
    if callable(opener):
        opener(topics.topic_slug("单原子 CO2RR"))
    for _ in range(60):
        wait(50)
    editor = getattr(tp, "editor", None)
    if editor is not None:
        editor.appendPlainText("\n补一句还没保存的修改。")
    wait(900)
    win.grab().save(str(out / "10c-seg5-topic.png"))


def seg6(win: MainWindow, out: Path, tmp: Path) -> None:
    """设置页各节、令牌对话框、首次无库对话框。"""
    from datetime import datetime

    from papernest.interfaces.gui.dialogs.first_run import FirstRunDialog
    from papernest.interfaces.gui.dialogs.settings_dialogs import TokenDialog
    from papernest.interfaces.gui.pages.settings import SettingsPage
    from papernest.services.context import remember_library

    assert win.session is not None
    ctx = win.session.ctx
    other = make_sample_library(tmp / "课题二", 5)
    remember_library(other)
    remember_library(tmp / "已删掉的库")
    remember_library(ctx.library.root)
    now = datetime.now()
    for tier, model, p, c in (
        ("extract", "deepseek-v4-flash", 18200, 2100),
        ("extract", "deepseek-v4-flash", 20400, 2500),
        ("summarize", "deepseek-v4-flash", 31000, 4200),
    ):
        ctx.state.usage_add(
            at=now, job_id=None, tier=tier, model=model, prompt_tokens=p, completion_tokens=c
        )
    win.show_page("settings")
    page = win.pages["settings"]
    assert isinstance(page, SettingsPage)

    def show(key: str, name: str, prep: object = None) -> None:
        page.set_section(key)
        wait(900)
        if callable(prep):
            prep()
            wait(900)
        win.grab().save(str(out / f"10c-seg6-{name}.png"))

    show("library", "library")
    cfg = page.panel("config")

    def edit_config() -> None:
        cfg.fields["llm.model_summarize"].set_value("deepseek-v4-flash")
        cfg.fields["ingest.max_upload_mb"].set_value(30)

    show("config", "config", edit_config)
    cfg.discard()
    show("key", "key")
    show("profile", "profile")
    vocab = page.panel("vocab")

    def journals() -> None:
        vocab.request_vocab("journals")

    show("vocab", "vocab", journals)

    def bad_yaml() -> None:
        vocab.editor.setPlainText(vocab.editor.toPlainText() + "\n  - name: [未闭合\n")
        from PySide6.QtGui import QTextCursor

        vocab.editor.moveCursor(QTextCursor.MoveOperation.End)
        vocab.editor.ensureCursorVisible()

    show("vocab", "vocab-error", bad_yaml)
    vocab.discard()
    show("extension", "extension")
    maint = page.panel("maintenance")
    show("maintenance", "maintenance", maint.run_doctor)
    show("usage", "usage")
    dlg = TokenDialog("pn-示例令牌-并非真实-0000000000", 47615, win)
    dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    dlg.show()
    wait(300)
    dlg.grab().save(str(out / "10c-seg6-token.png"))
    dlg.close()
    first = FirstRunDialog("未指定文献库：请用 --library <路径>……")
    first.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    first.show()
    wait(300)
    first.grab().save(str(out / "10c-seg6-first-run.png"))
    first.close()


if __name__ == "__main__":
    raise SystemExit(main())
