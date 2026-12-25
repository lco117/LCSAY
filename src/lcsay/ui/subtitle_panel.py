"""屏幕字幕的调样式面板：字幕亮着示例句子，改哪项当场看到。

和扬声器页的「调样式」按钮同生同灭（`ctx.speaker_preview`）。平时是一扇置顶小窗；
主窗口投在 VR 里时做成它里面的浮层，否则头显里看不见。
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import subtitle_looks
from ..i18n import tr
from .context import AppContext
from .forms import FormBuilder, hbox
from .pictures import pick_image
from .screens import ScreenKeeper
from .widgets.look_picker import LookPicker

TOP_GAP = 60            # 离屏幕顶多远：字幕在下面，两边不打架


class SubtitlePanel(QFrame):
    def __init__(self, ctx: AppContext, host: QWidget | None = None) -> None:
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowStaysOnTopHint)
        if host is None:
            super().__init__(None, flags)
            ScreenKeeper(self)
        else:
            super().__init__(host)
        self.ctx = ctx
        self._grab: QPoint | None = None
        # 取消要丢弃的是打开面板之后改的所有样式（含拖过的位置），所以先记一份
        self._keys = [f.name for f in dataclasses.fields(ctx.settings)
                      if f.name.startswith("subtitle_")] + [
                          "speaker_show_name", "speaker_show_lang"]
        self._backup = {key: getattr(ctx.settings, key) for key in self._keys}
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)      # 点空白处能把输入框的焦点收走
        self.setProperty("role", "card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 14, 20, 14)
        column.setSpacing(12)

        head = QLabel(tr("字幕样式"), self)
        head.setProperty("role", "h2")
        note = QLabel(tr("拖标题挪开面板；字幕本身也能拖。"), self)
        note.setProperty("role", "hint")
        column.addLayout(hbox(head, 12, note, -1))

        self.looks = LookPicker(lambda: ctx.tokens, self)
        self.looks.picked.connect(self._apply)
        self.looks.show_current(subtitle_looks.current(ctx.settings))
        column.addWidget(self.looks)

        sides = QHBoxLayout()
        sides.setSpacing(28)
        forms = []
        for _ in range(2):
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(8)
            side = QVBoxLayout()
            side.addLayout(grid)
            side.addStretch(1)
            sides.addLayout(side)
            forms.append(FormBuilder(ctx, grid, self))
        column.addLayout(sides)
        self.form, self.look = forms
        self._build_text(self.form)
        self._build_look(self.look)

        for form in forms:                  # 输入框里敲一个数字字幕就跟着变，不等回车
            for widget in form.widgets.values():
                if isinstance(widget, QAbstractSpinBox):
                    widget.setKeyboardTracking(True)
        reset = QPushButton(tr("恢复默认样式"), self)
        reset.setProperty("kind", "ghost")
        reset.clicked.connect(lambda _c=False: self._reset_style())
        cancel = QPushButton(tr("取消"), self)
        cancel.clicked.connect(lambda _c=False: self._cancel())
        done = QPushButton(tr("保存"), self)
        done.setProperty("kind", "primary")
        done.clicked.connect(lambda _c=False: self._save())
        column.addLayout(hbox(reset, -1, cancel, 8, done))
        ctx.settings_changed.connect(self._on_setting)
        self._show_background_rows()
        self._sync_source_switch()

    def _changed(self, key: str):
        return lambda _v: self.ctx.settings_changed.emit(key)

    def _build_text(self, form: FormBuilder) -> None:
        form.spin("subtitle_lines", "同时显示几句", 1, 15, 1,
                  on_change=self._changed("subtitle_lines"))
        form.spin("subtitle_hold_s", "每句停留", 2.0, 60.0, 1.0, unit="秒",
                  on_change=self._changed("subtitle_hold_s"))
        families = [("", tr("默认字体"))] + [(f, f) for f in QFontDatabase.families()]
        form.combo("subtitle_font_family", "字体", families, translate=False, width=180,
                   search=True, on_change=self._changed("subtitle_font_family"))
        form.spin("subtitle_font_size", "字幕字号", 14, 72, 2, unit="px",
                  on_change=self._changed("subtitle_font_size"))
        form.combo("subtitle_align", "对齐", [("center", "居中"), ("left", "靠左")], width=180,
                   on_change=self._changed("subtitle_align"))
        form.spin("subtitle_width", "最宽占屏幕", 25, 95, 5, unit="%",
                  on_change=self._changed("subtitle_width"))
        form.check("subtitle_show_translation", "显示译文（关掉就只显示原文）",
                   on_change=self._changed("subtitle_show_translation"))
        form.check("subtitle_show_source", "同时显示原文",
                   on_change=self._changed("subtitle_show_source"))
        form.check("speaker_show_name", "显示说话人",
                   on_change=self._changed("speaker_show_name"))
        form.check("speaker_show_lang", "说话人前标语言（EN / CN / JP …）",
                   on_change=self._changed("speaker_show_lang"))
        form.check("subtitle_show_time", "显示时间",
                   on_change=self._changed("subtitle_show_time"))
        form.check("subtitle_locked", "锁定位置（鼠标点不到字幕）",
                   on_change=self._changed("subtitle_locked"))

    def _build_look(self, form: FormBuilder) -> None:
        form.check("subtitle_color_by_speaker", "译文用说话人的颜色（没认出人时用下面的译文颜色）",
                   on_change=self._changed("subtitle_color_by_speaker"))
        form.color("subtitle_text_color", "译文颜色",
                   on_change=self._changed("subtitle_text_color"))
        form.color("subtitle_source_color", "原文和时间颜色",
                   on_change=self._changed("subtitle_source_color"))
        form.color("subtitle_outline_color", "描边颜色",
                   on_change=self._changed("subtitle_outline_color"))
        form.spin("subtitle_outline", "描边粗细", 0, 12, 1, unit="px",
                  on_change=self._changed("subtitle_outline"))
        form.combo("subtitle_background", "字幕背景",
                   [("box", "纯色"), ("image", "图片"), ("clear", "不要背景")], width=180,
                   on_change=self._changed("subtitle_background"))

        def rows(build) -> list[QWidget]:
            start = form.grid.count()
            build()
            return form.widgets_since(start)

        self._color_rows = rows(lambda: form.color(
            "subtitle_bg_color", "背景颜色", on_change=self._changed("subtitle_bg_color")))

        def image_row() -> None:
            self.image_name = QLabel("", self)
            choose = QPushButton(tr("选择图片…"), self)
            choose.setProperty("desktopOnly", True)     # 弹系统对话框
            choose.clicked.connect(lambda _c=False: self._choose_image())
            holder = QWidget(self)
            row = hbox(choose, self.image_name, -1)
            row.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(row)
            form.add_row("字幕背景图片", holder)

        self._image_rows = rows(image_row)

        def back() -> None:
            form.transparency("subtitle_bg_opacity", "背景透明度",
                              on_change=self._changed("subtitle_bg_opacity"))
            form.spin("subtitle_radius", "背景圆角", 0, 40, 2, unit="px",
                      on_change=self._changed("subtitle_radius"))

        self._back_rows = rows(back)
        for key in ("subtitle_text_color", "subtitle_source_color", "subtitle_outline_color",
                    "subtitle_bg_color"):
            form.widgets[key].setProperty("desktopOnly", True)

    def _show_background_rows(self) -> None:
        s = self.ctx.settings
        kind = s.subtitle_background
        for widgets, show in ((self._color_rows, kind == "box"),
                              (self._image_rows, kind == "image"),
                              (self._back_rows, kind != "clear")):
            for widget in widgets:
                widget.setVisible(show)
        path = s.subtitle_image
        name = Path(path).name if path else tr("还没选")
        self.image_name.setText(name if len(name) <= 18 else name[:17] + "…")
        self.image_name.setToolTip(path)
        self.adjustSize()

    def _sync_source_switch(self) -> None:
        """不显示译文时原文一定显示，「同时显示原文」没得选。"""
        self.form.widgets["subtitle_show_source"].setEnabled(
            self.ctx.settings.subtitle_show_translation)

    def _on_setting(self, key: str) -> None:
        if key == "subtitle_show_translation":
            self._sync_source_switch()
        if key in ("subtitle_background", "subtitle_image"):
            self._show_background_rows()
        if key in subtitle_looks.LOOK_KEYS:
            self.looks.show_current(subtitle_looks.current(self.ctx.settings))

    def _choose_image(self) -> None:
        path = pick_image(self.ctx, self, self.ctx.settings.subtitle_image)
        if path:
            self.ctx.settings.subtitle_image = path
            self.ctx.schedule_save()
            self.ctx.settings_changed.emit("subtitle_image")

    def _apply(self, values: dict) -> None:
        """把这些设置写回去，哪项变了就通知字幕当场跟着变，表单里的控件也跟着刷新。"""
        s = self.ctx.settings
        changed = [key for key, value in values.items() if getattr(s, key) != value]
        for key in changed:
            setattr(s, key, values[key])
        for form in (self.form, self.look):
            form.reload()
        self._show_background_rows()
        self.ctx.schedule_save()
        for key in changed:
            self.ctx.settings_changed.emit(key)
        # 点的就是正在用的那套：什么都没变，但按钮已经被点得弹起来了
        self.looks.show_current(subtitle_looks.current(s))

    def _reset_style(self) -> None:
        """恢复默认样式（位置也回到默认的屏幕中间偏下）；还没点保存，取消仍能退回打开时的样子。"""
        fresh = type(self.ctx.settings)()
        self._apply({key: getattr(fresh, key) for key in self._keys})

    def _cancel(self) -> None:
        """丢掉打开面板之后改的一切。"""
        self._apply(self._backup)
        self.ctx.set_speaker_preview(False)

    def _save(self) -> None:
        self.ctx.save_now()
        self.ctx.set_speaker_preview(False)

    # ---------- 摆放与拖动 ----------
    def open(self) -> None:
        self.adjustSize()
        host = self.parentWidget()
        if host is None:
            screen = QGuiApplication.primaryScreen()
            area = screen.availableGeometry()
            self.move(area.center().x() - self.width() // 2, area.top() + TOP_GAP)
        else:
            self.move((host.width() - self.width()) // 2, TOP_GAP)
        self.show()
        self.raise_()

    def mousePressEvent(self, event) -> None:
        focused = self.focusWidget()
        if focused is not None:         # 点到面板里别处（包括空白）：输入框失焦，数值生效
            focused.clearFocus()
        self.setFocus()
        if event.button() == Qt.MouseButton.LeftButton:
            self._grab = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event) -> None:
        if self._grab is not None:
            self.move(event.globalPosition().toPoint() - self._grab)

    def mouseReleaseEvent(self, _event) -> None:
        self._grab = None

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)
