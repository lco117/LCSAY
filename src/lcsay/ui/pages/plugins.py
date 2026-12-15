"""插件页：列出数据目录里的插件，开关、改配置。"""

from __future__ import annotations



from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton, QWidget

from ...i18n import tr
from ...plugins import Manifest
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox
from ..widgets.controls import Combo, ToggleSwitch
from . import Page, PageSpec


class PluginsPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        self._cards: list[QWidget] = []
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
        values = host.read_config(m.id)
        for row, field in enumerate(m.settings, start=1):
            self._add_field(card, row, m.id, host, field, values)
        return card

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



