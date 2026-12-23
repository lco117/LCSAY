"""场景的切换与管理：首页、托盘、热键、VR 快捷键都走这里。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .. import scenes
from ..i18n import tr
from .context import AppContext


class SceneController(QObject):
    """`changed()`：场景列表、当前场景或「已改动」变了。"""

    changed = Signal()

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._seen: object = None
        ctx.saved.connect(self._check)
        ctx.settings_changed.connect(self._check)
        ctx.bridge.engine_event.connect(self._on_event)

    # ---------- 查 ----------
    @property
    def items(self) -> list[dict]:
        return self.ctx.settings.scenes

    @property
    def current(self) -> dict | None:
        return scenes.find(self.items, self.ctx.settings.scene_current)

    @property
    def modified(self) -> bool:
        """现在的设置和当前场景里存的不一样。"""
        scene = self.current
        return scene is not None and bool(scenes.differing(scene, self.ctx.settings))

    def name_problem(self, name: str, ident: str = "") -> str:
        """这个名字能不能用；能用返回空串。"""
        if not name.strip():
            return tr("先起个名字")
        return tr("已经有叫这个名字的场景了") if scenes.taken(self.items, name, ident) else ""

    def suggested_name(self) -> str:
        """新场景的默认名字：翻译时用目标语言，不翻译时说明只发原文。已经用过就留空。"""
        from ..settings import LANG_LABELS

        s = self.ctx.settings
        name = tr(LANG_LABELS.get(s.target_lang, "")) if s.translate_enabled else tr("只发原文")
        name = name[:scenes.NAME_MAX].strip()
        return "" if scenes.taken(self.items, name) else name

    # ---------- 存 ----------
    def save_as(self, name: str) -> bool:
        """把现在的设置存成一个新场景，并切到它。"""
        if self.name_problem(name):
            return False
        if len(self.items) >= scenes.LIMIT:
            self.ctx.flash(tr("最多存 {n} 个场景", n=scenes.LIMIT))
            return False
        s = self.ctx.settings
        s.normalize()
        scene = scenes.create(name, s)
        s.scene_current = scene["id"]
        self._store([*s.scenes, scene])
        self.ctx.flash(tr("已存为场景「{name}」", name=scene["name"]))
        return True

    def update(self) -> None:
        """把现在的设置存进当前场景。"""
        self.ctx.settings.normalize()             # 会重建场景列表，之后再取当前场景
        scene = self.current
        if scene is None:
            return
        scene["values"] = scenes.capture(self.ctx.settings)
        self._store(self.items)
        self.ctx.flash(tr("已更新场景「{name}」", name=scene["name"]))

    def rename(self, ident: str, name: str) -> bool:
        scene = scenes.find(self.items, ident)
        if scene is None or self.name_problem(name, ident):
            return False
        scene["name"] = name.strip()[:scenes.NAME_MAX]
        self._store(self.items)
        return True

    def delete(self, ident: str) -> None:
        """只删存下来的那一套；正在用的设置不动。"""
        self._store([item for item in self.items if item["id"] != ident])

    def move(self, ident: str, step: int) -> None:
        items = list(self.items)
        at = next((i for i, item in enumerate(items) if item["id"] == ident), -1)
        if at < 0 or not 0 <= at + step < len(items):
            return
        items.insert(at + step, items.pop(at))
        self._store(items)

    def _store(self, items: list[dict]) -> None:
        had = bool(self.ctx.settings.scenes)
        self.ctx.settings.scenes = items
        self.ctx.save_now()
        hotkeys = self.ctx.hotkeys
        if had != bool(items) and hotkeys is not None and hotkeys.listeners:
            hotkeys.sync_optional("scene_hotkey")     # 没有场景就不占这组键
        self._check()

    # ---------- 切 ----------
    def switch(self, ident: str) -> str:
        """换成这个场景，没更新的改动直接丢弃。返回提示的那句话。"""
        scene = scenes.find(self.items, ident)
        if scene is None:
            return ""
        s = self.ctx.settings
        before = scenes.capture(s)
        s.assign(scenes.usable(scene, s))
        s.scene_current = ident
        s.normalize()
        keys = [key for key in scenes.SCENE_KEYS if getattr(s, key) != before[key]]
        self._take_effect(keys)
        self.ctx.save_now()
        labels = [tr(label) for label in scenes.group_labels(keys)]
        text = (tr("已切到「{name}」：{what}", name=scene["name"], what=" · ".join(labels))
                if labels else tr("已切到「{name}」", name=scene["name"]))
        if s.dictation_paste or (s.clipboard_enabled and s.clipboard_auto_paste):
            text += " " + tr("自动粘贴已打开，会往当前窗口里打字。")
        self.ctx.flash(text)
        self._check()
        return text

    def revert(self) -> None:
        """丢掉改动，回到当前场景存的样子。"""
        if self.current is not None:
            self.switch(self.ctx.settings.scene_current)

    def next(self) -> None:
        """切到下一个（热键、VR）：人在游戏里看不到主窗口，悬浮条上也说一声。"""
        items = self.items
        if not items:
            self.ctx.flash(tr("还没有场景：先在首页把当前设置存为场景"))
            return
        at = next((i for i, item in enumerate(items)
                   if item["id"] == self.ctx.settings.scene_current), -1)
        scene = items[(at + 1) % len(items)]
        if at >= 0 and len(items) == 1:               # 只有这一个：别把没更新的改动冲掉
            text = tr("现在是「{name}」，没有别的场景", name=scene["name"])
            self.ctx.flash(text)
        else:
            text = self.switch(scene["id"])
        self.ctx.bridge.post("overlay_note", {"text": text})

    def _take_effect(self, keys: list[str]) -> None:
        """字段已经换好，让正在跑的部分和开着的页面跟上。"""
        ctx = self.ctx
        if any(key.startswith("tts_") or key == "mic_passthrough_always" for key in keys):
            service = getattr(ctx.engine, "tts", None)
            if service is not None:
                service.sync()
                service.apply_volume()
            if ctx.hotkeys is not None and ctx.hotkeys.listeners:
                ctx.hotkeys.sync_optional("tts_stop_hotkey")
        if "speaker_resume" in keys and ctx.speaker is not None:
            ctx.speaker.set_enabled(ctx.settings.speaker_resume, quiet=True)
        for key in keys:
            ctx.settings_changed.emit(key)
        ctx.scene_applied.emit()

    # ---------- 事件 ----------
    def _on_event(self, name: str, _payload: object) -> None:
        if name == "scene_next":
            self.next()

    def _check(self, _key: str = "") -> None:
        state = (self.ctx.settings.scene_current, self.modified,
                 [(item["id"], item["name"]) for item in self.items])
        if state != self._seen:
            self._seen = state
            self.changed.emit()
