"""通用与关于页：启动与更新、热键（录制 / 应用 / 恢复默认）、外观与语言，
关于（日志级别、数据目录、向导、版本与检查更新、项目主页），最后是隐私。
"""

from __future__ import annotations

import time
import webbrowser
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from ... import __version__, diagnostics
from ...hotkey import HotkeyError, bare_key_allowed, canonical, format_hotkey, parse_hotkey
from ...i18n import LANGUAGES as UI_LANGUAGES
from ...i18n import current_language, set_language, tr
from ...paths import asset_path, data_dir, logs_dir
from ...telemetry import DETAILS_URL
from ...ui_common import HOTKEY_DEFAULTS, HOTKEY_ROWS
from ..context import AppContext
from ..controllers import ensure_controllers
from ..forms import Card, FormBuilder, hbox
from ..hotkeys import is_modifier_event, key_from_mouse, key_from_qt, modifiers_from_qt
from ..pictures import pick_image
from ..theme import Tokens
from ..widgets.appearance import AccentSwatches, ZoomControl
from ..widgets.controls import Combo
from ..widgets.settings_backup import backup_card
from . import Page, PageSpec

PROJECT_URL = "https://github.com/lco117/LCSAY"
#: 交流群。留空 = 关于页不显示这一项
QQ_GROUP = "1136657020" # 群号
DISCORD_URL = "https://discord.gg/mEtQ5APEm2"


