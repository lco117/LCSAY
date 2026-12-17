import json
import time

import pytest

from lcsay.plugins import PluginHost, read_manifest


def make(root, pid="demo", api=1, entry="main.py", body=None):
    d = root / pid
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps(
        {"id": pid, "name": "Demo", "version": "1", "api": api, "entry": entry}), encoding="utf-8")
    (d / "main.py").write_text(body or (
        "got=[]\n"
        "def register(api):\n"
        "    api.on_text(lambda t,c: got.append((t,c)))\n"
        "    api.notify('hi')\n"), encoding="utf-8")
    return d


def host(root, enabled, notes=None):
    return PluginHost(notify=(notes.append if notes is not None else None), root=root,
                      enabled=lambda: set(enabled))


def test_only_enabled_plugins_load(tmp_path):
    make(tmp_path)
    h = host(tmp_path, [])
    assert h.load_enabled() == [] and h.loaded_ids() == []
    assert [m.id for m in h.discover()] == ["demo"]


def test_load_deliver_and_unload(tmp_path):
    make(tmp_path)
    notes = []
    h = host(tmp_path, ["demo"], notes)
    assert h.load_enabled() == ["demo"]
    assert h.load_enabled() == []                     # 幂等
    got = h._loaded["demo"].module.got
    h.dispatch("asr", {"text": "你好", "channel": "mic"})
    for _ in range(100):
        if got:
            break
        time.sleep(0.02)
    assert got == [("你好", "mic")]
    assert "[demo] hi" in notes
    h._enabled = lambda: set()
    h.load_enabled()
    assert h.loaded_ids() == []
    h.close()


def test_bad_manifests_are_rejected_without_import(tmp_path):
    make(tmp_path, "wrongapi", api=9)
    make(tmp_path, "escape", entry="../x.py")
    make(tmp_path, "crash", body="raise RuntimeError('boom')\n")
    assert "不兼容" in read_manifest(tmp_path / "wrongapi").error
    assert "外面" in read_manifest(tmp_path / "escape").error
    notes = []
    h = host(tmp_path, ["wrongapi", "escape", "crash"], notes)
    assert h.load_enabled() == []                     # 崩溃的插件不带倒宿主
    assert any("crash" in n for n in notes)


def test_open_uri_whitelist(tmp_path):
    h = host(tmp_path, [])
    assert h.open_uri("file:///c:/windows/system32/calc.exe") is False
    assert h.open_uri("javascript:alert(1)") is False


def test_dispatch_only_asr_text(tmp_path):
    make(tmp_path)
    h = host(tmp_path, ["demo"])
    h.load_enabled()
    h.dispatch("level", {"text": "x"})
    h.dispatch("asr", {"text": "  ", "channel": "mic"})
    h.dispatch("asr", {"text": "点歌 a", "channel": "speaker"})
    for _ in range(40):
        if h._loaded["demo"].module.got:
            break
        time.sleep(0.05)
    assert h._loaded["demo"].module.got == [("点歌 a", "speaker")]
    h.close()


def test_plugin_status_rows_are_cleaned_and_errors_contained(tmp_path):
    make(tmp_path, body=(
        "def register(api):\n"
        "    api.on_status(lambda: [{'name':'连接','state':'ok','text':'通'},"
        "{'name':'x','state':'weird'}, 'junk'])\n"))
    h = host(tmp_path, ["demo"])
    h.load_enabled()
    assert h.has_status("demo")
    rows = h.check_status("demo")
    assert [r["state"] for r in rows] == ["ok", "warn"]            # 乱写的状态当 warn，非字典丢掉
    make(tmp_path, pid="boom", body=(
        "def register(api):\n"
        "    api.on_status(lambda: 1 / 0)\n"))
    h2 = host(tmp_path, ["boom"])
    h2.load_enabled()
    out = h2.check_status("boom")
    assert out and out[0]["state"] == "bad"                        # 插件自查崩了不影响主程序
    assert h2.check_status("nope") == [] and not h2.has_status("nope")


