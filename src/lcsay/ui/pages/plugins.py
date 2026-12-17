"""插件页：「已安装」和「官方插件」两张卡片，里面是一行一个插件的列表（样式同会话历史的列表），
点一行进详情看状态、改配置。

列表只放每个插件一行：名字、版本、一句简介、启用开关；官方库里还没装的那几个是「安装」按钮。
点一行（不是开关或按钮）整页切到那个插件的详情：横排的连接 / 检测状态、配置项；
左上角「返回」回到列表。进到这一页会自动去官方插件库抓最新清单，点安装才下载。
"""

from __future__ import annotations

import re
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...palette import ACCENTS
from ...plugin_store import Entry, Store, StoreError, status
from ...plugins import Manifest
from ...update import Updater
from .. import icons
from ..context import AppContext
from ..forms import Card
from ..history.common import ClickFrame, icon_button
from ..theme import current_tokens
from ..widgets.controls import Combo, HelpDot, ToggleSwitch
from ..widgets.segment_row import SegmentRow
from . import Page, PageSpec

#: 官方库连不上时也要认得出的官方插件 id（不然它们会掉进「非官方」）
OFFICIAL_IDS = frozenset({"songrequest"})

HELP = ("插件是别人写好的小功能，比如点歌。只会加载打开了开关的插件，它们和本软件有一样的权限，"
        "来路不明的不要打开。官方插件进入本页时自动查新，点「安装」才下载，下载的包会校验签名。")


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif item is not None and item.layout() is not None:
            _clear(item.layout())


