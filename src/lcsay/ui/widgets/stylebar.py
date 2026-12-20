"""首页的「风格」胶囊点开的面板：全部风格、新建 / 编辑 / 删除自定义。

面板是页面里的一个子控件而不是系统弹窗：VR 面板画的是主窗口，系统弹窗进不去。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...settings import SERVICE_ENGINES, Settings
from ...styles import (
    CUSTOM_PREFIX,
    DESC_MAX,
    NAME_MAX,
    NO_STYLE,
    STYLE_LABELS,
    TONE_PRESETS,
    clean_desc,
    clean_name,
    clean_tones,
    format_custom,
    format_tones,
    parse_custom,
    parse_tones,
)
from .pills import PillButton

PANEL_WIDTH = 400
COLUMNS = 4


def style_name(style: str) -> str:
    if style.startswith(CUSTOM_PREFIX):
        return style[len(CUSTOM_PREFIX):]
    return tr(STYLE_LABELS.get(style, STYLE_LABELS[NO_STYLE]))


def _button(style: str, current: str, parent: QWidget) -> QPushButton:
    button = QPushButton(style_name(style), parent)
    button.setProperty("kind", "segment")
    button.setProperty("style_id", style)
    button.setCheckable(True)
    button.setChecked(style == current)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _in_menu(widget: QWidget) -> bool:
    node: QWidget | None = widget
    while node is not None:
        if isinstance(node, QMenu):
            return True
        node = node.parentWidget()
    return False


def _clear(layout) -> None:
    while layout.count():
        widget = layout.takeAt(0).widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()


class StylePanel(QFrame):
    """风格面板。改动直接写进 settings，再发 changed 让页面存盘。"""

    changed = Signal()

    def __init__(self, settings: Settings, anchor: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self.settings = settings
        self.anchor = anchor
        self._editing: str | None = None        # 正在改的自定义名称；"" = 新建
        self._menu_open = False                 # 右键菜单开着（或刚收起）：点菜单不算点面板外面
        self.setProperty("role", "popover")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 12, 12, 12)
        column.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self._hint("内置"))
        self.about = self._hint("只改译文的语气，原文照旧；下一句起生效")
        self.about.setWordWrap(True)
        head.addWidget(self.about, 1)
        column.addLayout(head)
        self.builtin_grid = self._grid(column)
        column.addWidget(self._hint("我的风格"))
        self.custom_grid = self._grid(column)

        self.form = QWidget(self)
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 4, 0, 0)
        form.setSpacing(6)
        self.name_edit = QLineEdit(self.form)
        self.name_edit.setMaxLength(NAME_MAX)
        self.name_edit.setPlaceholderText(tr("名称，如：古风"))
        self.desc_edit = QLineEdit(self.form)
        self.desc_edit.setMaxLength(DESC_MAX)
        self.desc_edit.setPlaceholderText(tr("一句话说明，如：用文言腔调翻译"))
        self.desc_edit.returnPressed.connect(self.save)
        save = QPushButton(tr("保存"), self.form)
        save.setProperty("kind", "primary")
        save.clicked.connect(self.save)
        line = QHBoxLayout()
        line.setSpacing(6)
        line.addWidget(self.desc_edit, 1)
        line.addWidget(save)
        self.error = self._hint("")
        form.addWidget(self.name_edit)
        form.addLayout(line)
        # 朗读语气：只在朗读用 Fish 时出现
        self.tones = QWidget(self.form)
        tones = QVBoxLayout(self.tones)
        tones.setContentsMargins(0, 2, 0, 0)
        tones.setSpacing(6)
        tones.addWidget(self._hint("朗读语气（Fish 会按它读出情绪）"))
        self.tone_grid = QGridLayout()
        self.tone_grid.setSpacing(6)
        for index in range(COLUMNS):
            self.tone_grid.setColumnStretch(index, 1)
        self.tone_buttons: dict[str, QPushButton] = {}
        for index, tone in enumerate(TONE_PRESETS):
            button = QPushButton(tr(tone), self.tones)
            button.setProperty("kind", "segment")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.toggled.connect(lambda _on: self._show_tone_preview())
            self.tone_buttons[tone] = button
            self.tone_grid.addWidget(button, index // COLUMNS, index % COLUMNS)
        tones.addLayout(self.tone_grid)
        self.tone_extra = QLineEdit(self.tones)
        self.tone_extra.setPlaceholderText(tr("还想加别的语气？写在这里，用逗号隔开"))
        self.tone_extra.textChanged.connect(lambda _t: self._show_tone_preview())
        tones.addWidget(self.tone_extra)
        self.tone_preview = self._hint("")
        tones.addWidget(self.tone_preview)
        form.addWidget(self.tones)
        form.addWidget(self.error)
        column.addWidget(self.form)
        self.hide()

    def _hint(self, text: str) -> QLabel:
        label = QLabel(tr(text) if text else "", self)
        label.setProperty("role", "hint")
        return label

    def _grid(self, column: QVBoxLayout) -> QGridLayout:
        grid = QGridLayout()
        grid.setSpacing(6)
        for index in range(COLUMNS):
            grid.setColumnStretch(index, 1)
        column.addLayout(grid)
        return grid

    # ---------- 开合 ----------
    def toggle(self) -> None:
        if self.isVisible():
            self.close_panel()
            return
        self._editing = None
        self.rebuild()
        self.show()
        self.raise_()
        self.setFocus()
        app = QApplication.instance()
        assert app is not None
        app.installEventFilter(self)

    def close_panel(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.hide()

    def hideEvent(self, event) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)
        if not self.isHidden():                 # 整页被切走：回来时不该还开着
            self.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """点面板外面就收起（右键菜单开着时不算）。"""
        # 只看左键：按钮不吃右键，右键按下会一层层冒泡给外面的父控件，被当成「点了面板外」
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent)
                and event.button() == Qt.MouseButton.LeftButton
                and isinstance(watched, QWidget) and QApplication.activePopupWidget() is None
                and not self._menu_open and not _in_menu(watched)):
            inside = any(watched is w or w.isAncestorOf(watched) for w in (self, self.anchor))
            if not inside:
                self.close_panel()
        return False

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close_panel()
            return
        super().keyPressEvent(event)

    # ---------- 内容 ----------
    def rebuild(self) -> None:
        current = self.settings.output_style
        _clear(self.builtin_grid)
        _clear(self.custom_grid)
        for index, style in enumerate(STYLE_LABELS):
            self._add(self.builtin_grid, index, style, current)
        names = list(parse_custom(self.settings.custom_styles))
        for index, name in enumerate(names):
            button = self._add(self.custom_grid, index, CUSTOM_PREFIX + name, current)
            button.setToolTip(parse_custom(self.settings.custom_styles)[name]
                              + "\n" + tr("右键可以编辑或删除"))
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, n=name, b=button: self._menu(n, b.mapToGlobal(pos)))
        add = QPushButton("+ " + tr("新建"), self)
        add.setProperty("kind", "segment")
        add.clicked.connect(lambda: self.edit(""))
        self.custom_grid.addWidget(add, len(names) // COLUMNS, len(names) % COLUMNS)
        add.show()
        self.form.setVisible(self._editing is not None)
        self.tones.setVisible(self.settings.tts_engine == "fish")
        self._place()

    def _add(self, grid: QGridLayout, index: int, style: str, current: str) -> QPushButton:
        button = _button(style, current, self)
        button.clicked.connect(lambda _c=False, s=style: self.pick(s))
        grid.addWidget(button, index // COLUMNS, index % COLUMNS)
        button.show()                           # 马上算面板高度，等不到事件循环去显示它
        return button

    def _place(self) -> None:
        """贴着胶囊下面；下面放不下就往上挪，不超出页面。"""
        page = self.parentWidget()
        assert page is not None
        width = min(PANEL_WIDTH, page.width() - 8)
        self.setFixedWidth(width)
        layout = self.layout()
        assert layout is not None
        layout.invalidate()
        layout.activate()
        height = layout.totalSizeHint().height()
        below = self.anchor.mapTo(page, QPoint(0, self.anchor.height() + 4))
        x = max(4, min(below.x(), page.width() - width - 4))
        y = max(4, min(below.y(), page.height() - height - 4))
        self.setGeometry(x, y, width, height)

    # ---------- 动作 ----------
    def pick(self, style: str) -> None:
        self.settings.output_style = style
        self.close_panel()
        self.changed.emit()

    def _menu(self, name: str, where: QPoint) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        menu.addAction(tr("编辑"), lambda: self.edit(name))
        menu.addAction(tr("删除"), lambda: self.delete(name))
        self._menu_open = True
        # 菜单收起后的那一下点击还会到达面板：多留一拍再放开，免得面板被当成「点了外面」收掉
        menu.aboutToHide.connect(lambda: QTimer.singleShot(300, self._menu_closed))
        menu.popup(where)

    def _menu_closed(self) -> None:
        self._menu_open = False

    def edit(self, name: str) -> None:
        """打开表单；name 为空 = 新建。"""
        self._editing = name
        self.name_edit.setText(name)
        self.desc_edit.setText(parse_custom(self.settings.custom_styles).get(name, ""))
        chosen = parse_tones(self.settings.custom_style_tones).get(name, [])
        for tone, button in self.tone_buttons.items():
            button.blockSignals(True)
            button.setChecked(tone in chosen)
            button.blockSignals(False)
        self.tone_extra.blockSignals(True)
        self.tone_extra.setText(", ".join(x for x in chosen if x not in self.tone_buttons))
        self.tone_extra.blockSignals(False)
        self._show_tone_preview()
        self.error.setText("")
        self.error.hide()
        self.rebuild()
        self.show()
        self.raise_()
        self.name_edit.setFocus()

    def _picked_tones(self) -> list[str]:
        picked = [tone for tone, button in self.tone_buttons.items() if button.isChecked()]
        extra = self.tone_extra.text().replace("，", ",").split(",")
        return clean_tones([*picked, *extra])

    def _show_tone_preview(self) -> None:
        tones = self._picked_tones()
        self.tone_preview.setText(
            tr("发给 Fish 的朗读文本：") + "".join(f"[{t}]" for t in tones) + " …" if tones else "")

    def save(self) -> None:
        old = self._editing
        if old is None:
            return
        name, desc = clean_name(self.name_edit.text()), clean_desc(self.desc_edit.text())
        styles = parse_custom(self.settings.custom_styles)
        problem = ""
        if not name or not desc:
            problem = tr("名称和说明都要填")
        elif name != old and name in styles:
            problem = tr("这个名称已经有了")
        if problem:
            self.error.setText(problem)
            self.error.show()
            self._place()
            return
        if old:                                 # 改名保持原来的位置
            styles = {(name if key == old else key): (desc if key == old else value)
                      for key, value in styles.items()}
        else:
            styles[name] = desc
        self.settings.custom_styles = format_custom(styles)
        tones = parse_tones(self.settings.custom_style_tones)
        if self.settings.tts_engine == "fish":      # 没用 Fish 时看不到语气，存着的别清
            tones.pop(old, None)
            tones.pop(name, None)
            picked = self._picked_tones()
            if picked:
                tones[name] = picked
        elif old and old != name and old in tones:
            tones[name] = tones.pop(old)
        self.settings.custom_style_tones = format_tones(tones)
        self._editing = None
        self.pick(CUSTOM_PREFIX + name)

    def delete(self, name: str) -> None:
        styles = parse_custom(self.settings.custom_styles)
        styles.pop(name, None)
        self.settings.custom_styles = format_custom(styles)
        tones = parse_tones(self.settings.custom_style_tones)
        tones.pop(name, None)
        self.settings.custom_style_tones = format_tones(tones)
        gone = CUSTOM_PREFIX + name
        if self.settings.output_style == gone:
            self.settings.output_style = NO_STYLE
        self._editing = None
        self.rebuild()
        self.changed.emit()


def refresh_pill(pill: PillButton, settings: Settings) -> None:
    """按设置刷新胶囊；机器翻译服务不吃提示词：置灰，显示原样（选择仍留着）。"""
    supported = settings.engine not in SERVICE_ENGINES
    pill.set_value(style_name(settings.output_style if supported else NO_STYLE))
    pill.setEnabled(supported)
    # 能用的时候悬停什么也不弹，说明写在面板里；置灰时才说为什么
    pill.setToolTip("" if supported else tr("DeepL 和 Google 翻译不支持输出风格"))
