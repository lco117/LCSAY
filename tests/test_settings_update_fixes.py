"""设置、更新与打包相关的修复。"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from conftest import ROOT

from lcsay.settings import ENGINE_LOCAL, ENGINE_OPENAI, Settings
from lcsay.update import UpdateError, Updater


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))


# ---------------------------------------------------------------- 设置
def test_wizard_done_configs_never_get_languages_reset():
    old = Settings.from_dict({"config_version": 4, "wizard_done": True, "target_lang": "ko"})
    assert old.langs_init is True
    assert old.apply_first_run_languages("zh") is False and old.target_lang == "ko"


def test_remote_endpoint_survives_a_restart_while_local_is_on(tmp_path):
    s = Settings()
    s.apply_engine_preset(ENGINE_OPENAI)
    s.base_url, s.model, s.api_key = "https://my.gateway/v1", "my-model", "sk-secret"
    s.apply_engine_preset(ENGINE_LOCAL)
    path = s.save(tmp_path / "config.json")
    if os.name == "nt":
        assert "sk-secret" not in path.read_text("utf-8")
    back = Settings.load(path)
    back.restore_remote_endpoint()
    assert (back.engine, back.base_url, back.model, back.api_key) == (
        ENGINE_OPENAI, "https://my.gateway/v1", "my-model", "sk-secret")


@pytest.mark.parametrize("content", [
    b'{"config_version": "abc", "target_lang": "ko"}',
    "{\"hotwords\": \"中文\"}".encode("gbk"),
    b'[1, 2, 3]', b"{broken",
])
def test_broken_config_never_crashes_and_is_kept(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_bytes(content)
    loaded = Settings.load(path)
    assert isinstance(loaded, Settings)
    loaded.save(path)
    if content.startswith(b'{"config_version"'):
        assert loaded.target_lang == "ko"              # 其它项照常读
    elif content != b"[1, 2, 3]":
        assert (tmp_path / "config.json.bad").read_bytes() == content


def test_config_with_bom_is_read(tmp_path):
    path = tmp_path / "config.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"target_lang": "ko"}).encode())
    assert Settings.load(path).target_lang == "ko"


@pytest.mark.skipif(os.name != "nt", reason="ACL 只在 Windows 上收紧")
def test_acl_stays_tight_after_saving_again(tmp_path):
    path = tmp_path / "config.json"
    Settings().save(path)
    Settings().save(path)
    out = subprocess.run(["icacls", str(path)], capture_output=True, check=True).stdout
    assert b"(I)" not in out, out


# ---------------------------------------------------------------- 更新
def _updater(**kw) -> Updater:
    base = {"check_updates": True, "update_repo": "o/r", "update_token": "",
            "update_mirror": "none", "update_home": "none", "update_trust_proxy": False,
            "update_allow_unsigned": False}
    settings = SimpleNamespace(**{**base, **kw})
    return Updater(lambda: settings, current_version="1.0.0")


def test_manual_check_works_with_automatic_checks_off(monkeypatch):
    updater = _updater(check_updates=False)
    asked: list[str] = []

    def get(url, timeout=10.0):
        asked.append(url)
        raise UpdateError("到这里说明真的去查了")

    monkeypatch.setattr(updater, "_get_json", get)
    assert updater.check() is None and not asked
    with pytest.raises(UpdateError):
        updater.check(manual=True)


@pytest.mark.skipif(sys.platform != "win32", reason="自动更新只在 Windows 上跑")
def test_single_file_build_never_replaces_itself(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_MEI1"), raising=False)
    updater = _updater()
    info = SimpleNamespace(sig_asset=object(), trusted=True)
    assert updater.can_auto_install(info) is False
    with pytest.raises(UpdateError, match="单文件"):
        updater.apply(tmp_path / "x.zip")


# ---------------------------------------------------------------- 日志级别
def test_log_level_setting_is_applied():
    from lcsay.logsetup import set_level

    previous = logging.getLogger().level
    try:
        set_level("ERROR")
        assert logging.getLogger().level == logging.ERROR
        set_level("nonsense")
        assert logging.getLogger().level == logging.INFO
    finally:
        logging.getLogger().setLevel(previous)


# ---------------------------------------------------------------- 打包冒烟
def test_packaging_smoke_waits_for_the_windowed_exe():
    for name in ("scripts/build_exe.ps1", "scripts/build_portable.ps1"):
        text = (ROOT / name).read_text("utf-8-sig")
        assert "-Wait -PassThru" in text and "--smoke-ui" in text, name
    action = (ROOT / ".github/actions/build-win/action.yml").read_text("utf-8")
    assert ".\\dist\\LCSAY\\LCSAY.exe" not in action     # 直接调用不等窗口程序退出


def test_smoke_ui_flag_starts_and_quits(tmp_path):
    env = {**os.environ, "LCSAY_HOME": str(tmp_path), "QT_QPA_PLATFORM": "offscreen"}
    done = subprocess.run([sys.executable, "-m", "lcsay", "--smoke-ui"], env=env,
                          cwd=ROOT, capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


# ---------------------------------------------------------------- 界面流程
def test_background_dialog_returns_after_being_displaced(qtbot):
    from PySide6.QtWidgets import QLabel, QWidget

    from lcsay.ui.dialogs.host import OverlayHost

    parent = QWidget()
    qtbot.addWidget(parent)
    host = OverlayHost(parent)

    def titles() -> list[str]:
        return [w.text() for w in host.card.findChildren(QLabel)] if host.card else []

    host.when_free(lambda: host.choice("更新确认", "", [("好", True, "primary")]))
    host.choice("别的提示", "", [("好", True, "primary")])
    assert "别的提示" in titles()
    host.close_card()
    qtbot.waitUntil(lambda: any("更新确认" in t for t in titles()), timeout=2000)


class FakeEngine:
    def __init__(self) -> None:
        self.asr: object | None = object()
        self.log: list[str] = []
        self.asr_info = {"backend": "cpu"}

    def unload(self):
        self.log.append("unload")
        self.asr = None

    def load(self):
        self.log.append("load")
        self.asr = object()
        return {"ok": True, "backend": "cpu"}

    def speaker_active(self):
        return False


def _controllers(monkeypatch):
    from lcsay.ui.context import AppContext
    from lcsay.ui.controllers import ensure_controllers

    monkeypatch.setattr("lcsay.ui.controllers.model_status",
                        lambda *_a: {"present": True, "size_label": "1", "path": "p"})
    ctx = AppContext(Settings(ui_lang="zh"))
    ctx.engine = FakeEngine()
    models, _speaker = ensure_controllers(ctx)
    return ctx, models


def _join(name: str) -> None:
    import threading

    for thread in threading.enumerate():
        if thread.name == name:
            thread.join(timeout=5)


def test_reload_button_really_reloads(qtbot, monkeypatch):
    ctx, models = _controllers(monkeypatch)
    models.start_load()
    _join("model-load")
    assert ctx.engine.log == ["unload", "load"]


def test_backend_change_during_loading_is_applied_afterwards(qtbot, monkeypatch):
    ctx, models = _controllers(monkeypatch)
    ctx.engine.asr = None
    models.loading = True
    models.unload_for_backend_change()
    assert ctx.engine.log == []
    ctx.engine.asr = object()                            # 那次加载完成了（旧后端）
    models._on_loaded({"backend": "vulkan"})
    _join("model-load")
    assert ctx.engine.log == ["unload", "load"]