def _rounded(source: QPixmap, size: QSize, radius: int) -> QPixmap:
    """把图裁成 `size` 大小的圆角缩略图（按高分屏的倍率画，不糊）。"""
    fitted = source.scaled(size * 2, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(size * 2)
    out.fill(QColor(0, 0, 0, 0))
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, out.width(), out.height(), radius * 2, radius * 2)
    painter.setClipPath(path)
    painter.drawPixmap((out.width() - fitted.width()) // 2,
                       (out.height() - fitted.height()) // 2, fitted)
    painter.end()
    out.setDevicePixelRatio(2.0)
    return out


class _SecretLabel(QLabel):
    """版本号那一行：连点 7 次（每次间隔不超过 2 秒）发出 `unlocked`，中间没有任何提示。"""

    unlocked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._clicks = 0
        self._last = 0.0

    def mousePressEvent(self, event: QMouseEvent) -> None:
        now = time.monotonic()
        self._clicks = self._clicks + 1 if now - self._last < 2.0 else 1
        self._last = now
        if self._clicks >= 7:
            self._clicks = 0
            self.unlocked.emit()
        super().mousePressEvent(event)


class AboutPage(Page):
    def __init__(self, ctx: AppContext, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(ctx, spec, parent=parent)
        ensure_controllers(ctx)
        assert ctx.hotkeys is not None
        self.hotkeys = ctx.hotkeys
        self._recording: str | None = None
        self.entries: dict[str, QLineEdit] = {}
        self.record_buttons: dict[str, QPushButton] = {}
        self.status_labels: dict[str, QLabel] = {}

        card = Card("启动与更新", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        form.check("auto_load_model", "启动时自动加载模型（不用等第一次按热键）")
        form.check("auto_update", "自动更新：后台下载，关闭软件时安装")
        self.update_state = form.hint("")
        self._show_update_state(ctx.update_status_text)
        ctx.update_status.connect(self._show_update_state)
        self.body.addWidget(card)

        card = Card("网络代理", parent=self)
        form = FormBuilder(ctx, card.grid, card)
        form.spin("translate_proxy_port", "代理端口", 1, 65535, 1, width=90)
        form.hint("翻译、语音识别和同声传译要不要走代理，在各自的页面里开。")
        self.body.addWidget(card)

        self.usage_card = Card("隐私", parent=self)
        form = FormBuilder(ctx, self.usage_card.grid, self.usage_card)
        switch = form.check("usage_stats", "发送匿名使用统计（帮助改进 LCSAY）")
        # 开关和「收集哪些内容」挤在一行：它只是一条链接，不该占一个大按钮
        self.usage_link = QPushButton(tr("详情"), self.usage_card)
        self.usage_link.setProperty("kind", "link")
        self.usage_link.setCursor(Qt.CursorShape.PointingHandCursor)
        self.usage_link.clicked.connect(lambda: webbrowser.open(DETAILS_URL))
        self.usage_card.grid.removeWidget(switch)
        holder = QWidget(self.usage_card)
        holder.setLayout(hbox(switch, 12, self.usage_link, -1))
        form.row -= 1
        form.add_full(holder)
        form.hint(tr("不含你说的话、翻译内容和密钥。"))

        self._build_hotkeys()
        self._build_appearance()
        self.body.addWidget(backup_card(ctx, self))
        self._build_about()
        self.body.addWidget(self.usage_card)
        self.body.addStretch(1)

        self.hotkeys.changed.connect(self._refresh_dirty)
        ctx.theme_changed.connect(self._on_theme)
        self._refresh_dirty()

    # ---------- 热键 ----------
    def _show_update_state(self, text: str) -> None:
        """自动更新开关下面那一行：后台下载进度 / 已下好待装；没有就藏起来。"""
        self.update_state.setText(text)
        self.update_state.setVisible(bool(text))

    def _build_hotkeys(self) -> None:
        card = Card("热键",
                    tr("点「录制」按下新组合，点「{apply}」后生效；留空用默认值。",
                       apply=tr("应用热键")), parent=self)
        self.hotkey_card = card
        form = FormBuilder(self.ctx, card.grid, card)
        for key, label in HOTKEY_ROWS:
            entry = QLineEdit(str(getattr(self.ctx.settings, key, "") or ""), card)
            entry.setFixedWidth(200)
            entry.textChanged.connect(self._refresh_dirty)
            entry.editingFinished.connect(lambda k=key: self._normalize(k))
            entry.installEventFilter(self)
            record = QPushButton(tr("录制"), card)
            record.setProperty("desktopOnly", True)    # 要实体键盘
            record.clicked.connect(lambda _c=False, k=key: self._toggle_record(k))
            status = QLabel("", card)
            status.setProperty("role", "hint")
            form.add_row(label, hbox(entry, record, 10, status, -1))
            self.entries[key] = entry
            self.record_buttons[key] = record
            self.status_labels[key] = status
        self.apply_btn = QPushButton(tr("应用热键"), card)
        self.apply_btn.setProperty("kind", "primary")
        self.apply_btn.clicked.connect(self._apply)
        # 恢复默认走普通按钮：有边框，看得出来是个按钮，不是一行灰字
        reset = QPushButton(tr("恢复默认"), card)
        reset.clicked.connect(self._reset)
        holder = QWidget(card)
        holder.setLayout(hbox(self.apply_btn, reset, -1))
        form.add_full(holder)
        self.body.addWidget(card)

    def _edit_value(self, key: str) -> str:
        """输入框里当前这串（空 = 用默认值，和注册时的处理一致）。"""
        raw = self.entries[key].text().strip()
        return canonical(raw) or canonical(HOTKEY_DEFAULTS[key])

    def _refresh_dirty(self) -> None:
        """应用按钮：没有改动 = 灰且点不动；有改动 = 主色可点。每行写注册结果或「待应用」。"""
        dirty = False
        for key, _label in HOTKEY_ROWS:
            pending = self._edit_value(key) != self.hotkeys.applied.get(key, "")
            dirty = dirty or pending
            label = self.status_labels[key]
            if pending:
                text, ok = tr("待应用"), None
            else:
                text, ok = self.hotkeys.notes.get(key, ("", None))
            label.setText(text)
            role = "hint" if ok is None else ("ok" if ok else "danger")
            if label.property("role") != role:
                label.setProperty("role", role)
                label.style().unpolish(label)
                label.style().polish(label)
        self.apply_btn.setEnabled(dirty)

    def _normalize(self, key: str) -> None:
        """失焦时把写法归一：Alt+Shift 和 shift+alt 是同一组键，只留一种顺序。"""
        entry = self.entries[key]
        raw = entry.text().strip()
        if not raw:
            return
        try:
            parse_hotkey(raw)
        except HotkeyError:
            return
        spec = canonical(raw)
        if spec != raw:
            entry.setText(spec)

    def _toggle_record(self, key: str) -> None:
        """点「录制」之后，下一次按键就当成这一行的新热键；再点同一个按钮是取消。"""
        if self._recording is not None:
            same = self._recording == key
            self._stop_record(cancel=True)
            if same:
                return
        self._recording = key
        self.record_buttons[key].setText(tr("按组合键…"))
        self.entries[key].setFocus()
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)     # 鼠标侧键按在哪儿都要录到
        self.ctx.flash(tr("按下想用的组合键或鼠标侧键；单按 Esc 取消"))

    def _stop_record(self, cancel: bool = False) -> None:
        self._recording = None
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)
        for button in self.record_buttons.values():
            button.setText(tr("录制"))
        if cancel:
            self.ctx.flash(tr("已取消录制"))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._recording is not None and event.type() == QEvent.Type.MouseButtonPress:
            assert isinstance(event, QMouseEvent)
            side = key_from_mouse(event.button())
            if side is None:
                return False
            self._record_key(modifiers_from_qt(event.modifiers()), side)
            return True
        if (self._recording is not None and event.type() == QEvent.Type.ShortcutOverride
                and watched is self.entries.get(self._recording)):
            event.accept()                      # 录制中：Esc 等按键归录制，别被窗口快捷键截走
            return True
        if (self._recording is None or event.type() != QEvent.Type.KeyPress
                or watched is not self.entries.get(self._recording)):
            return False
        assert isinstance(event, QKeyEvent)
        key_name = self._recording
        mods = modifiers_from_qt(event.modifiers())
        if is_modifier_event(event):
            self.record_buttons[key_name].setText(mods or tr("按组合键…"))
            return True
        if event.key() == Qt.Key.Key_Escape and not mods:
            self._stop_record(cancel=True)
            return True
        if (event.modifiers() & Qt.KeyboardModifier.KeypadModifier
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            # Windows 在 Shift+小键盘时会先替你松开 Shift，录得到、按不出
            self.ctx.flash(tr("Shift + 小键盘的组合按不出来，换一个键"))
            return True
        key = key_from_qt(event)
        if key is not None:
            self._record_key(mods, key)
        return True

    def _record_key(self, mods: str, key: str) -> None:
        key_name = self._recording
        if key_name is None:
            return
        if not mods and not bare_key_allowed(key):
            self.ctx.flash(tr("热键至少要带一个修饰键（Ctrl / Alt / Shift / Win）"))
            return
        # 只写进输入框：真正注册发生在「应用热键」（录一次就抢一次系统热键，半成品会先生效）
        spec = canonical(f"{mods}+{key}" if mods else key)
        self._stop_record(cancel=False)
        self.entries[key_name].setText(spec)
        self.ctx.flash(tr("已填入 {hk}；点「{apply}」生效",
                          hk=format_hotkey(spec), apply=tr("应用热键")))

    def _reset(self) -> None:
        """所有热键一起回到默认值：只填输入框，和「录制」一样要经过「应用热键」。"""
        for key, _label in HOTKEY_ROWS:
            self.entries[key].setText(HOTKEY_DEFAULTS[key])
        self.ctx.flash(tr("已填入默认热键；点「{apply}」生效", apply=tr("应用热键")))

    def _apply(self) -> None:
        """点「应用热键」才真的去 RegisterHotKey。"""
        specs: dict[str, str] = {}
        for key, _label in HOTKEY_ROWS:
            raw = self._edit_value(key)
            try:
                parse_hotkey(raw)
            except HotkeyError as exc:
                self.hotkeys.notes[key] = (tr("格式不对"), False)
                self._refresh_dirty()
                self.ctx.flash(tr("热键 {hk} 认不出来：{why}").format(
                    hk=raw or "—", why=str(exc)[:60]))
                return
            specs[key] = raw
        for key, spec in specs.items():
            setattr(self.ctx.settings, key, spec)
            self.entries[key].setText(spec)     # 输入框里也统一成同一个顺序
        self.ctx.save_now()
        self.hotkeys.register_all()
        self.ctx.flash(tr("热键已应用：{hk}", hk=format_hotkey(specs["hotkey"])))

    # ---------- 外观 / 语言 ----------
    def _build_appearance(self) -> None:
        card = Card("外观与语言", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        self.theme_combo = Combo(card)
        for name, label in (("dark", "深色"), ("light", "浅色"), ("system", "跟随系统")):
            self.theme_combo.addItem(tr(label), name)
        shown = "system" if self.ctx.settings.theme_follow_system else self.ctx.tokens.name
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(shown)))
        self.theme_combo.currentIndexChanged.connect(
            lambda _i: self.ctx.set_theme(str(self.theme_combo.currentData())))
        form.add_row("外观主题", self.theme_combo, stretch=False)

        swatches = AccentSwatches(self.ctx.settings.accent, card)
        swatches.picked.connect(self.ctx.set_accent)
        form.add_row("强调色", swatches)
        self.zoom = ZoomControl(self.ctx.settings.ui_scale, self.ctx.applied_scale, card)
        self.zoom.changed.connect(self._on_scale)
        self.zoom.restart.connect(self.ctx.restart_requested)
        form.add_row("界面缩放", self.zoom)

        self.bg_thumb = QLabel(card)
        self.bg_thumb.setFixedSize(112, 63)
        pick = self.bg_pick = QPushButton(tr("选择图片…"), card)
        pick.clicked.connect(self._pick_background)
        clear = self.bg_clear = QPushButton(tr("清除"), card)
        clear.clicked.connect(lambda: self._set_background(""))
        holder = QWidget(card)
        holder.setLayout(hbox(self.bg_thumb, pick, clear, -1))
        form.add_row("窗口背景图片", holder)
        start = card.grid.count()
        form.check("bg_cover_all", "也铺到侧边栏和标题栏",
                   on_change=lambda _v: self.ctx.settings_changed.emit("bg_cover_all"))
        form.slider("bg_dim", "图片遮罩", 40, 100, 5, lambda v: f"{v:.0f}%",
                    on_change=lambda _v: self.ctx.settings_changed.emit("bg_dim"))
        form.slider("bg_side_opacity", "侧边栏和标题栏不透明度", 0, 100, 5, lambda v: f"{v:.0f}%",
                    on_change=lambda _v: self.ctx.settings_changed.emit("bg_side_opacity"))
        form.slider("bg_card_opacity", "卡片不透明度", 0, 100, 5, lambda v: f"{v:.0f}%",
                    on_change=lambda _v: self.ctx.settings_changed.emit("bg_card_opacity"))
        form.hint("所有页面共用这一张图。遮罩管图本身压多暗，两个不透明度管底色透出多少图：越小图越清楚，字越不好认。")
        #: 选了图片才出现的那一组
        self.bg_rows = form.widgets_since(start)
        self._show_background()

        self.lang_combo = Combo(card)
        for code, name in UI_LANGUAGES:
            self.lang_combo.addItem(f"{code} {name}", code)
        self.lang_combo.setCurrentIndex(max(0, self.lang_combo.findData(current_language())))
        self.lang_combo.currentIndexChanged.connect(self._on_lang_change)
        form.add_row("界面语言", self.lang_combo, stretch=False)
        self.body.addWidget(card)

    def _pick_background(self) -> None:
        path = pick_image(self.ctx, self)
        if path:
            self._set_background(path)

    def _set_background(self, path: str) -> None:
        self.ctx.settings.bg_image = path
        self.ctx.schedule_save()
        self.ctx.settings_changed.emit("bg_image")
        self._show_background()

    def _show_background(self) -> None:
        """没选图片时只留「选择图片」；选了才露出缩略图、清除和下面这组调节项。"""
        path = str(self.ctx.settings.bg_image or "")
        thumb = QPixmap(path) if path else QPixmap()
        has = not thumb.isNull()
        self.bg_thumb.setVisible(has)
        self.bg_clear.setVisible(has)
        for widget in self.bg_rows:
            widget.setVisible(has)
        if has:
            self.bg_thumb.setPixmap(_rounded(thumb, self.bg_thumb.size(), 8))
            self.bg_pick.setText(tr("换一张…"))
        else:
            self.bg_pick.setText(tr("选择图片…"))

    # ---------- 关于：日志级别 / 数据目录 / 版本 / 社群 ----------
    def _build_about(self) -> None:
        card = Card("关于", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.combo("log_level", "日志级别",
                   [(level, level) for level in ("DEBUG", "INFO", "WARNING", "ERROR")],
                   translate=False, width=180)

        open_data = QPushButton(tr("打开数据目录"), card)
        open_data.clicked.connect(lambda: self.ctx.open_path(data_dir()))
        open_logs = QPushButton(tr("打开日志"), card)
        open_logs.clicked.connect(lambda: self.ctx.open_path(logs_dir()))
        wizard = QPushButton(tr("首次设置向导"), card)
        wizard.clicked.connect(self.ctx.wizard_requested)
        diag = QPushButton(tr("导出诊断包"), card)
        diag.setToolTip(tr("把版本、设备和日志打成一个 zip，方便发给开发者排查。密钥、用户名和词表内容已去掉；发出前可以先解压看一眼。"))  # noqa: E501
        diag.clicked.connect(self._export_diagnostics)
        holder = QWidget(card)
        holder.setLayout(hbox(open_data, open_logs, diag, wizard, -1))
        form.add_full(holder)
        version = _SecretLabel(f"LCSAY v{__version__} · AGPL-3.0 · Qwen3-ASR + Index-Translate",
                               card)
        version.setProperty("role", "hint")
        version.unlocked.connect(self._unlock_dev)
        form.add_full(version)
        # 项目主页：GitHub 的猫头。深色主题用白的、浅色用深灰的（白图在浅色按钮上会糊）
        self.home_btn = QPushButton(tr("项目主页"), card)
        self.home_btn.setIconSize(QSize(18, 18))
        self.home_btn.clicked.connect(lambda: webbrowser.open(PROJECT_URL))
        update = QPushButton(tr("检查更新"), card)
        update.clicked.connect(self.ctx.update_check_requested)
        holder = QWidget(card)
        community = [self._link_button(name, value, card)
                     for name, value in (("QQ 交流群", QQ_GROUP), ("Discord", DISCORD_URL))
                     if value]                  # 还没有群号 / 链接就不显示
        holder.setLayout(hbox(self.home_btn, *community, update, -1))
        form.add_full(holder)
        self._on_theme(self.ctx.tokens)
        self.body.addWidget(card)
        self._build_dev_card()

    def _build_dev_card(self) -> None:
        """测试通道：平时看不见，版本号连点 7 次才出现。"""
        card = self.dev_card = Card("测试通道", parent=self)
        form = FormBuilder(self.ctx, card.grid, card)
        form.check("update_drafts", "检查更新时包含草稿版本")
        form.entry("update_token", "GitHub token", password=True, width=320)
        form.hint("草稿只有仓库有写权限的账号才看得到，其他人的软件连不上。token 只发给 GitHub，只选这一个仓库，权限给 Contents: 读写（只读看不到草稿）。")  # noqa: E501
        off = QPushButton(tr("关闭测试通道"), card)
        off.clicked.connect(self._lock_dev)
        holder = QWidget(card)
        holder.setLayout(hbox(off, -1))
        form.add_full(holder)
        card.setVisible(bool(self.ctx.settings.dev_unlocked))
        self.body.addWidget(card)

    def _unlock_dev(self) -> None:
        self.ctx.settings.dev_unlocked = True
        self.ctx.schedule_save()
        self.dev_card.setVisible(True)

    def _lock_dev(self) -> None:
        s = self.ctx.settings
        s.dev_unlocked = s.update_drafts = False
        self.ctx.schedule_save()
        self.dev_card.setVisible(False)

    def _export_diagnostics(self) -> None:
        """选个位置，把诊断包写出去，然后在资源管理器里指给用户看。"""
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出诊断包"), str(Path.home() / "Desktop" / diagnostics.default_filename()),
            f"{tr('诊断包')} (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            saved = diagnostics.build_bundle(path, self.ctx.settings)
        except Exception as exc:  # noqa: BLE001
            self.ctx.flash(tr("导出诊断包失败：{err}", err=str(exc)))
            return
        self.ctx.flash(tr("诊断包已保存：{name}", name=saved.name))
        self.ctx.open_path(saved.parent)

    def _link_button(self, name: str, value: str, parent: QWidget) -> QPushButton:
        """网址就打开；群号就复制。"""
        button = QPushButton(tr(name), parent)
        button.setToolTip(value)
        if value.startswith("https://"):
            button.clicked.connect(lambda: webbrowser.open(value))
        else:
            button.clicked.connect(lambda: self._copy(value))
        return button

    def _copy(self, value: str) -> None:
        QApplication.clipboard().setText(value)
        self.ctx.flash(tr("已复制 {value}", value=value))

    def _on_scale(self, value: float) -> None:
        self.ctx.settings.ui_scale = value
        self.ctx.schedule_save()

    def _on_theme(self, tokens: Tokens) -> None:
        name = "github.png" if tokens.is_dark else "github-dark.png"
        self.home_btn.setIcon(QIcon(str(asset_path(name))))
        combo = getattr(self, "theme_combo", None)
        if combo is not None and combo.currentData() != tokens.name:
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(tokens.name)))
            combo.blockSignals(False)

    def _on_lang_change(self, _index: int) -> None:
        """换界面语言：存盘 + 重建页面（不用重启）。"""
        code = str(self.lang_combo.currentData() or "zh")
        s = self.ctx.settings
        if code == s.ui_lang == current_language():
            return
        # 第一次选界面语言：顺手把三条通道的语言对定下来（之后再换不会覆盖用户改过的）
        s.apply_first_run_languages(code)
        s.ui_lang = set_language(code)
        self.ctx.schedule_save()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)   # 整个界面重建要一两秒
        try:
            self.ctx.rebuild_requested.emit()
        finally:
            QApplication.restoreOverrideCursor()