class PluginsPage(Page):
    catalog_ready = Signal(object, str)         # (清单, 出错原因)：从后台线程回到界面
    install_done = Signal(str, str)             # (插件 id, 出错原因；空 = 成功)
    status_ready = Signal(str, object)          # (插件 id, 自查结果行)
    action_done = Signal(str, str)              # (插件 id, 操作的结果文字)

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._catalog: list[Entry] | None = None
        self._catalog_error = ""
        self._fetching = False
        self._installing: set[str] = set()
        self._status_boxes: dict[str, QWidget] = {}
        self._action_cards: dict[str, QWidget] = {}
        self._checking: set[str] = set()
        self._icons: dict[QToolButton, str] = {}
        self.current = ""                       # 正在看详情的插件 id；空 = 列表
        self.catalog_ready.connect(self._on_catalog)
        self.install_done.connect(self._on_installed)
        self.status_ready.connect(self._on_status)

        # ---- 列表视图 ----
        self.list_view = QWidget(self)
        column = QVBoxLayout(self.list_view)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(14)
        top = QHBoxLayout()
        top.setSpacing(6)
        title = QLabel(tr("插件"), self.list_view)
        title.setProperty("role", "h1")
        top.addWidget(title)
        top.addWidget(HelpDot(HELP, self.list_view))
        top.addStretch(1)
        self.tool_buttons: dict[str, QToolButton] = {}
        for name, icon_name, tip, slot in (
                ("folder", "folder", "打开插件文件夹", self._open_folder),
                ("rescan", "search", "重新扫描", self.rebuild),
                ("refresh", "refresh", "刷新官方插件", self.refresh_catalog)):
            button = QToolButton(self.list_view)
            button.setToolTip(tr(tip))
            button.setAutoRaise(True)
            button.setFixedSize(32, 32)
            button.clicked.connect(lambda _c=False, f=slot: f())
            top.addWidget(button)
            self.tool_buttons[name] = button
            self._icons[button] = icon_name
        self.views: dict[str, QToolButton] = {}
        seg = QFrame(self.list_view)                # 横条 / 网格：和会话历史页同一种分段图标
        seg.setProperty("role", "seg")
        seg_row = QHBoxLayout(seg)
        seg_row.setContentsMargins(0, 0, 0, 0)
        seg_row.setSpacing(0)
        for key, icon_name, text in (("rows", "rows", "横条"), ("cards", "grid", "网格")):
            view_btn = QToolButton(seg)
            view_btn.setProperty("seg", True)
            view_btn.setCheckable(True)
            view_btn.setAutoExclusive(True)
            view_btn.setFixedSize(30, 28)
            view_btn.setToolTip(tr(text))
            view_btn.setAccessibleName(tr(text))
            view_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            view_btn.setChecked(ctx.settings.plugins_view == key)
            view_btn.setProperty("icon_name", icon_name)
            view_btn.clicked.connect(lambda _c=False, k=key: self.set_view(k))
            seg_row.addWidget(view_btn)
            self.views[key] = view_btn
        top.addWidget(seg)
        column.addLayout(top)
        self.official = Card("官方插件", parent=self.list_view)
        self.net_note = QLabel("", self.official)
        self.net_note.setProperty("role", "hint")
        self.net_note.setWordWrap(True)
        self.official.column.addWidget(self.net_note)
        self.official_rows = QVBoxLayout()
        self.official_rows.setSpacing(8)
        self.official.column.addLayout(self.official_rows)
        column.addWidget(self.official)
        self.other = Card("非官方插件", parent=self.list_view)
        self.other_rows = QVBoxLayout()
        self.other_rows.setSpacing(8)
        self.other.column.addLayout(self.other_rows)
        warn = QLabel(tr("非官方插件没有签名可验，代码会以和本软件一样的权限运行。只装你信得过的来源；装好后是关着的，要在详情里自己打开。"), self.other)  # noqa: E501
        warn.setProperty("role", "hint")
        warn.setWordWrap(True)
        self.other.column.addWidget(warn)
        link = QHBoxLayout()
        self.url_edit = QLineEdit(self.other)
        self.url_edit.setPlaceholderText(tr("粘贴插件 zip 的 https 链接"))
        self.url_edit.returnPressed.connect(self._install_url)
        self.url_button = QPushButton(tr("从链接安装"), self.other)
        self.url_button.clicked.connect(self._install_url)
        link.addWidget(self.url_edit, 1)
        link.addWidget(self.url_button)
        self.other.column.addLayout(link)
        column.addWidget(self.other)
        ctx.theme_changed.connect(self._on_theme)
        self._on_theme(ctx.tokens)

        # ---- 详情视图 ----
        self.detail_view = QWidget(self)
        self.detail = QVBoxLayout(self.detail_view)
        self.detail.setContentsMargins(0, 0, 0, 0)
        self.detail.setSpacing(14)
        self.detail_view.hide()

        self.body.addWidget(self.list_view)
        self.body.addWidget(self.detail_view)
        self.body.addStretch(1)
        self.rebuild()

    def _on_theme(self, tokens) -> None:
        for button, name in self._icons.items():
            button.setIcon(icons.icon(name, tokens.dim, 18))
        for view_btn in self.views.values():
            color = tokens.accent if view_btn.isChecked() else tokens.dim
            view_btn.setIcon(icons.icon(str(view_btn.property("icon_name")), color, 16, 1.8))

    def set_view(self, view: str) -> None:
        """横条 / 网格，记住选的哪个。"""
        for key, view_btn in self.views.items():
            view_btn.setChecked(key == view)
        self._on_theme(current_tokens())
        if self.ctx.settings.plugins_view != view:
            self.ctx.settings.plugins_view = view
            self.ctx.schedule_save()
            self._render_list()

    # ---------- 基础 ----------
    def _host(self):
        engine = self.ctx.engine
        return engine.plugins if engine is not None else None

    def _store(self) -> Store | None:
        host = self._host()
        if host is None:
            return None
        return Store(host.root(), updater=Updater(lambda: self.ctx.settings))

    def _open_folder(self) -> None:
        host = self._host()
        if host is None:
            return
        root = host.root()
        root.mkdir(parents=True, exist_ok=True)
        self.ctx.open_path(root)

    def on_shown(self) -> None:
        self.rebuild()
        self.refresh_catalog()

    def _enabled(self) -> set[str]:
        return {x.strip() for x in self.ctx.settings.plugins_enabled.split(",") if x.strip()}

    def _toggle(self, pid: str, on: bool) -> None:
        ids = self._enabled()
        (ids.add if on else ids.discard)(pid)
        self.ctx.settings.plugins_enabled = ",".join(sorted(ids))
        self.ctx.save_now()
        host = self._host()
        if host is not None:
            host.load_enabled()
        self.rebuild()                          # 载入后状态才查得到

    # ---------- 列表 ----------
    def rebuild(self) -> None:
        """按现在的情况重画：在看详情就重画详情，否则重画列表。"""
        if self.current:
            self.open_detail(self.current)
            return
        self._render_list()

    def _installed(self) -> dict[str, Manifest]:
        host = self._host()
        return {m.id: m for m in (host.discover() if host is not None else [])}

    def _render_list(self) -> None:
        self.detail_view.hide()
        self.list_view.show()
        _clear(self.other_rows)
        _clear(self.official_rows)
        if self._catalog_error and not self._catalog:
            self.net_note.setText(tr("连不上官方插件库：{err}", err=self._catalog_error[:120]))
        elif self._fetching and self._catalog is None:
            self.net_note.setText(tr("正在获取最新插件…"))
        else:
            self.net_note.setText("")
        self.net_note.setVisible(bool(self.net_note.text()))
        installed = self._installed()
        versions = {pid: m.version for pid, m in installed.items()}
        entries = {e.id: e for e in self._catalog or []}
        official = set(entries) | OFFICIAL_IDS
        shown: list[tuple[str, str]] = []                 # (名字, id)，官方的按名字排
        for pid in official:
            if pid in installed or pid in entries:
                source = installed.get(pid) or entries[pid]
                shown.append((source.name, pid))
        made: list[QWidget] = []
        for _name, pid in sorted(shown):
            manifest, entry = installed.get(pid), entries.get(pid)
            source = manifest or entry
            assert source is not None
            made.append(self._make(pid, source.name, source.version,
                                   source.description, manifest, entry, versions))
        self._put(self.official_rows, made)
        if not shown and not self.net_note.text():
            hint = QLabel(tr("官方插件库里暂时没有可装的插件。"), self.official)
            hint.setProperty("role", "hint")
            self.official_rows.addWidget(hint)
        others = [m for pid, m in installed.items() if pid not in official]
        self._put(self.other_rows, [
            self._make(m.id, m.name, m.version, m.description, m, None, versions)
            for m in sorted(others, key=lambda m: m.name)])
        if not others:
            hint = QLabel(tr("还没有非官方插件。"), self.other)
            hint.setProperty("role", "hint")
            self.other_rows.addWidget(hint)

    def _badge(self, pid: str, name: str, size: int, parent: QWidget) -> QLabel:
        """插件的图标块：名字的第一个字，底色按 id 固定挑一个强调色。"""
        colors = [c for c, _n in ACCENTS if c] or ["#4da3ff"]
        color = colors[sum(map(ord, pid)) % len(colors)]
        badge = QLabel((name.strip()[:1] or "?").upper(), parent)
        badge.setFixedSize(size, size)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(f"background:{color};color:#08121b;font-weight:700;"
                            f"font-size:{size * 2 // 5}px;border-radius:{size // 3}px;")
        return badge

    def _pill(self, manifest: Manifest | None, entry: Entry | None, state: str,
              parent: QWidget) -> QLabel:
        if manifest is None:
            text, key = tr("未安装"), ""
        elif state == "update":
            text, key = tr("有新版本"), "up"
        elif manifest.enabled and not manifest.error:
            text, key = tr("已启用"), "on"
        else:
            text, key = tr("未启用"), ""
        pill = QLabel(text, parent)
        pill.setProperty("role", "plugpill")
        pill.setProperty("state", key)
        return pill

    def _actions(self, pid: str, manifest: Manifest | None, entry: Entry | None,
                 versions: dict[str, str], parent: QWidget) -> list[QWidget]:
        """安装 / 更新按钮、不能用的提示、启用开关。"""
        out: list[QWidget] = []
        state = status(entry, versions) if entry is not None else "current"
        if manifest is not None and manifest.error:
            bad = QLabel(tr("不能用"), parent)
            bad.setProperty("role", "hint")
            out.append(bad)
        if entry is not None and state != "current":
            out.append(self._install_button(entry, state, parent))
        if manifest is not None and not manifest.error:
            switch = ToggleSwitch("", parent)
            switch.setChecked(manifest.enabled)
            switch.toggled.connect(lambda on, p=pid: self._toggle(p, on))
            out.append(switch)
        return out

    def _row(self, pid: str, name: str, version: str, description: str,
             manifest: Manifest | None, entry: Entry | None, versions: dict[str, str]) -> QWidget:
        """横条：点它（不是开关或按钮）进详情。"""
        row = ClickFrame("plug", self.list_view)
        row.setObjectName("PluginRow_" + pid)
        row.clicked.connect(lambda p=pid: self.open_detail(p))
        line = QHBoxLayout(row)
        line.setContentsMargins(14, 12, 16, 12)
        line.setSpacing(14)
        line.addWidget(self._badge(pid, name, 40, row), 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(f"<b>{name}</b>", row)
        ver = QLabel(version, row)
        ver.setProperty("role", "dim")
        head.addWidget(title)
        head.addWidget(ver)
        head.addStretch(1)
        text.addLayout(head)
        if description:
            desc = QLabel(description, row)
            desc.setProperty("role", "hint")
            desc.setWordWrap(True)
            text.addWidget(desc)
        line.addLayout(text, 1)
        for widget in self._actions(pid, manifest, entry, versions, row):
            line.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        arrow = QLabel("›", row)
        arrow.setProperty("role", "dim")
        line.addWidget(arrow)
        return row

    def _card(self, pid: str, name: str, version: str, description: str,
              manifest: Manifest | None, entry: Entry | None, versions: dict[str, str]) -> QWidget:
        """网格里的一张卡：图标和状态在上，说明居中，操作在底部。"""
        card = ClickFrame("plugcard", self.list_view)
        card.setObjectName("PluginRow_" + pid)
        card.clicked.connect(lambda p=pid: self.open_detail(p))
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 16, 16, 14)
        column.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(self._badge(pid, name, 44, card), 0, Qt.AlignmentFlag.AlignTop)
        top.addStretch(1)
        state = status(entry, versions) if entry is not None else "current"
        top.addWidget(self._pill(manifest, entry, state, card), 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(top)
        title = QLabel(f"<b>{name}</b>  <span style='font-size:12px'>{version}</span>", card)
        column.addWidget(title)
        desc = QLabel(description or "", card)
        desc.setProperty("role", "hint")
        desc.setWordWrap(True)
        column.addWidget(desc, 1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        for widget in self._actions(pid, manifest, entry, versions, card):
            bottom.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(bottom)
        return card

    def _put(self, rows: QVBoxLayout, widgets: list[QWidget]) -> None:
        """把一组行/卡摆进去：横条一条一行，网格两列。"""
        if self.ctx.settings.plugins_view != "cards":
            for widget in widgets:
                rows.addWidget(widget)
            return
        grid = QGridLayout()
        grid.setSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        for index, widget in enumerate(widgets):
            grid.addWidget(widget, index // 2, index % 2)
        rows.addLayout(grid)

    def _make(self, *args) -> QWidget:
        return (self._card if self.ctx.settings.plugins_view == "cards" else self._row)(*args)

    def _install_button(self, entry: Entry, state: str, parent: QWidget) -> QPushButton:
        if entry.id in self._installing:
            caption = tr("正在安装…")
        elif state == "update":
            caption = tr("更新到 {v}", v=entry.version)
        else:
            caption = tr("安装")
        button = QPushButton(caption, parent)
        button.setObjectName("OfficialInstall_" + entry.id)
        button.setMinimumWidth(100)
        button.setEnabled(entry.id not in self._installing)
        button.clicked.connect(lambda _c=False, e=entry: self._install(e))
        return button

    # ---------- 详情 ----------
    def open_detail(self, pid: str) -> None:
        self.current = pid
        self._status_boxes.pop(pid, None)
        self._action_cards.pop(pid, None)
        _clear(self.detail)
        host = self._host()
        manifest = self._installed().get(pid)
        entry = next((e for e in self._catalog or [] if e.id == pid), None)
        if manifest is None and entry is None:       # 被删掉了：回列表
            self.back()
            return
        source = manifest or entry
        assert source is not None
        name, version, description = source.name, source.version, source.description
        back = icon_button("back", tr("返回插件列表"), self.detail_view)   # 同「记录设置」的返回
        back.setObjectName("PluginBack")
        back.clicked.connect(self.back)
        top = QHBoxLayout()
        top.addWidget(back)
        title = QLabel(f"{name}  <span style='font-size:13px'>{version}</span>", self.detail_view)
        title.setProperty("role", "h1")
        top.addWidget(title)
        top.addStretch(1)
        self.detail.addLayout(top)
        if description:
            desc = QLabel(description, self.detail_view)
            desc.setProperty("role", "hint")
            desc.setWordWrap(True)
            self.detail.addWidget(desc)
        versions = {p: m.version for p, m in self._installed().items()}
        if entry is not None and status(entry, versions) != "current":
            bar = QHBoxLayout()
            state = status(entry, versions)
            if state == "update":
                note = QLabel(tr("官方库里有新版本 {v}", v=entry.version), self.detail_view)
                note.setProperty("role", "hint")
                bar.addWidget(note)
            bar.addWidget(self._install_button(entry, state, self.detail_view))
            bar.addStretch(1)
            self.detail.addLayout(bar)
        if manifest is not None and host is not None:
            self._detail_installed(manifest, host)
        self.list_view.hide()
        self.detail_view.show()

    def back(self) -> None:
        self.current = ""
        self._render_list()

    def _detail_installed(self, m: Manifest, host) -> None:
        if m.error:
            note = QLabel(tr("不能用：{e}", e=m.error), self.detail_view)
            note.setProperty("role", "hint")
            note.setWordWrap(True)
            self.detail.addWidget(note)
            return
        switch = ToggleSwitch(tr("启用"), self.detail_view)
        switch.setChecked(m.enabled)
        switch.toggled.connect(lambda on, pid=m.id: self._toggle(pid, on))
        head_row = QHBoxLayout()                  # 左边「启用」，右边放 ui=header 的那个选项
        head_row.addWidget(switch)
        head_row.addStretch(1)
        self.detail.addLayout(head_row)
        if m.enabled and not m.loaded:
            note = QLabel(tr("已启用，但还没载入（点「重新扫描」，或开始录音后会载入）"),
                          self.detail_view)
            note.setProperty("role", "hint")
            self.detail.addWidget(note)
        page = QVBoxLayout()                      # 「概览」：状态、操作、配置都在这一页
        page.setSpacing(14)
        if host.has_status(m.id):
            page.addWidget(self._status_box(m.id, self.detail_view))
            self.check_status(m.id)
        action = self._action_card(m.id, host) if host.action_title(m.id) else None
        if action is not None:
            page.addWidget(action)
        card = Card("配置", "", parent=self.detail_view)
        shown: list[tuple[QWidget, QWidget, dict]] = []
        defaults = {str(f["key"]): f.get("default", "") for f in m.settings}

        def refresh(kind: str = "") -> None:
            """改了配置后：按 show_if 显示/隐藏配置项，操作卡片和（改了下拉时）状态跟着更新。"""
            values = host.read_config(m.id)
            flags = host.flags(m.id)
            for label, widget, cond in shown:
                on = all((flags.get(k[1:], False) if k.startswith("@")
                          else values.get(k, defaults.get(k))) == want
                         for k, want in cond.items())
                label.setVisible(on)
                widget.setVisible(on)
            card.setVisible(any(w.isVisibleTo(card) for _l, w, _c in shown) or not m.settings)
            if action is not None:
                action.refill()                   # type: ignore[attr-defined]
            if kind == "choice":
                self.check_status(m.id)

        values = host.read_config(m.id)
        if not m.settings:
            hint = QLabel(tr("这个插件没有可调的配置"), card)
            hint.setProperty("role", "hint")
            card.grid.addWidget(hint, 0, 0, 1, 2)
        row = 0
        for field in m.settings:
            if field.get("ui") == "header" and field.get("type") == "choice":
                head_row.addWidget(self._header_choice(m.id, host, field, values, refresh))
                continue
            label, widget = self._add_field(card, row, m.id, host, field, values, refresh)
            row += 1
            cond = field.get("show_if")
            shown.append((label, widget, cond if isinstance(cond, dict) else {}))
        refresh()
        page.addWidget(card)
        if host.list_title(m.id):
            self._with_nav(host, m.id, page)
        else:
            self.detail.addLayout(page)

    def _header_choice(self, pid: str, host, field: dict, values: dict, changed) -> QWidget:
        """ui=header 的选项：在「启用」旁边用一排互斥按钮切换，不进配置卡片。"""
        key = str(field["key"])
        seg = SegmentRow([(str(v), tr(str(t))) for v, t in field.get("choices") or []],
                         self.detail_view)
        seg.setObjectName("PluginHeader_" + key)
        current = str(values.get(key, field.get("default", "")))
        if current in seg.buttons:
            seg.select(current)

        def pick(value: str) -> None:
            host.write_config(pid, {key: value})
            changed("choice")

        seg.picked.connect(pick)
        return seg

    def _with_nav(self, host, pid: str, overview: QVBoxLayout) -> None:
        """左边一列小导航：概览（状态、配置）和插件的列表（如点歌队列）。"""
        pages = QStackedWidget(self.detail_view)
        first = QWidget(pages)
        first.setLayout(overview)
        second = QWidget(pages)
        column = QVBoxLayout(second)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self._list_card(pid, host))
        column.addStretch(1)
        pages.addWidget(first)
        pages.addWidget(second)
        nav = QVBoxLayout()
        nav.setSpacing(4)
        buttons: list[QPushButton] = []

        def pick(index: int) -> None:
            pages.setCurrentIndex(index)
            for i, button in enumerate(buttons):
                button.setProperty("active", i == index)
                button.style().unpolish(button)
                button.style().polish(button)

        for index, text in enumerate((tr("概览"), host.list_title(pid))):
            button = QPushButton(text, self.detail_view)
            button.setObjectName("PluginNavTab")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _c=False, i=index: pick(i))
            buttons.append(button)
            nav.addWidget(button)
        nav.addStretch(1)
        side = QWidget(self.detail_view)
        side.setFixedWidth(150)
        side.setLayout(nav)
        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(side, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(pages, 1)
        self.detail.addLayout(row)
        pick(0)

    def _add_field(self, card: Card, row: int, pid: str, host, field: dict, values: dict,
                   changed=None) -> tuple[QWidget, QWidget]:
        """加一行配置；改完（已写盘）调用 changed(类型)，返回 (标签, 控件) 给 show_if 用。"""
        after = changed or (lambda _kind="": None)
        key = str(field["key"])
        label = QLabel(tr(str(field.get("label") or key)), card)
        widget: QWidget
        kind = str(field.get("type") or "text")
        current = values.get(key, field.get("default", ""))
        if kind == "choice":
            widget = Combo(card)
            for value, text in field.get("choices") or []:
                widget.addItem(tr(str(text)), value)
            widget.setCurrentIndex(max(0, widget.findData(current)))
            def pick(_i, w=widget):
                host.write_config(pid, {key: w.currentData()})
                after("choice")
            widget.currentIndexChanged.connect(pick)
        elif kind == "bool":
            widget = ToggleSwitch("", card)
            widget.setChecked(bool(current))
            def flip(on):
                host.write_config(pid, {key: bool(on)})
                after("bool")
            widget.toggled.connect(flip)
        else:
            widget = QLineEdit(card)
            widget.setText(", ".join(current) if isinstance(current, list) else str(current))
            as_list = kind == "list"

            def save(w=widget, as_list=as_list):
                text = w.text().strip()
                host.write_config(pid, {key: [x.strip() for x in re.split(r"[,，、;；\n]", text)
                                              if x.strip()] if as_list else text})
                after("text")
            widget.editingFinished.connect(save)
        card.grid.addWidget(label, row, 0)
        card.grid.addWidget(widget, row, 1)
        return label, widget

    # ---------- 连接 / 检测状态（横排） ----------
    def _list_card(self, pid: str, host) -> QWidget:
        """插件的列表卡片（如点歌队列）：每行右边一个删除，隔两秒自己刷新。"""
        card = Card(host.list_title(pid), parent=self.detail_view)
        body = QVBoxLayout()
        body.setSpacing(4)
        card.column.addLayout(body)
        shown: list = [None]

        def fill() -> None:
            rows = host.list_items(pid)
            if rows == shown[0]:
                return
            shown[0] = rows
            _clear(body)
            if not rows:
                empty = QLabel(tr("现在是空的"), card)
                empty.setProperty("role", "hint")
                body.addWidget(empty)
            for number, row in enumerate(rows, 1):
                line = QHBoxLayout()
                text = QLabel(f"{number}. {row['text']}", card)
                text.setWordWrap(True)
                line.addWidget(text, 1)
                drop = icon_button("close", tr("删除这一项"), card)
                drop.clicked.connect(lambda _c=False, i=row["id"]: remove(i))
                line.addWidget(drop)
                body.addLayout(line)

        def remove(row_id: str) -> None:
            host.list_remove(pid, row_id)
            shown[0] = None
            fill()

        fill()
        timer = QTimer(card)
        timer.setInterval(2000)
        timer.timeout.connect(fill)
        timer.start()
        return card

    def _action_card(self, pid: str, host) -> QWidget:
        """插件的操作卡片：每行一段说明加一个按钮；点了（可能先确认）后台执行，结果显示在下面。"""
        card = Card(host.action_title(pid), parent=self.detail_view)
        body = QVBoxLayout()
        body.setSpacing(8)
        card.column.addLayout(body)
        result = QLabel("", card)
        result.setWordWrap(True)
        result.setProperty("role", "hint")
        card.column.addWidget(result)
        buttons: list[QPushButton] = []

        def fill() -> None:
            _clear(body)
            buttons.clear()
            rows = host.action_items(pid)
            card.setVisible(bool(rows) or bool(result.text()))
            for row in rows:
                line = QHBoxLayout()
                text = QLabel(row["text"], card)
                text.setWordWrap(True)
                line.addWidget(text, 1)
                button = QPushButton(tr(row["label"]), card)
                button.clicked.connect(lambda _c=False, r=row: click(r))
                line.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
                buttons.append(button)
                body.addLayout(line)

        def click(row: dict) -> None:
            choice = ""
            if row["confirm"]:
                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Question)
                box.setWindowTitle(tr(row["label"]))
                box.setText(tr(row["confirm"]))
                picked: dict[object, str] = {}
                for value, label in row["choices"] or [("", "确定")]:
                    picked[box.addButton(tr(label), QMessageBox.ButtonRole.AcceptRole)] = value
                cancel = box.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
                box.setDefaultButton(cancel)
                box.exec()
                if box.clickedButton() not in picked:
                    return
                choice = picked[box.clickedButton()]
            for b in buttons:
                b.setEnabled(False)
            result.setText(tr("处理中，请稍等…"))

            def work() -> None:
                self.action_done.emit(pid, host.action_run(pid, row["id"], choice))

            threading.Thread(target=work, name="plugin-action", daemon=True).start()
            ticker.start()

        def tick() -> None:
            if any(b.isEnabled() for b in buttons):      # 已经做完了
                ticker.stop()
            elif host.action_progress(pid):
                result.setText(tr(host.action_progress(pid)))

        ticker = QTimer(card)
        ticker.setInterval(500)
        ticker.timeout.connect(tick)

        def done(done_pid: str, message: str) -> None:
            if done_pid != pid:
                return
            try:
                ticker.stop()
                fill()
                result.setText(tr(message) if message else "")
            except RuntimeError:                 # 详情已经被重建掉了
                return
            self.check_status(pid)

        self.action_done.connect(done)
        card.refill = fill                       # type: ignore[attr-defined]
        self._action_cards[pid] = card
        fill()
        return card

    def _status_box(self, pid: str, parent: QWidget) -> QWidget:
        """插件自查的结果：横排的小标签「● 名称 说明」，右边一个重新检测。"""
        box = Card("状态", parent=parent)
        box.setObjectName("PluginStatus_" + pid)
        line = QHBoxLayout()
        line.setSpacing(12)
        box.column.addLayout(line)
        holder = QWidget(box)
        flow = QHBoxLayout(holder)               # 状态压缩成一行，不换行
        flow.setContentsMargins(0, 0, 0, 0)
        flow.setSpacing(8)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        holder.setSizePolicy(policy)
        line.addWidget(holder, 1)
        again = QPushButton(tr("重新检测"), box)
        again.setObjectName("PluginRecheck_" + pid)
        again.clicked.connect(lambda _c=False, p=pid: self.check_status(p))
        line.addWidget(again, 0, Qt.AlignmentFlag.AlignTop)
        box._flow = flow                         # type: ignore[attr-defined]
        box._again = again                       # type: ignore[attr-defined]
        box._holder = holder                     # type: ignore[attr-defined]
        self._fill_status(box, None)
        self._status_boxes[pid] = box
        return box

    def _fill_status(self, box: QWidget, rows_data: list | None) -> None:
        flow = box._flow                         # type: ignore[attr-defined]
        holder = box._holder                     # type: ignore[attr-defined]
        while (item := flow.takeAt(0)) is not None:
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        t = current_tokens()
        colors = {"ok": t.ok, "warn": t.warn, "bad": t.danger}
        chips: list[str] = []
        if rows_data is None:
            chips = [f"<span style='color:{t.dim}'>●</span> {tr('正在检测…')}"]
        elif not rows_data:
            chips = [tr("这个插件没有可检测的项目")]
        else:
            chips = [f"<span style='color:{colors.get(r['state'], t.dim)}'>●</span> {r['name']}"
                     for r in rows_data]
        for number, html in enumerate(chips):
            chip = QLabel(html, holder)
            chip.setTextFormat(Qt.TextFormat.RichText)
            chip.setContentsMargins(4, 3, 8, 3)
            if rows_data:                         # 具体数值鼠标悬浮上去才显示
                chip.setToolTip(f"{rows_data[number]['name']}：{rows_data[number]['text']}")
            flow.addWidget(chip)
        flow.addStretch(1)
        holder.updateGeometry()

    def check_status(self, pid: str) -> None:
        """后台让插件自查一次（可能要联网），结果回来后刷新那几个标签。"""
        host = self._host()
        box = self._status_boxes.get(pid)
        if host is None or box is None or pid in self._checking:
            return
        self._checking.add(pid)
        self._fill_status(box, None)
        box._again.setEnabled(False)             # type: ignore[attr-defined]

        def work() -> None:
            self.status_ready.emit(pid, host.check_status(pid))

        threading.Thread(target=work, name="plugin-status", daemon=True).start()

    def _on_status(self, pid: str, rows: list) -> None:
        self._checking.discard(pid)
        box = self._status_boxes.get(pid)
        if box is None:
            return
        try:
            self._fill_status(box, rows)
            box._again.setEnabled(True)          # type: ignore[attr-defined]
            card = self._action_cards.get(pid)
            if card is not None:
                card.refill()                    # type: ignore[attr-defined]
        except RuntimeError:                     # 详情在检测期间已经被重建掉了
            self._status_boxes.pop(pid, None)

    # ---------- 非官方：从链接安装 ----------
    def _install_url(self) -> None:
        url = self.url_edit.text().strip()
        store = self._store()
        if not url or store is None or not self.url_button.isEnabled():
            return
        answer = QMessageBox.warning(
            self, tr("安装非官方插件"),
            tr("这个插件没有签名，代码会以和本软件一样的权限运行。\n只装你信得过的来源。\n\n{url}\n\n继续下载并安装吗？（装好后是关着的）", url=url[:200]),  # noqa: E501
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        official = {e.id for e in self._catalog or []} | OFFICIAL_IDS
        self.url_button.setEnabled(False)

        def work() -> None:
            try:
                path = store.install_url(url, official)
                self.install_done.emit(path.name, "")
            except StoreError as exc:
                self.install_done.emit("", str(exc))
            except Exception as exc:  # noqa: BLE001
                self.install_done.emit("", f"{exc.__class__.__name__}: {exc}")

        threading.Thread(target=work, name="plugin-url-install", daemon=True).start()

    # ---------- 官方插件库 ----------
    def refresh_catalog(self) -> None:
        """后台去抓最新清单（正在抓就不重复）；结果回来后重画列表。"""
        store = self._store()
        if store is None or self._fetching:
            return
        self._fetching = True
        if not self.current:
            self._render_list()

        def work() -> None:
            try:
                self.catalog_ready.emit(store.catalog(), "")
            except StoreError as exc:
                self.catalog_ready.emit(None, str(exc))
            except Exception as exc:  # noqa: BLE001
                self.catalog_ready.emit(None, str(exc))

        threading.Thread(target=work, name="plugin-catalog", daemon=True).start()

    def _on_catalog(self, entries, error: str) -> None:
        self._fetching = False
        if entries is not None:
            self._catalog, self._catalog_error = entries, ""
        else:
            self._catalog_error = error
        self.rebuild()

    def _install(self, entry: Entry) -> None:
        store, host = self._store(), self._host()
        if store is None or host is None or entry.id in self._installing:
            return
        self._installing.add(entry.id)
        was_loaded = entry.id in host.loaded_ids()
        if was_loaded:
            host.unload(entry.id)               # 先放下旧版本，免得换文件时还被占着
        self.rebuild()

        def work() -> None:
            try:
                store.install(entry)
                self.install_done.emit(entry.id, "")
            except StoreError as exc:
                self.install_done.emit(entry.id, str(exc))
            except Exception as exc:  # noqa: BLE001
                self.install_done.emit(entry.id, str(exc))

        threading.Thread(target=work, name="plugin-install", daemon=True).start()

    def _on_installed(self, pid: str, error: str) -> None:
        self._installing.discard(pid)
        self.url_button.setEnabled(True)
        if pid and not error:
            self.url_edit.clear()
        host = self._host()
        if host is not None:
            host.load_enabled()                 # 原来开着的会重新载入新版本
        if error:
            self.ctx.flash(tr("安装失败：{err}", err=error[:120]))
        else:
            self.ctx.flash(tr("已安装，打开开关就能用"))
        self.rebuild()
