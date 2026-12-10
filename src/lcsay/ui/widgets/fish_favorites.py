"""Fish 声线收藏：声线 ID 旁边的「★ 收藏夹」按钮，点开是菜单。"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QInputDialog, QMenu, QPushButton, QWidget

from ... import fish_favorites as favorites
from ... import tts_online
from ...i18n import tr
from ..context import AppContext


class FishFavorites(QObject):
    """声线 ID 那一行右边的按钮：点开挑收藏、收藏 / 取消收藏当前、给当前改名。"""

    #: 后台取到了声线的名字：(ref, 名字)
    named = Signal(str, str)

    def __init__(self, ctx: AppContext, parent: QWidget) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.button = QPushButton(tr("★ 收藏夹  ▾"), parent)
        self.button.setToolTip(tr("收藏的声线"))
        self.button.clicked.connect(self.popup)
        self.named.connect(self._got_name)

    def has_choices(self) -> bool:
        return bool(self.ctx.settings.tts_fish_favorites)

    def build_menu(self) -> QMenu:
        s = self.ctx.settings
        menu = QMenu(self.button)
        current = favorites.ref_of(s.tts_fish_ref)
        for item in s.tts_fish_favorites:
            mark = "✓  " if item["ref"] == current else "      "
            action = menu.addAction(mark + item["name"])
            action.triggered.connect(lambda _c=False, ref=item["ref"]: self._pick(ref))
        if not s.tts_fish_favorites:
            hint = menu.addAction(tr("还没有收藏"))
            hint.setEnabled(False)
        menu.addSeparator()
        at = favorites.index_of(s.tts_fish_favorites, s.tts_fish_ref)
        toggle = menu.addAction(tr("★ 取消收藏当前声线") if at >= 0 else tr("☆ 收藏当前声线"))
        toggle.setEnabled(bool(current))
        toggle.triggered.connect(lambda _c=False: self._toggle_star())
        if at >= 0:
            menu.addAction(tr("✎ 重命名当前收藏…")).triggered.connect(
                lambda _c=False: self._rename())
        return menu

    def popup(self) -> None:
        menu = self.build_menu()
        # 不能用 exec()：它开嵌套事件循环，VR 的刷新定时器会停住，头显里看不到菜单
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.button.mapToGlobal(self.button.rect().bottomLeft()))

    def _store(self, items: list[dict]) -> None:
        self.ctx.settings.tts_fish_favorites = items
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("tts_fish_favorites")

    def _pick(self, ref: str) -> None:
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
        if at < 0:
            return
        if self.button.window().property("mirrored"):   # 对话框是独立窗口，VR 里看不到
            self.ctx.flash(tr("这个操作需要回到电脑上做"))
            return
        text, ok = QInputDialog.getText(self.button, tr("重命名收藏"), tr("给这个声线起个名字"),
                                        text=s.tts_fish_favorites[at]["name"])
        text = text.strip()
        if ok and text and text != s.tts_fish_favorites[at]["name"]:
            self._store(favorites.rename(s.tts_fish_favorites, s.tts_fish_ref, text))
