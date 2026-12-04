"""首页的「风格」一行：几个常用按钮 +「更多」面板（全部风格、新建 / 编辑 / 删除自定义）。

面板是页面里的一个子控件而不是系统弹窗：VR 面板画的是主窗口，系统弹窗进不去。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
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
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...settings import ENGINE_OPENAI, SERVICE_ENGINES, Settings
from ...styles import (
    CUSTOM_PREFIX,
    DESC_MAX,
    NAME_MAX,
    NO_STYLE,
    STYLE_LABELS,
    clean_desc,
    clean_name,
    format_custom,
    parse_custom,
)

#: 常驻在卡片上的几个；第四个位置留给最近用过的另一种
PINNED = (NO_STYLE, "tactful", "catgirl")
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


def _clear(layout) -> None:
    while layout.count():
        widget = layout.takeAt(0).widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()


class StyleBar(QFrame):
    """放不下的按钮直接收进「更多」；当前选中的那个永远看得见。"""

    chosen = Signal(str)
    more_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "segment")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(4)
        self._row = QHBoxLayout()
        self._row.setSpacing(4)
        layout.addLayout(self._row, 1)
        self.more = QPushButton(tr("更多") + " ▾", self)
        self.more.setProperty("kind", "segment")
        self.more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more.clicked.connect(self.more_clicked)
        layout.addWidget(self.more)
        self.buttons: list[QPushButton] = []
        self.current = NO_STYLE
        self.setFixedHeight(36)

    def set_styles(self, current: str, recent: str) -> None:
        self.current = current
        fourth = current if current not in PINNED else recent
        _clear(self._row)
        self.buttons = []
        for style in (*PINNED, fourth):
            button = _button(style, current, self)
            button.clicked.connect(lambda _c=False, s=style: self.chosen.emit(s))
            self._row.addWidget(button, 1)
            self.buttons.append(button)
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        """按宽度决定露出哪几个：先当前的，再从左往右。"""
        room = self.width() - self.more.sizeHint().width() - 6
        order = sorted(self.buttons, key=lambda b: b.property("style_id") != self.current)
        shown: set[int] = set()
        for button in order:
            button.ensurePolished()
            need = button.sizeHint().width() + 4
            if need <= room or not shown:
                room -= need
                shown.add(id(button))
        for button in self.buttons:
            button.setVisible(id(button) in shown)


class StylePanel(QFrame):
    """「更多」展开的面板。改动直接写进 settings，再发 changed 让页面存盘。"""

    changed = Signal()

    def __init__(self, settings: Settings, anchor: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self.settings = settings
        self.anchor = anchor
        self._editing: str | None = None        # 正在改的自定义名称；"" = 新建
        self.setProperty("role", "popover")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        column = QVBoxLayout(self)
        column.setContentsMargins(12, 12, 12, 12)
        column.setSpacing(8)
        column.addWidget(self._hint("内置"))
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
        form.addWidget(self.error)
        column.addWidget(self.form)
        self.note = self._hint("Index-Translate 等翻译模型对自定义风格多半效果有限。")
        self.note.setWordWrap(True)
        column.addWidget(self.note)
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
        if (event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent)
                and isinstance(watched, QWidget) and QApplication.activePopupWidget() is None):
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
        self.note.setVisible(self.settings.engine != ENGINE_OPENAI)
        self._place()

    def _add(self, grid: QGridLayout, index: int, style: str, current: str) -> QPushButton:
        button = _button(style, current, self)
        button.clicked.connect(lambda _c=False, s=style: self.pick(s))
        grid.addWidget(button, index // COLUMNS, index % COLUMNS)
        button.show()                           # 马上算面板高度，等不到事件循环去显示它
        return button

    def _place(self) -> None:
        """贴着风格行下面；下面放不下就往上挪，不超出页面。"""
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
        if style not in PINNED:
            self.settings.style_recent = style
        self.close_panel()
        self.changed.emit()

    def _menu(self, name: str, where: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(tr("编辑"), lambda: self.edit(name))
        menu.addAction(tr("删除"), lambda: self.delete(name))
        menu.popup(where)

    def edit(self, name: str) -> None:
        """打开表单；name 为空 = 新建。"""
        self._editing = name
        self.name_edit.setText(name)
        self.desc_edit.setText(parse_custom(self.settings.custom_styles).get(name, ""))
        self.error.setText("")
        self.error.hide()
        self.rebuild()
        self.name_edit.setFocus()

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
        self._editing = None
        self.pick(CUSTOM_PREFIX + name)

    def delete(self, name: str) -> None:
        styles = parse_custom(self.settings.custom_styles)
        styles.pop(name, None)
        self.settings.custom_styles = format_custom(styles)
        gone = CUSTOM_PREFIX + name
        if self.settings.output_style == gone:
            self.settings.output_style = NO_STYLE
        if self.settings.style_recent == gone:
            self.settings.style_recent = "tsundere"
        self._editing = None
        self.rebuild()
        self.changed.emit()


def refresh_bar(bar: StyleBar, settings: Settings) -> None:
    """按设置刷新那一行；机器翻译服务不吃提示词：置灰，显示原样（选择仍留着）。"""
    supported = settings.engine not in SERVICE_ENGINES
    bar.set_styles(settings.output_style if supported else NO_STYLE, settings.style_recent)
    bar.setEnabled(supported)
    bar.setToolTip(tr("只改译文的语气，原文照旧；下一句起生效") if supported
                   else tr("DeepL 和 Google 翻译不支持输出风格"))
