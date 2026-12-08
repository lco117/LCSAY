"""Fish 声线收藏：开关旁的快速切换框，和声音卡里的「收藏 / 改名」一行。"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLineEdit, QPushButton, QWidget

from ... import fish_favorites as favorites
from ... import tts_online
from ...i18n import tr
from ..context import AppContext
from .controls import Combo


class FishFavorites(QObject):
    """两处控件共用一份状态。`picker` 放在开关旁，`star`、`name` 放在声线 ID 那一行下面。"""

    #: 后台取到了声线的名字：(ref, 名字)
    named = Signal(str, str)

    def __init__(self, ctx: AppContext, picker_parent: QWidget, row_parent: QWidget) -> None:
        super().__init__(row_parent)
        self.ctx = ctx
        self.picker = Combo(picker_parent)
        self.picker.setMinimumWidth(180)
        self.picker.setToolTip(tr("收藏的声线"))
        self.picker.activated.connect(self._pick)
        self.star = QPushButton(row_parent)
        self.star.clicked.connect(self._toggle_star)
        self.name = QLineEdit(row_parent)
        self.name.setMaximumWidth(240)
        self.name.setMaxLength(favorites.NAME_MAX)
        self.name.setPlaceholderText(tr("给这个声线起个名字"))
        self.name.editingFinished.connect(self._rename)
        self.named.connect(self._got_name)
        ctx.settings_changed.connect(self._on_setting)
        self.refresh()

    def _on_setting(self, key: str) -> None:
        if key in ("tts_fish_ref", "tts_fish_favorites"):
            self.refresh()

    def refresh(self) -> None:
        s = self.ctx.settings
        items = s.tts_fish_favorites
        at = favorites.index_of(items, s.tts_fish_ref)
        self.picker.blockSignals(True)
        self.picker.clear()
        if at < 0:
            self.picker.addItem(tr("默认声线") if not s.tts_fish_ref.strip()
                                else tr("未收藏的声线"), None)
        for item in items:
            self.picker.addItem("★ " + item["name"], item["ref"])
        if at < 0 and s.tts_fish_ref.strip():
            self.picker.addItem(tr("默认声线"), "")
        self.picker.setCurrentIndex(0 if at < 0 else at)
        self.picker.blockSignals(False)
        ref = favorites.ref_of(s.tts_fish_ref)
        self.star.setEnabled(bool(ref))
        self.star.setText(tr("★ 取消收藏") if at >= 0 else tr("☆ 收藏这个声线"))
        self.star.setToolTip("" if ref else tr("默认声线不用收藏；先贴一个声线链接或 ID"))
        self.name.setVisible(at >= 0)
        if at >= 0 and not self.name.hasFocus():
            self.name.setText(items[at]["name"])

    def has_choices(self) -> bool:
        return bool(self.ctx.settings.tts_fish_favorites)

    def _store(self, items: list[dict]) -> None:
        self.ctx.settings.tts_fish_favorites = items
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("tts_fish_favorites")

    def _pick(self, index: int) -> None:
        ref = self.picker.itemData(index)
        if ref is None:                         # 占位项：什么都不改
            return
        self.ctx.settings.tts_fish_ref = ref
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("tts_fish_ref")

    def _toggle_star(self) -> None:
        s = self.ctx.settings
        ref = favorites.ref_of(s.tts_fish_ref)
        if not ref:
            return
        if favorites.index_of(s.tts_fish_favorites, ref) >= 0:
            self._store(favorites.remove(s.tts_fish_favorites, ref))
            return
        if len(s.tts_fish_favorites) >= favorites.LIMIT:
            self.ctx.flash(tr("最多收藏 {n} 个声线", n=favorites.LIMIT))
            return
        self._store(favorites.add(s.tts_fish_favorites, ref))
        self._fetch_name(ref)

    def _fetch_name(self, ref: str) -> None:
        """向 Fish 问这个声线叫什么。问不到就留着 ID 前几位，用户可以自己改。"""
        s = self.ctx.settings
        key, proxy = s.fish_api_key, s.tts_proxy

        def work() -> None:
            title = tts_online.fish_title(ref, key, proxy)
            if title:
                try:
                    self.named.emit(ref, title)
                except RuntimeError:            # 页面已经关了
                    pass

        threading.Thread(target=work, name="fish-title", daemon=True).start()

    def _got_name(self, ref: str, title: str) -> None:
        items = self.ctx.settings.tts_fish_favorites
        at = favorites.index_of(items, ref)
        if at >= 0 and items[at]["name"] == favorites.default_name(ref):   # 用户没自己改过
            self._store(favorites.rename(items, ref, title))

    def _rename(self) -> None:
        s = self.ctx.settings
        at = favorites.index_of(s.tts_fish_favorites, s.tts_fish_ref)
        text = self.name.text().strip()
        if at >= 0 and text != s.tts_fish_favorites[at]["name"]:
            self._store(favorites.rename(s.tts_fish_favorites, s.tts_fish_ref, text))
