"""「导出 / 导入设置」卡片（通用与关于页）。规则见 `lcsay.settings_io`。"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QPushButton, QWidget

from ... import settings_io
from ...i18n import tr
from ...paths import data_dir
from ..context import AppContext
from ..forms import Card, FormBuilder, hbox

log = logging.getLogger("ui.settings")


def _filter() -> str:
    return f"{tr('LCSAY 设置')} (*.json)"


def export_settings(ctx: AppContext, parent: QWidget) -> Path | None:
    name = Path.home() / "Desktop" / settings_io.default_name()
    chosen, _ = QFileDialog.getSaveFileName(parent, tr("导出设置"), str(name), _filter())
    if not chosen:
        return None
    path = Path(chosen)
    if not path.suffix:
        path = path.with_name(path.name + settings_io.SUFFIX)
    try:
        settings_io.write(path, ctx.settings)
    except OSError as exc:
        log.warning("导出设置失败：%s", exc)
        ctx.flash(tr("导出失败：{err}", err=str(exc)))
        return None
    ctx.flash(tr("设置已导出：{name}", name=path.name))
    ctx.open_path(path.parent)
    return path


def import_settings(ctx: AppContext, parent: QWidget) -> None:
    chosen, _ = QFileDialog.getOpenFileName(parent, tr("导入设置"), str(Path.home() / "Desktop"),
                                            _filter())
    if chosen:
        offer(ctx, Path(chosen))


def offer(ctx: AppContext, path: Path) -> None:
    """先说清楚会换掉什么，点了才换。"""
    host = ctx.host
    if host is None:
        return
    try:
        incoming = settings_io.read(path, ctx.settings)
    except settings_io.SettingsFileError as exc:
        host.choice("导入设置", str(exc), [("知道了", True, "primary")])
        return
    if not incoming.changed:
        host.choice("导入设置", "里面的设置和现在的一样，不用导入。", [("知道了", True, "primary")])
        return

    def answered(yes: object) -> None:
        if yes:
            take(ctx, incoming)

    host.choice("导入设置", describe(incoming),
                [("取消", False, ""), ("导入并重启", True, "primary")], answered)


def describe(incoming: settings_io.Incoming) -> str:
    lines = []
    if incoming.exported_at:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(incoming.exported_at))
        lines.append(tr("这份设置是 {when} 从 LCSAY {app} 导出的。", when=when,
                        app=incoming.app or "?"))
    lines.append(tr("有 {n} 项和现在不一样，会换成文件里的。麦克风、播放设备、窗口位置、识别模型和密钥保持这台电脑现在的。",  # noqa: E501
                    n=len(incoming.changed)))
    for label, host in incoming.moved:
        lines.append(tr("{what}的服务地址会换成 {host}，密钥要重新填。不认识这个地址就别导入。",
                        what=tr(label), host=host))
    lines.append(tr("现在的设置会先存一份在数据目录：{name}。想换回来，把它再导入一次。",
                    name=settings_io.UNDO_NAME))
    return "\n\n".join(lines)


def take(ctx: AppContext, incoming: settings_io.Incoming) -> bool:
    """存一份现在的，再换上去、重启。留底没存成就不动。"""
    try:
        ctx.settings.save(data_dir() / settings_io.UNDO_NAME)
    except Exception as exc:                    # noqa: BLE001
        log.warning("导入前留底失败：%s", exc)
        ctx.flash(tr("导入失败：{err}", err=str(exc)))
        return False
    settings_io.apply(ctx.settings, incoming)
    ctx.save_now()
    log.info("导入了 %d 项设置，重启生效", len(incoming.changed))
    ctx.restart_requested.emit()
    return True


def backup_card(ctx: AppContext, parent: QWidget) -> Card:
    card = Card("导出和导入设置", parent=parent)
    form = FormBuilder(ctx, card.grid, card)
    save = QPushButton(tr("导出设置…"), card)
    save.clicked.connect(lambda: export_settings(ctx, card))
    load = QPushButton(tr("导入设置…"), card)
    load.clicked.connect(lambda: import_settings(ctx, card))
    holder = QWidget(card)
    holder.setLayout(hbox(save, load, -1))
    form.add_full(holder)
    form.hint("换电脑或重装时用。带走语言、热键、字幕样式、热词、常用语、场景、气泡看板等；不带密钥、设备、会话历史和音效文件。文件里有你的热词和常用语，发给别人前先看一眼。")
    return card
