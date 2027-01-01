"""首页：表格、搜索、单击展开、换语言后记录还在。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from lcsay.i18n import current_language, set_language
from lcsay.settings import ENGINE_DEEPL, Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers
from lcsay.ui.pages import page_index


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh"))
    ensure_controllers(context)
    yield context
    set_language(previous)


ROWS = [
    {"ts": 1.0, "channel": "mic", "src": "今天一起打副本吗", "dst": "ダンジョン行く？",
     "stt_ms": 800, "translate_ms": 600, "chatbox": [{"ok": True}]},
    {"ts": 2.0, "channel": "speaker", "src": "Sure thing", "dst": "好啊"},
    {"ts": 3.0, "channel": "ocr", "src": "Quest\nDone", "dst": "任务完成"},
]


def _home(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    win.show_page(page_index("home"))
    return win, win.current_page


def test_rows_search_and_hint(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    for row in ROWS:
        ctx.bridge.engine_event.emit("published", row)
    assert page.model.rowCount() == 3
    assert page.table_hint.text() == "共 3 条"
    assert page.model.data(page.model.index(2, 2)) == "Quest / Done"   # 换行折成 /
    assert page.model.data(page.model.index(2, 7)) == "—"   # 屏幕文字不走 chatbox（6 列是 TTS）
    page.search.setText("好啊")
    assert page.model.rowCount() == 1
    assert page.search_hint.text() == "匹配 1 条"
    assert page.table_hint.text() == "共 3 条 · 显示 1 条"
    win.allow_close()


def test_bubble_edit_commits_and_reverts(qtbot, ctx):
    calls: list[tuple] = []

    class Engine:
        def begin_bubble_edit(self, text):
            calls.append(("begin", text))

        def update_bubble_edit(self, text):
            calls.append(("update", text))

        def end_bubble_edit(self, text):
            calls.append(("end", text))

        def state(self):
            return {}

    win, page = _home(qtbot, ctx)
    win.show()
    ctx.engine = Engine()
    page.edit_bubble()                              # 还没发过东西：空着直接打
    assert page.bubble.editor.toPlainText() == "" and calls == [("begin", "")]
    page.bubble.editor.cancelled.emit()
    assert page.bubble.view().mode == "idle"
    page.edit_bubble()
    page.bubble.editor.setPlainText("hi")
    page.bubble.editor.committed.emit("hi")
    assert page.bubble.view().text == "hi"
    page.bubble.reset()
    calls.clear()
    page.bubble.show_sent("hello wrold")
    page.edit_bubble()
    page.bubble.editor.setPlainText("hello world")
    page.bubble.editor.committed.emit("hello world")
    assert calls[0] == ("begin", "hello wrold") and calls[-1] == ("end", "hello world")
    assert page.bubble.editor is None and page.bubble.view().text == "hello world"
    page.edit_bubble()
    page.bubble.editor.setPlainText("x" * 200)
    assert len(page.bubble.editor.toPlainText()) == 144
    page.bubble.editor.cancelled.emit()
    assert calls[-1] == ("end", None) and page.bubble.view().text == "hello world"
    ctx.engine = None
    win.allow_close()


def _hover_at(widget, pos):
    """直接发鼠标移动事件：qtbot.mouseMove 靠系统鼠标位置触发，在 CI 上时有时无。"""
    point = QPointF(pos)
    QApplication.sendEvent(widget, QMouseEvent(
        QEvent.Type.MouseMove, point, QPointF(widget.mapToGlobal(pos)), Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))


def test_bubble_click_edits_and_clicking_elsewhere_saves(qtbot, ctx):
    calls: list[tuple] = []

    class Engine:
        def begin_bubble_edit(self, text):
            calls.append(("begin", text))

        def update_bubble_edit(self, text):
            calls.append(("update", text))

        def end_bubble_edit(self, text):
            calls.append(("end", text))

        def state(self):
            return {}

    win, page = _home(qtbot, ctx)
    with qtbot.waitActive(win):                     # 没激活的窗口收不到失焦
        win.show()
    ctx.engine = Engine()
    bubble = page.bubble
    middle = QPoint(bubble.width() // 2, 40)
    bubble.grab()
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=middle)
    assert bubble.editor is not None                # 空气泡点一下就能打字
    bubble.editor.cancelled.emit()
    calls.clear()
    bubble.show_sent("hello wrold")
    bubble.grab()
    _hover_at(bubble, middle)
    assert bubble.cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert bubble.foot_note(bubble.view()).startswith("点击修改 · ")   # 提示贴在气泡下面
    assert not bubble.toolTip()
    _hover_at(bubble, QPoint(2, 2))           # 移出气泡就收起
    assert not bubble.hovering() and bubble.foot_note(bubble.view()) == bubble.view().note
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=middle)
    editor = bubble.editor
    assert editor is not None
    qtbot.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton)
    assert bubble.editor is editor                  # 点在框里照常打字
    editor.setPlainText("hello world")
    qtbot.mouseClick(page.table_hint, Qt.MouseButton.LeftButton)     # 点一行普通文字
    assert bubble.editor is None and bubble.view().text == "hello world"
    assert [c for c in calls if c[0] == "end"] == [("end", "hello world")]
    page.edit_bubble()
    bubble.editor.setPlainText("  ")
    page.search.setFocus()                          # 焦点走了也算；删空就是清空
    assert bubble.editor is None and bubble.view().mode == "idle"
    assert calls[-1] == ("end", "")
    posted: list[str] = []
    ctx.bridge.engine_event.connect(lambda name, _payload: posted.append(name))
    page.clear_button.click()                       # 卡片右上角的橡皮擦
    qtbot.waitUntil(lambda: "clear_chatbox" in posted)
    ctx.engine = None
    win.allow_close()


def test_bubble_grows_while_typing_in_place(qtbot, ctx):
    class Engine:
        def begin_bubble_edit(self, text):
            pass

        def update_bubble_edit(self, text):
            pass

        def end_bubble_edit(self, text):
            pass

        def state(self):
            return {}

    win, page = _home(qtbot, ctx)
    win.show()
    ctx.engine = Engine()
    bubble = page.bubble
    bubble.show_sent("hi")
    bubble.grab()
    sent = bubble._body
    page.edit_bubble()
    editor = bubble.editor
    assert abs(bubble._body.width() - sent.width()) <= 4        # 点开时气泡还是原样
    assert bubble._body.contains(editor.geometry().center())
    # 点在气泡自己的边距上不算点别处
    edge = QPoint(int(bubble._body.left()) + 3, int(bubble._body.center().y()))
    qtbot.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=edge)
    assert bubble.editor is editor
    narrow = bubble._body.width()
    editor.setPlainText("a considerably longer message typed in place")
    assert bubble._body.width() > narrow + 100
    assert editor.width() <= bubble._body.width()
    editor.cancelled.emit()
    ctx.engine = None
    win.allow_close()


def test_double_click_toggles_detail(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    ctx.session.add(ROWS[0])
    win.show()
    cell = page.table.visualRect(page.model.index(0, 2)).center()
    qtbot.mouseClick(page.table.viewport(), Qt.MouseButton.LeftButton, pos=cell)
    assert page.detail is None and page._selected_items() == [page.model.rows[0]]   # 单击只选中
    page._on_row_double_clicked(page.model.index(0, 2))
    assert page.detail.isVisible()
    assert "双击同一行" in page.detail.text.toPlainText()
    page._on_row_double_clicked(page.model.index(0, 3))        # 再双击同一行：收起
    assert page.detail is None and page.model.rowCount() == 1
    page._on_row_double_clicked(page.model.index(0, 2))
    page.detail.close_button.click()
    assert page.detail is None
    win.allow_close()


def test_detail_opens_below_the_clicked_row(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    for row in ROWS:
        ctx.session.add(row)
    win.show()
    page._on_row_double_clicked(page.model.index(1, 2))
    assert page.model.rowCount() == 4 and page.model.item_index(2) is None
    assert page.table.indexWidget(page.model.index(2, 0)) is page.detail
    assert page.table.columnSpan(2, 0) == 8
    assert page.table.rowViewportPosition(2) > page.table.rowViewportPosition(1)
    assert page._selected_items() == [page.model.rows[1]]
    ctx.session.add(dict(ROWS[0]))                      # 展开时又来一条：排在最后
    assert page.model.item_index(4) == 3 and page.table_hint.text() == "共 4 条"
    page._on_row_double_clicked(page.model.index(3, 2))        # 点详情行下面那条（记录下标 2）
    assert page.model.expanded == 2 and page.table.columnSpan(2, 0) == 1
    page.search.setText("好啊")                          # 过滤重建：收起
    assert page.detail is None and page.model.rowCount() == 1
    win.allow_close()


def test_rows_survive_rebuild_and_clear(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    for row in ROWS:
        ctx.session.add(row)
    win.rebuild_pages()
    fresh = win.current_page
    assert fresh is not page
    assert fresh.model.rowCount() == 3
    ctx.session.clear()
    assert fresh.model.rowCount() == 0
    assert ctx.session.items == []
    win.allow_close()


def test_state_drives_pill_and_button(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    page.on_state({"phase": "recording", "recording_s": 2.4, "level": 0.5})
    assert page.pill.text == "录音中 2s"
    assert page.toggle_btn.text() == "结束"
    page.on_state({"phase": "ready", "recording_s": 0.0, "level": 0.0})
    assert page.pill.text == "就绪"
    assert page.toggle_btn.text() == "开始说话"
    win.allow_close()


def test_log_page_tails_file(qtbot, ctx, tmp_path):
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.log import LogPage, log_file

    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"line {i}" for i in range(2500)), encoding="utf-8")
    page = LogPage(ctx, PAGES[page_index("log")])
    qtbot.addWidget(page)
    page.show()
    page.on_shown()
    text = page.text.toPlainText().splitlines()
    assert len(text) == 2000 and text[-1] == "line 2499"
    assert "共 2500 行" in page.hint.text()
    page.hide()
    assert not page.timer.isActive()


def test_log_page_does_not_drag_the_reader_back_down(qtbot, ctx):
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.log import LogPage, log_file

    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"line {i}" for i in range(400)]
    path.write_text("\n".join(lines), encoding="utf-8")
    page = LogPage(ctx, PAGES[page_index("log")])
    qtbot.addWidget(page)
    page.resize(600, 400)
    page.show()
    page.on_shown()
    page.timer.stop()

    def grow(text: str) -> str:
        lines.append(text)
        path.write_text("\n".join(lines), encoding="utf-8")
        page.refresh()
        return page.text.toPlainText().splitlines()[-1]

    bar = page.text.verticalScrollBar()
    assert grow("new 1") == "new 1" and grow("new 2") == "new 2"      # 在底下：一直跟着
    bar.setValue(bar.maximum() // 2)
    at = bar.value()
    assert grow("new 3") == "new 2" and bar.value() == at
    assert "拉到最底下" in page.hint.text()
    bar.setValue(bar.maximum())
    assert grow("new 4") == "new 4"
    page.text.selectAll()
    assert grow("new 5") == "new 4" and page.text.textCursor().hasSelection()


def test_log_page_wraps_long_lines(qtbot, ctx):
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.log import LogPage, log_file

    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("短的一行\n" + "x" * 600 + "\n" + "很长的一句 " * 80, encoding="utf-8")
    page = LogPage(ctx, PAGES[page_index("log")])
    qtbot.addWidget(page)
    page.resize(600, 400)
    page.show()
    page.on_shown()
    qtbot.waitUntil(lambda: page.text.document().lineCount() > 3)   # 三段折成了好几行
    assert page.text.horizontalScrollBar().maximum() == 0
    assert not page.text.horizontalScrollBar().isVisible()


def test_stats_page_renders_summary(qtbot, ctx):
    from types import SimpleNamespace

    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.stats import StatsPage

    summary = dict(sentences=1284, chars_target=5, recording_seconds=3725, active_days=2,
                   avg_stt_ms=800.4, avg_translate_ms=0, guard_rejected=0, sessions=3,
                   recent_days=[("2026-12-01", 3)], by_target={"ja": 3},
                   channels={"mic": {"sentences": 3}}, longest_session=60,
                   chars_per_minute=1.0, best_day="", best_day_sentences=0, retries=0,
                   failed=0, osc_sent=0, clipboard_writes=0, model_loads=0, asr_backend="",
                   first_used="")
    ctx.engine = SimpleNamespace(stats=SimpleNamespace(summary=lambda: summary))
    page = StatsPage(ctx, PAGES[page_index("stats")])
    qtbot.addWidget(page)
    assert page.cards["sentences"].text() == "1,284"
    assert page.cards["recording"].text() == "1 h 02 m"
    assert page.cards["avg_stt"].text() == "800 ms"
    page.grab()                                          # 画一遍不抛异常


def test_language_combos_write_settings(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    changed: list[str] = []
    ctx.settings_changed.connect(changed.append)
    assert page.mic_card.source.findData("auto") == 0          # 两路的源语言都能选「自动」
    assert page.speaker_card.source.findData("auto") == 0
    page.mic_card.target.setCurrentIndex(page.mic_card.target.findData("en"))
    page.speaker_card.source.setCurrentIndex(page.speaker_card.source.findData("ja"))
    assert ctx.settings.target_lang == "en" and ctx.settings.speaker_source_lang == "ja"
    assert changed == ["target_lang", "speaker_source_lang"]
    ctx.settings.source_lang = "ko"                            # 别处改的：保存后首页跟上
    ctx.save_now()
    assert page.mic_card.source.currentData() == "ko"
    translate = win.pages[page_index("translate")]
    assert translate.target_combo.currentData() == "en"
    win.allow_close()


def test_style_pill_writes_and_follows_engine(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    win.show()
    pill, panel = page.style_pill, page.style_panel
    assert pill.isEnabled() and pill.value() == "原样"                  # 默认引擎就能选
    pill.click()
    assert panel.isVisible()
    panel.pick("catgirl")
    assert ctx.settings.output_style == "catgirl" and pill.value() == "猫娘"
    assert not panel.isVisible()
    ctx.settings.apply_engine_preset(ENGINE_DEEPL)
    page._refresh_channels()
    assert not pill.isEnabled() and pill.value() == "原样"
    assert ctx.settings.output_style == "catgirl"                       # 置灰不丢选择
    win.allow_close()


def test_custom_style_add_edit_delete(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    win.show()
    panel = page.style_panel
    page.style_pill.click()
    panel.edit("")
    panel.save()                                                   # 空的存不下
    assert ctx.settings.custom_styles == "" and panel.isVisible()
    panel.name_edit.setText("古风")
    panel.desc_edit.setText("用文言腔调翻译")
    panel.save()
    assert ctx.settings.output_style == "custom:古风" and not panel.isVisible()
    assert page.style_pill.value() == "古风"
    panel.edit("古风")
    panel.name_edit.setText("文言")
    panel.save()
    assert ctx.settings.custom_styles == "文言=用文言腔调翻译"
    panel.delete("文言")
    assert ctx.settings.output_style == "" and ctx.settings.custom_styles == ""
    win.allow_close()


def test_right_click_on_custom_style_keeps_panel_open_and_edits(qtbot, ctx):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMenu, QPushButton

    ctx.settings.custom_styles = "海盗=说话像海盗"
    win, page = _home(qtbot, ctx)
    win.show()
    panel = page.style_panel
    page.style_pill.click()
    button = next(b for b in panel.findChildren(QPushButton)
                  if b.property("style_id") == "custom:海盗")
    QTest.mouseClick(button, Qt.MouseButton.RightButton)         # 右键按下会冒泡给外层父控件
    assert panel.isVisible()
    button.customContextMenuRequested.emit(QPoint(5, 5))
    menu = next(w for w in QApplication.topLevelWidgets() if isinstance(w, QMenu) and w.isVisible())
    menu.actions()[0].trigger()
    menu.close()
    assert panel.isVisible() and panel.form.isVisible() and panel.name_edit.text() == "海盗"
    win.allow_close()


def test_speaker_device_pill_shows_whole_name_and_wraps(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    win.resize(1500, 900)
    win.show()
    combo, row = page.device_combo, page.speaker_card.title_row
    assert combo.value() == "自动"
    long = "扬声器 (Realtek High Definition Audio Device 非常长的名字) [Loopback]"
    combo.addItem(long, long)
    combo.setCurrentIndex(combo.count() - 1)
    assert ctx.settings.speaker_device_name == long
    assert combo.value() == long.replace(" [Loopback]", "")          # 整个名字，不打省略号
    assert row.wrapped and combo.y() >= row.title.height() - 1
    assert combo.height() >= combo.height_for(combo.width())
    assert combo.geometry().right() < row.width()
    combo.setCurrentIndex(0)
    qtbot.waitUntil(lambda: not row.wrapped)
    assert combo.width() == combo.wanted_width()
    assert combo.geometry().right() < row.trailing.x()               # 不和开关叠在一起
    win.allow_close()


def test_device_scan_runs_off_the_ui_thread(qtbot, ctx, monkeypatch):
    import threading

    from PySide6.QtWidgets import QWidget

    from lcsay.ui.widgets import speaker_device

    release, threads = threading.Event(), []

    def slow():
        threads.append(threading.current_thread())
        release.wait(5)
        return "扬声器", ["扬声器 [Loopback]", "CABLE Output"]

    monkeypatch.setattr(speaker_device, "_probe", slow)
    ctx.settings.speaker_device_name = "CABLE Output"
    holder = QWidget()
    qtbot.addWidget(holder)
    combo = speaker_device.speaker_combo(ctx, holder)          # 不等扫描就返回
    scan = speaker_device.device_scan(ctx)
    assert scan.busy and combo.currentData() == "CABLE Output"  # 先照着存的名字显示
    scan.request()                                              # 正在扫：不另起
    release.set()
    qtbot.waitUntil(lambda: not scan.busy)
    assert [combo.itemData(i) for i in range(combo.count())] == [
        "", "扬声器 [Loopback]", "CABLE Output"]
    assert combo.currentData() == "CABLE Output" and scan.default_name == "扬声器"
    assert len(threads) == 1 and threads[0] is not threading.main_thread()
    scan.request()
    scan.request(again=True)                                    # 点了刷新：完了再扫一轮
    qtbot.waitUntil(lambda: not scan.busy and len(threads) == 3)


def test_test_tone_is_audible_but_quiet(qtbot, ctx):
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.widgets.speaker_device import ToneButton

    holder = QWidget()
    qtbot.addWidget(holder)
    played = []

    class Silent:
        device = ""

        def play(self, pcm):
            played.append(float(abs(pcm).max()))
            return True

        def stop(self):
            pass

    ToneButton(ctx, holder, player=Silent()).play()
    assert played and 0.05 < played[0] <= 0.12           # 听得见但不大声


def test_device_combo_can_outlive_or_predecease_the_context(ctx, qtbot, capfd):
    import shiboken6
    from PySide6.QtWidgets import QWidget

    from lcsay.ui.widgets.speaker_device import speaker_combo

    gone = QWidget()
    speaker_combo(ctx, gone)
    shiboken6.delete(gone)                      # 下拉框先走：之后发信号不该找它
    ctx.settings_changed.emit("speaker_device_name")
    kept = QWidget()
    qtbot.addWidget(kept)
    speaker_combo(ctx, kept)
    shiboken6.delete(ctx)                       # 退出时上下文先走
    shiboken6.delete(kept.children()[0])
    assert "Signal source has been deleted" not in capfd.readouterr().err


def test_search_focus_only_on_click(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    win.show()
    win.activateWindow()
    qtbot.waitUntil(win.isActiveWindow)
    assert page.search.focusPolicy() == Qt.FocusPolicy.ClickFocus
    qtbot.mouseClick(page.search, Qt.MouseButton.LeftButton)
    assert page.search.hasFocus()
    qtbot.mouseClick(page, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))     # 点空白处
    assert not page.search.hasFocus()
    page.search.setFocus()
    win.show_page(page_index("about"))
    win.show_page(page_index("home"))
    assert not page.search.hasFocus()
    win.allow_close()


def test_footer_mic_alert_replaces_sent_count_and_opens_interpret(qtbot, ctx):
    from lcsay.ui.main_window import MainWindow

    win = MainWindow(ctx)
    qtbot.addWidget(win)
    watch = ctx.mic_watch
    watch.tail.current = lambda: "Microphone (y)"
    ctx.settings.tts_enabled = True
    watch.check()
    assert not win.mic_alert.isHidden() and win.sent_label.isHidden()
    win.mic_alert.click()
    assert win.stack.currentIndex() == page_index("interpret")
    ctx.settings.tts_enabled = False
    watch.check()
    assert win.mic_alert.isHidden() and not win.sent_label.isHidden()


def test_source_column_widens_for_names(qtbot, ctx):
    from lcsay.ui.pages.home import SOURCE_COLUMN, TTS_COLUMN

    win, page = _home(qtbot, ctx)
    ctx.bridge.engine_event.emit("published", {**ROWS[1], "line": 7})
    narrow = page.table.columnWidth(SOURCE_COLUMN)
    assert page.table.isColumnHidden(TTS_COLUMN)                # 一条朗读都没有
    ctx.bridge.engine_event.emit("speaker_label", {"line": 7, "name": "小雪"})
    assert page.table.columnWidth(SOURCE_COLUMN) > narrow       # 要写人名了，放宽
    # 名字和朗读耗时都是后到的：得补到已经在表格里的那一行上
    ctx.bridge.engine_event.emit("tts_timed", {"line": 7, "ms": 320})
    assert page.model.rows[0] is ctx.session.items[0]
    cells = [page.model.data(page.model.index(0, column)) for column in (SOURCE_COLUMN, TTS_COLUMN)]
    assert cells == ["扬声器 · 小雪", "320 ms"]
    win.allow_close()


def test_timing_columns_yield_to_text_when_narrow():
    from lcsay.ui.pages.home import MT_COLUMN, STT_COLUMN, TTS_COLUMN, columns_to_hide

    widths = {0: 78, 1: 130, 4: 68, 5: 68, 6: 68, 7: 88}
    assert columns_to_hide(1100, widths, has_tts=True) == set()
    assert columns_to_hide(1100, widths, has_tts=False) == {TTS_COLUMN}
    assert columns_to_hide(820, widths, has_tts=True) == {TTS_COLUMN}
    assert columns_to_hide(745, widths, has_tts=True) == {TTS_COLUMN, STT_COLUMN}
    assert columns_to_hide(500, widths, has_tts=True) == {TTS_COLUMN, STT_COLUMN, MT_COLUMN}


def test_empty_table_says_so(qtbot, ctx):
    win, page = _home(qtbot, ctx)
    assert not page.empty_label.isHidden() and "还没有内容" in page.empty_label.text()
    ctx.bridge.engine_event.emit("published", ROWS[0])
    assert page.empty_label.isHidden()
    page.search.setText("对不上的字")
    assert page.empty_label.text() == "没有匹配的句子"
    win.allow_close()


def test_row_menu_copies_and_sends_again(qtbot, ctx, monkeypatch):
    from types import SimpleNamespace

    from lcsay.ui.pages import home

    copied: list[str] = []
    said: list[str] = []
    monkeypatch.setattr(home, "set_clipboard", lambda text: copied.append(text) or True)
    win, page = _home(qtbot, ctx)
    win.show()
    for row in ROWS:
        ctx.bridge.engine_event.emit("published", row)
    ctx.engine = SimpleNamespace(say_text=said.append, state=lambda: {})

    def menu(row):
        return page._row_menu(page.table.visualRect(page.model.index(row, 2)).center())

    def pick(box, label):
        next(a for a in box.actions() if a.text() == label).trigger()
        box.close()

    pick(menu(0), "复制译文")
    pick(menu(0), "复制原文和译文")
    assert copied == [ROWS[0]["dst"], f"{ROWS[0]['src']}\n{ROWS[0]['dst']}"]
    pick(menu(0), "再发一次这句")
    assert said == [ROWS[0]["src"]]
    other = menu(1)                                     # 别人说的话不能替他再发
    assert "再发一次这句" not in [a.text() for a in other.actions()]
    other.close()
    assert page._row_menu(QPoint(5, 5000)) is None      # 点在空白处
    ctx.engine = None
    win.allow_close()


def test_bubble_repaint_leaves_nothing_behind(qtbot):
    """每次重画都新建一份排版；挂在控件名下的话，开一晚上能攒几十万份。"""
    from PySide6.QtCore import QObject

    from lcsay.ui.widgets.chatbox import ChatboxBubble

    bubble = ChatboxBubble("提示")
    qtbot.addWidget(bubble)
    bubble.resize(600, bubble.height())
    bubble.grab()
    before = len(bubble.findChildren(QObject))
    for index in range(20):
        bubble.set_box(f"第 {index} 句")
        bubble.grab()
    assert len(bubble.findChildren(QObject)) == before