def test_plugin_board_variables_are_namespaced_and_fault_tolerant(tmp_path):
    from lcsay import board

    make(tmp_path, pid="songreq", body=(
        "def register(api):\n"
        "    api.board_variables('点歌', [('lyric_now', '当前歌词'), ('Bad-Key', 'x')],\n"
        "                        lambda ctx: {'lyric_now': ctx['song'] + '!'})\n"))
    make(tmp_path, pid="boom", body=(
        "def register(api):\n"
        "    api.board_variables('炸', [('a', 'A')], lambda ctx: 1 / 0)\n"))
    h = host(tmp_path, ["songreq", "boom"])
    h.load_enabled()
    groups = dict(h.board_groups())
    assert groups["点歌"] == [("songreq_lyric_now", "当前歌词")]       # 不合规的键被丢掉
    got = h.board_values({"song": "晴天"})
    assert got["songreq_lyric_now"] == "晴天!" and got["boom_a"] == ""   # 出错的只丢自己
    line = ["{songreq_lyric_now}", "{songreq_missing}", "{nope_x}"]
    assert board.render(line, got).split("\n") == ["晴天!", "{songreq_missing}", "{nope_x}"]
    assert board.render(["{songreq_lyric_now}"], {"songreq_lyric_now": ""}) == "—"


def test_plugin_list_card_api(tmp_path):
    from lcsay.plugins import PluginHost, read_manifest  # noqa: F401
    host = PluginHost(root=tmp_path, enabled=lambda: {"lst"})
    d = tmp_path / "lst"
    d.mkdir()
    (d / "plugin.json").write_text('{"id":"lst","name":"l","api":1,"entry":"main.py"}',
                                   encoding="utf-8")
    (d / "main.py").write_text(
        "rows=[{'id':'a','text':'甲'},{'id':'b','text':'乙'}]\n"
        "def register(api):\n"
        "  def drop(i):\n"
        "    rows[:] = [r for r in rows if r['id'] != i]\n"
        "  api.on_list('队列', lambda: list(rows), drop)\n",
        encoding="utf-8")
    host.load_enabled()
    assert host.list_titles("lst") == ["队列"]
    assert [r["text"] for r in host.list_items("lst", "队列")] == ["甲", "乙"]
    host.list_remove("lst", "队列", "a")
    assert [r["id"] for r in host.list_items("lst", "队列")] == ["b"]
    host.close()


def test_plugin_action_card_api(tmp_path):
    from lcsay.plugins import PluginHost
    host = PluginHost(root=tmp_path, enabled=lambda: {"act"})
    d = tmp_path / "act"
    d.mkdir()
    (d / "plugin.json").write_text('{"id":"act","name":"a","api":1,"entry":"main.py"}',
                                   encoding="utf-8")
    (d / "main.py").write_text(
        "def register(api):\n"
        "  api.on_actions('配置', lambda: [{'id':'go','label':'走','text':'说明',"
        "'confirm':'确定？',"
        "'choices':[['a','甲'],['b','乙']]}, {'bad': 1}],\n"
        "                 lambda i, c: i + ':' + c)\n",
        encoding="utf-8")
    host.load_enabled()
    assert host.action_titles("act") == ["配置"]
    rows = host.action_items("act", "配置")
    assert len(rows) == 1 and rows[0]["choices"] == [("a", "甲"), ("b", "乙")]
    assert host.action_run("act", "配置", "go", "b") == "go:b"
    assert host.action_titles("nope") == [] and host.action_run("nope", "配置", "x") == ""
    host.close()


def test_plugin_download_and_report_api(tmp_path, monkeypatch):
    from lcsay import downloader
    from lcsay.plugins import PluginHost
    host = PluginHost(root=tmp_path, enabled=lambda: {"dl"})
    d = tmp_path / "dl"
    d.mkdir()
    (d / "plugin.json").write_text('{"id":"dl","name":"d","api":1,"entry":"main.py"}',
                                   encoding="utf-8")
    (d / "main.py").write_text(
        "def register(api):\n"
        "  global A\n"
        "  A = api\n"
        "  api.on_actions('t', lambda: [], lambda i, c: (api.report('进行中'), 'ok')[1])\n",
        encoding="utf-8")
    host.load_enabled()
    api = host._loaded["dl"].api
    seen = {}

    def fake(urls, target, **kw):
        seen.update(urls=list(urls), target=target, **kw)
        return target

    monkeypatch.setattr(downloader, "download_file", fake)
    api.download("https://github.com/a/b/c.bin", d / "c.bin", size=3, sha256="0" * 64)
    assert seen["urls"][-1] == "https://github.com/a/b/c.bin" and seen["size"] == 3
    with pytest.raises(ValueError):
        api.download("http://github.com/a", d / "c.bin", size=3, sha256="0" * 64)
    with pytest.raises(ValueError):
        api.download("https://github.com/a", tmp_path / "evil.bin", size=3, sha256="0" * 64)
    assert host.action_run("dl", "t", "x") == "ok" and host.action_progress("dl") == "进行中"
    host.close()
