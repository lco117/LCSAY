"""插件页：列出数据目录里的插件，开关、改配置。"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...plugin_store import Entry, Store, StoreError, status
from ...plugins import Manifest
from ...update import Updater
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..theme import current_tokens
from ..widgets.controls import Combo, ToggleSwitch
from . import Page, PageSpec


class PluginsPage(Page):
    catalog_ready = Signal(object, str)         # (清单, 出错原因)：从后台线程回到界面
    install_done = Signal(str, str)             # (插件 id, 出错原因；空 = 成功)
    status_ready = Signal(str, object)          # (插件 id, 自查结果行)

    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._cards: list[QWidget] = []
        self._catalog: list[Entry] | None = None
        self._catalog_error = ""
        self._fetching = False
        self._installing: set[str] = set()
        self.catalog_ready.connect(self._on_catalog)
        self.install_done.connect(self._on_installed)
        self.status_ready.connect(self._on_status)
        self._status_boxes: dict[str, QWidget] = {}
        self._checking: set[str] = set()
        self.head = Card("插件", "插件是别人写好的小功能（比如点歌）。只会加载你打开了开关的；"
                         "来路不明的插件不要打开，它和本软件有一样的权限。", parent=self)
        form = FormBuilder(ctx, self.head.grid, self.head)
        folder = QPushButton(tr("打开插件文件夹"), self.head)
        folder.clicked.connect(self._open_folder)
        rescan = QPushButton(tr("重新扫描"), self.head)
        rescan.clicked.connect(self.rebuild)
        holder = QWidget(self.head)
        holder.setLayout(hbox(folder, rescan, -1))
        form.add_full(holder)
        self.body.addWidget(self.head)
        self.store_card = Card("官方插件", "官方做好的插件，进到这一页会自动查一下有没有新的。"
                               "点「安装」才会下载，下载的包要过签名校验；装好后还要你自己打开"
                               "下面的开关才会运行。", parent=self)
        self.body.addWidget(self.store_card)
        self.rebuild()
        self.body.addStretch(1)

    def _host(self):
        engine = self.ctx.engine
        return engine.plugins if engine is not None else None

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

    # ---------- 官方插件 ----------
    def _store(self) -> Store | None:
        host = self._host()
        if host is None:
            return None
        return Store(host.root(), updater=Updater(lambda: self.ctx.settings))

    def refresh_catalog(self) -> None:
        """后台去抓最新清单（正在抓就不重复）；结果回来后重画官方插件卡。"""
        store = self._store()
        if store is None or self._fetching:
            return
        self._fetching = True
        self._render_store()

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
        self._render_store()

    def _render_store(self) -> None:
        grid = self.store_card.grid
        while grid.count():
            item = grid.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()
        store = self._store()
        if store is None:
            return
        if self._catalog_error and not self._catalog:
            text = tr("连不上官方插件库：{err}", err=self._catalog_error[:120])
        elif self._catalog is None:
            text = tr("正在获取最新插件…")
        elif not self._catalog:
            text = tr("官方插件库里暂时没有插件。")
        else:
            text = ""
        row = 0
        if text:
            note = QLabel(text, self.store_card)
            note.setProperty("role", "hint")
            note.setWordWrap(True)
            grid.addWidget(note, row, 0, 1, 2)
            row += 1
        installed = store.installed()
        for entry in self._catalog or []:
            state = status(entry, installed)
            if entry.id in self._installing:
                caption = tr("正在安装…")
            elif state == "new":
                caption = tr("安装")
            elif state == "update":
                caption = tr("更新到 {v}", v=entry.version)
            else:
                caption = tr("已是最新")
            grid.addWidget(self._tile(entry, caption, state != "current"
                                      and entry.id not in self._installing), row, 0, 1, 2)
            row += 1

    def _tile(self, entry: Entry, caption: str, enabled: bool) -> QFrame:
        """一个官方插件一张小卡：左边名字、版本和简介，右边一个按钮。"""
        tile = QFrame(self.store_card)
        tile.setProperty("role", "player")
        tile.setObjectName("OfficialPlugin_" + entry.id)
        line = QHBoxLayout(tile)
        line.setContentsMargins(16, 12, 16, 12)
        line.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(4)
        title = QLabel(f"<b>{entry.name}</b>", tile)
        version = QLabel(entry.version, tile)
        version.setProperty("role", "dim")
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(title)
        head.addWidget(version)
        head.addStretch(1)
        text.addLayout(head)
        if entry.description:
            desc = QLabel(entry.description, tile)
            desc.setProperty("role", "hint")
            desc.setWordWrap(True)
            text.addWidget(desc)
        line.addLayout(text, 1)
        button = QPushButton(caption, tile)
        button.setObjectName("OfficialInstall_" + entry.id)
        button.setEnabled(enabled)
        button.setMinimumWidth(110)
        button.clicked.connect(lambda _c=False, e=entry: self._install(e))
        line.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return tile

    def _install(self, entry: Entry) -> None:
        store, host = self._store(), self._host()
        if store is None or host is None or entry.id in self._installing:
            return
        self._installing.add(entry.id)
        self._render_store()
        was_loaded = entry.id in host.loaded_ids()
        if was_loaded:
            host.unload(entry.id)               # 先放下旧版本，免得换文件时还被占着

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
        host = self._host()
        if host is not None:
            host.load_enabled()                 # 原来开着的会重新载入新版本
        if error:
            self.ctx.flash(tr("安装失败：{err}", err=error[:120]))
        else:
            self.ctx.flash(tr("已安装，到下面打开开关就能用"))
        self.rebuild()
        self._render_store()

    def rebuild(self) -> None:
        for card in self._cards:
            self.body.removeWidget(card)
            card.deleteLater()
        self._cards.clear()
        host = self._host()
        found = host.discover() if host is not None else []
        if not found:
            card = Card("", "还没有插件。把插件文件夹放进「打开插件文件夹」里，再点重新扫描。",
                        parent=self)
            self._add(card)
            return
        for manifest in found:
            self._add(self._card_for(manifest, host))

    def _add(self, card: QWidget) -> None:
        self._cards.append(card)
        self.body.insertWidget(self.body.count() - 1 if self.body.count() > 1 else 0, card)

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
        self.rebuild()                          # 载入后状态行才会出现

    def _card_for(self, m: Manifest, host) -> QWidget:
        title = f"{m.name}  {m.version}".strip()
        card = Card(title, m.description or "", parent=self)
        if m.error:
            note = QLabel(tr("不能用：{e}", e=m.error), card)
            note.setProperty("role", "hint")
            note.setWordWrap(True)
            card.grid.addWidget(note, 0, 0, 1, 2)
            return card
        switch = ToggleSwitch(tr("启用"), card)
        switch.setChecked(m.enabled)
        switch.toggled.connect(lambda on, pid=m.id: self._toggle(pid, on))
        card.grid.addWidget(switch, 0, 0, 1, 2)
        row = 1
        if m.enabled and not m.loaded:
            note = QLabel(tr("已启用，但还没载入（点「重新扫描」，或开始录音后会载入）"), card)
            note.setProperty("role", "hint")
            card.grid.addWidget(note, row, 0, 1, 2)
            row += 1
        if host.has_status(m.id):
            card.grid.addWidget(self._status_box(m.id, card), row, 0, 1, 2)
            row += 1
            self.check_status(m.id)
        values = host.read_config(m.id)
        for field in m.settings:
            self._add_field(card, row, m.id, host, field, values)
            row += 1
        return card

    # ---------- 连接 / 检测状态 ----------
    def _status_box(self, pid: str, parent: QWidget) -> QWidget:
        """插件自查的结果：每项一行「● 名称　说明」，加一个重新检测的按钮。"""
        box = QFrame(parent)
        box.setProperty("role", "player")
        column = QVBoxLayout(box)
        column.setContentsMargins(14, 10, 14, 10)
        column.setSpacing(6)
        rows = QVBoxLayout()
        rows.setSpacing(4)
        rows.setObjectName("rows")
        column.addLayout(rows)
        again = QPushButton(tr("重新检测"), box)
        again.setObjectName("PluginRecheck_" + pid)
        again.clicked.connect(lambda _c=False, p=pid: self.check_status(p))
        column.addWidget(again, 0, Qt.AlignmentFlag.AlignLeft)
        box.setProperty("pid", pid)
        box._rows = rows                        # type: ignore[attr-defined]
        box._again = again                      # type: ignore[attr-defined]
        self._fill_status(box, None)
        self._status_boxes[pid] = box
        return box

    def _fill_status(self, box: QWidget, rows_data: list | None) -> None:
        layout = box._rows                       # type: ignore[attr-defined]
        while layout.count():
            item = layout.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()
        if rows_data is None:
            label = QLabel(tr("正在检测…"), box)
            label.setProperty("role", "hint")
            layout.addWidget(label)
            return
        t = current_tokens()
        colors = {"ok": t.ok, "warn": t.warn, "bad": t.danger}
        for row in rows_data:
            label = QLabel(f'<span style="color:{colors.get(row["state"], t.dim)}">●</span> '
                           f'<b>{row["name"]}</b>　{row["text"]}', box)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.RichText)
            layout.addWidget(label)
        if not rows_data:
            label = QLabel(tr("这个插件没有可检测的项目"), box)
            label.setProperty("role", "hint")
            layout.addWidget(label)

    def check_status(self, pid: str) -> None:
        """后台让插件自查一次（可能要联网），结果回来后刷新那几行。"""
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
        except RuntimeError:                     # 这张卡在检测期间已经被重建掉了
            self._status_boxes.pop(pid, None)

    def _add_field(self, card: Card, row: int, pid: str, host, field: dict, values: dict) -> None:
        key = str(field["key"])
        label = QLabel(tr(str(field.get("label") or key)), card)
        kind = str(field.get("type") or "text")
        current = values.get(key, field.get("default", ""))
        if kind == "choice":
            widget = Combo(card)
            for value, text in field.get("choices") or []:
                widget.addItem(tr(str(text)), value)
            widget.setCurrentIndex(max(0, widget.findData(current)))
            widget.currentIndexChanged.connect(
                lambda _i, w=widget: host.write_config(pid, {key: w.currentData()}))
        elif kind == "bool":
            widget = ToggleSwitch("", card)
            widget.setChecked(bool(current))
            widget.toggled.connect(lambda on: host.write_config(pid, {key: bool(on)}))
        else:
            widget = QLineEdit(card)
            widget.setText(", ".join(current) if isinstance(current, list) else str(current))
            as_list = kind == "list"
            def save(w=widget, as_list=as_list):
                text = w.text().strip()
                host.write_config(pid, {key: [x.strip() for x in text.replace("，", ",").split(",")
                                              if x.strip()] if as_list else text})
            widget.editingFinished.connect(save)
        card.grid.addWidget(label, row, 0)
        card.grid.addWidget(widget, row, 1)



