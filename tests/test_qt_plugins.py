"""插件页：列出、开关、改配置写回 config.json。"""

from __future__ import annotations

import json
import shutil

import pytest

pytest.importorskip("PySide6")

from lcsay.i18n import current_language, set_language
from lcsay.plugins import PluginHost
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.pages import PAGES, build_page


class FakeEngine:
    def __init__(self, root, ctx):
        self.plugins = PluginHost(root=root, enabled=lambda: {
            x for x in ctx.settings.plugins_enabled.split(",") if x})


@pytest.fixture()
def ctx(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    yield AppContext(Settings(ui_lang="zh"))
    set_language(previous)


def test_page_toggle_and_config(qtbot, ctx, tmp_path):
    root = tmp_path / "plugins"
    d = root / "demo"
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps({
        "id": "demo", "name": "演示", "version": "1", "api": 1,
        "settings": [{"key": "word", "label": "词", "type": "text", "default": "a"},
                     {"key": "mode", "label": "模式", "type": "choice",
                      "choices": [["x", "X"], ["y", "Y"]], "default": "x"}]}), encoding="utf-8")
    (d / "main.py").write_text("def register(api):\n    pass\n", encoding="utf-8")
    ctx.engine = FakeEngine(root, ctx)
    spec = next(s for s in PAGES if s.key == "plugins")
    page = build_page(ctx, spec)
    qtbot.addWidget(page)
    from PySide6.QtWidgets import QLineEdit

    from lcsay.ui.widgets.controls import Combo, ToggleSwitch
    switch = next(w for w in page.findChildren(ToggleSwitch))       # 列表里这一行的开关
    switch.setChecked(True)
    assert ctx.settings.plugins_enabled == "demo"
    assert ctx.engine.plugins.loaded_ids() == ["demo"]
    page.open_detail("demo")                                         # 点进去才有配置项
    edit = next(w for w in page.detail_view.findChildren(QLineEdit))   # 列表页还有粘链接的输入框
    edit.setText("hello")
    edit.editingFinished.emit()
    combo = next(w for w in page.detail_view.findChildren(Combo))
    combo.setCurrentIndex(1)
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    assert cfg == {"word": "hello", "mode": "y"}
    shutil.rmtree(d)
