"""官方插件目录：清单验签、散列对不上不装、更新保留用户配置、坏包拒绝。"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
from signing_helpers import SECRET, SECRET_2, sign_payload, trusted_entry

from lcsay import plugin_store
from lcsay import update as update_mod
from lcsay.plugin_store import Entry, Store, StoreError


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "sign_plugins.py"
    spec = importlib.util.spec_from_file_location("sign_plugins_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_plugin(source: Path, pid="demo", version="1.0.0"):
    folder = source / pid
    (folder / "tests").mkdir(parents=True, exist_ok=True)
    (folder / "plugin.json").write_text(json.dumps({
        "id": pid, "name": "演示", "version": version, "api": 1, "entry": "main.py",
        "description": "d"}), encoding="utf-8")
    (folder / "main.py").write_text("def register(api):\n    pass\n", encoding="utf-8")
    (folder / "tests" / "t.py").write_text("x", encoding="utf-8")
    (folder / "config.json").write_text("{}", encoding="utf-8")
    return folder


@pytest.fixture
def published(tmp_path, monkeypatch):
    """一份签好名的发布目录 + 只认测试钥匙的客户端。"""
    keyid, value = trusted_entry(SECRET)
    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {keyid: value})
    monkeypatch.setenv("LCSAY_SIGNING_KEY", SECRET)
    source = tmp_path / "src"
    _make_plugin(source)
    out = tmp_path / "dist"
    assert _script().main([str(source), "--out", str(out)]) == 0
    return source, out


def _store(tmp_path, out, **kw):
    def fetch(name, cap):
        data = (out / name).read_bytes()
        if len(data) > cap:                      # 和真下载一样：超过上限就不收
            raise StoreError(f"{name} 超过上限")
        return data
    return Store(tmp_path / "plugins", fetch=fetch, **kw)


def test_catalog_lists_signed_plugins_and_skips_dev_files(published, tmp_path):
    _src, out = published
    entries = _store(tmp_path, out).catalog()
    assert [(e.id, e.version) for e in entries] == [("demo", "1.0.0")]
    with zipfile.ZipFile(out / "demo-1.0.0.zip") as z:
        assert sorted(z.namelist()) == ["main.py", "plugin.json"]    # 没有 tests、config.json


def test_install_then_update_keeps_user_config(published, tmp_path):
    source, out = published
    store = _store(tmp_path, out)
    entry = store.catalog()[0]
    assert plugin_store.status(entry, store.installed()) == "new"
    store.install(entry)
    assert store.installed() == {"demo": "1.0.0"}
    (tmp_path / "plugins" / "demo" / "config.json").write_text('{"k": 1}', encoding="utf-8")
    _make_plugin(source, version="1.1.0")
    _script().main([str(source), "--out", str(out)])
    newer = store.catalog()[0]
    assert plugin_store.status(newer, store.installed()) == "update"
    store.install(newer)
    assert store.installed() == {"demo": "1.1.0"}
    assert json.loads((tmp_path / "plugins" / "demo" / "config.json").read_text()) == {"k": 1}
    assert not any(p.name.endswith(".old") or p.name.startswith(".incoming")
                   for p in (tmp_path / "plugins").iterdir())
    assert plugin_store.status(newer, store.installed()) == "current"


def test_catalog_with_a_bad_or_foreign_signature_is_refused(published, tmp_path):
    _src, out = published
    payload = (out / "plugins.json").read_bytes()
    forged = sign_payload(payload, SECRET_2)                       # 别的钥匙签的
    with pytest.raises(StoreError):
        plugin_store.parse_catalog(payload, forged)
    with pytest.raises(StoreError):                                # 内容被改过
        plugin_store.parse_catalog(payload + b" ", (out / "plugins.json.sig").read_text())


def test_update_sums_cannot_pose_as_a_plugin_catalog(tmp_path, monkeypatch):
    keyid, value = trusted_entry(SECRET)
    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {keyid: value})
    sums = ("# lcsay-version: 1.2.0\n" + "ab" * 32 + "  LCSAY-1.2.0-win64.zip\n").encode()
    with pytest.raises(StoreError):
        plugin_store.parse_catalog(sums, sign_payload(sums, SECRET))


def test_tampered_zip_is_not_installed(published, tmp_path):
    _src, out = published
    store = _store(tmp_path, out)
    entry = store.catalog()[0]
    (out / entry.file).write_bytes((out / entry.file).read_bytes() + b"x")
    with pytest.raises(StoreError):
        store.install(entry)
    assert store.installed() == {}


def test_package_that_disagrees_with_catalog_or_escapes_is_refused(published, tmp_path):
    _src, out = published
    store = _store(tmp_path, out)
    entry = store.catalog()[0]
    # 清单说 1.0.0，包里却是别的 id：拒绝
    other = tmp_path / "other"
    _make_plugin(other, pid="evil")
    data = tmp_path / "evil.zip"
    _script().pack(other / "evil", data)
    import hashlib
    raw = data.read_bytes()
    lie = Entry("demo", "演示", "1.0.0", "", "evil.zip", hashlib.sha256(raw).hexdigest(), len(raw))
    (out / "evil.zip").write_bytes(raw)
    with pytest.raises(StoreError):
        store.install(lie)
    # 路径穿越
    bad = out / "slip.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../escape.txt", "x")
    raw = bad.read_bytes()
    slip = Entry("demo", "演示", "1.0.0", "", "slip.zip", hashlib.sha256(raw).hexdigest(), len(raw))
    with pytest.raises(StoreError):
        store.install(slip)
    assert store.installed() == {} and not (tmp_path / "plugins" / "escape.txt").exists()
    assert entry.id == "demo"


def test_entries_with_a_bad_shape_or_other_api_are_skipped(monkeypatch):
    keyid, value = trusted_entry(SECRET)
    monkeypatch.setattr(update_mod, "TRUSTED_KEYS", {keyid: value})
    good = {"id": "ok", "name": "n", "version": "1", "api": 1, "file": "ok-1.zip",
            "sha256": "a" * 64, "size": 10}
    catalog = {"format": plugin_store.CATALOG_FORMAT, "plugins": [
        good, {**good, "id": "future", "api": 2}, {**good, "id": "x", "file": "../x.zip"},
        {**good, "id": "y", "sha256": "zz"}, {**good, "id": "ok"}]}
    raw = json.dumps(catalog).encode()
    assert [e.id for e in plugin_store.parse_catalog(raw, sign_payload(raw, SECRET))] == ["ok"]


def test_plugins_page_shows_status_rows_for_a_loaded_plugin(qtbot, tmp_path):
    import json as _json
    from types import SimpleNamespace

    from PySide6.QtWidgets import QLabel

    from lcsay.plugins import PluginHost
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.plugins import PluginsPage

    folder = tmp_path / "demo"
    folder.mkdir()
    (folder / "plugin.json").write_text(_json.dumps(
        {"id": "demo", "name": "演示", "version": "1", "api": 1, "entry": "main.py"}),
        encoding="utf-8")
    (folder / "main.py").write_text(
        "def register(api):\n"
        "    api.on_status(lambda: [{'name': '连接', 'state': 'ok', 'text': '通了'}])\n",
        encoding="utf-8")
    host = PluginHost(root=tmp_path, enabled=lambda: {"demo"})
    host.load_enabled()
    ctx = AppContext(Settings(plugins_enabled="demo"))
    ctx.engine = SimpleNamespace(plugins=host)
    page = PluginsPage(ctx, next(p for p in PAGES if p.key == "plugins"))
    qtbot.addWidget(page)
    page.show()
    assert page.other_rows.count() == 1 and not page._status_boxes  # 状态点进去才有
    page.open_detail("demo")
    qtbot.waitUntil(lambda: not page._checking, timeout=5000)
    box = page._status_boxes["demo"]
    chips = [label for label in box.findChildren(QLabel) if "连接" in label.text()]
    assert chips and "通了" not in chips[0].text()        # 行里只有名字
    assert "通了" in chips[0].toolTip()                   # 具体情况悬浮才显示
    assert box._again.isEnabled()
    page.back()
    assert page.current == "" and page.list_view.isVisible()
    host.close()


def test_install_url_rules(tmp_path, monkeypatch):
    import io
    import zipfile

    from lcsay import plugin_store as ps

    def package(pid):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{pid}/plugin.json",
                       f'{{"id":"{pid}","name":"x","version":"1","api":1,"entry":"main.py"}}')
            z.writestr(f"{pid}/main.py", "def register(api):\n    pass\n")
        return buf.getvalue()

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    current = {"data": package("coolplug")}
    monkeypatch.setattr(ps.urllib.request, "urlopen", lambda req, timeout=0: Resp(current["data"]))
    store = ps.Store(tmp_path)
    with pytest.raises(ps.StoreError):
        store.install_url("http://x/a.zip", set())                     # 只收 https
    path = store.install_url("https://x/a.zip", {"songrequest"})
    assert (path / "plugin.json").is_file() and path.name == "coolplug"
    with pytest.raises(ps.StoreError):
        store.install_url("https://x/a.zip", set())                    # 已装过
    current["data"] = package("songrequest")
    with pytest.raises(ps.StoreError):
        store.install_url("https://x/b.zip", {"songrequest"})          # 不能冒用官方 id


def test_plugin_detail_hides_settings_by_show_if_and_flags(qtbot, tmp_path):
    import json as _json
    from types import SimpleNamespace

    from lcsay.plugins import PluginHost
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.plugins import PluginsPage

    folder = tmp_path / "gated"
    folder.mkdir()
    (folder / "plugin.json").write_text(_json.dumps({
        "id": "gated", "name": "门", "version": "1", "api": 1, "entry": "main.py",
        "settings": [
            {"key": "mode", "label": "模式", "type": "choice", "default": "a", "ui": "header",
             "choices": [["a", "甲"], ["b", "乙"]]},
            {"key": "only_a", "label": "仅甲", "type": "bool", "default": True,
             "show_if": {"mode": "a"}},
            {"key": "needs_flag", "label": "要旗标", "type": "text", "default": "",
             "show_if": {"@ok": True}},
        ]}), encoding="utf-8")
    (folder / "main.py").write_text(
        "def register(api):\n"
        "    api.on_flags(lambda: {'ok': api.config().get('mode', 'a') == 'a'})\n"
        "    api.on_list('队列', lambda: [], lambda i: None)\n",
        encoding="utf-8")
    host = PluginHost(root=tmp_path, enabled=lambda: {"gated"})
    host.load_enabled()
    ctx = AppContext(Settings(plugins_enabled="gated"))
    ctx.engine = SimpleNamespace(plugins=host)
    page = PluginsPage(ctx, next(p for p in PAGES if p.key == "plugins"))
    qtbot.addWidget(page)
    page.show()
    page.open_detail("gated")
    from PySide6.QtWidgets import QLabel, QPushButton
    def shown(text):
        return any(w.text() == text and w.isVisible() for w in page.findChildren(QLabel))

    assert shown("仅甲") and shown("要旗标")
    from lcsay.ui.widgets.segment_row import SegmentRow
    seg = page.detail_view.findChild(SegmentRow, "PluginHeader_mode")
    assert seg is not None and not shown("模式")        # 在「启用」旁边，不进配置卡片
    seg.buttons["b"].click()
    assert not shown("仅甲") and not shown("要旗标")      # 改成乙：条件和旗标都不满足
    seg.buttons["a"].click()
    assert shown("仅甲") and shown("要旗标")
    assert [b.text() for b in page.findChildren(QPushButton, "PluginNavTab")][-1] == "队列"
    host.close()
