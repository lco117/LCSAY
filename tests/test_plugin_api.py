"""插件的新接口：事件、OSC、输出、控制、定时器、权限。"""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest

from lcsay import plugin_runtime
from lcsay.plugin_runtime import Bucket, Hotkey, Worker
from lcsay.plugins import EVENTS, PERMISSIONS, PluginHost, read_manifest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plugins"


class FakeServices:
    def __init__(self):
        self.calls = []
        self.bubbles = []
        self.busy = False
        self.osc = 0

    def osc_target(self):
        return "127.0.0.1", 9

    def osc_changed(self):
        self.osc += 1

    def say(self, text):
        self.calls.append(("say", text))

    def bubble_on(self):
        return True

    def try_bubble(self, text):
        if self.busy:
            return False
        self.bubbles.append(text)
        return True

    def speak(self, text):
        self.calls.append(("speak", text))
        return True

    def note(self, who, text):
        self.calls.append(("note", who, text))

    def translate(self, text, source, target):
        return f"{source}>{target}:{text}"

    def control(self, what, **fields):
        self.calls.append((what, fields))

    def state(self):
        return {"mic": False}

    def scenes(self):
        return [{"id": "s1", "name": "游戏", "current": False}]

    def room(self):
        return {"world": "W", "players": ["A"]}


def wait(check, timeout=3.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if check():
            return True
        time.sleep(0.01)
    return False


def make(root, pid="demo", body="def register(api):\n    global A\n    A = api\n",
         permissions=tuple(PERMISSIONS), **more):
    d = root / pid
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps(
        {"id": pid, "name": pid, "version": "1", "api": 1,
         "permissions": list(permissions), **more}), encoding="utf-8")
    (d / "main.py").write_text(body, encoding="utf-8")
    return d


@pytest.fixture
def load(tmp_path):
    hosts = []

    def go(pid="demo", **kw):
        notes = []
        make(tmp_path, pid, **kw)
        h = PluginHost(notify=notes.append, root=tmp_path, enabled=lambda: {pid},
                       services=FakeServices())
        hosts.append(h)
        h.notes = notes
        assert h.load_enabled() == [pid], notes
        return h, h._loaded[pid].module.A
    yield go
    for h in hosts:
        h.close()


def test_undeclared_permission_is_refused(load):
    _h, api = load(permissions=["text"])
    from lcsay.plugins import PluginPermissionError

    for call in (lambda: api.osc_send("/avatar/parameters/A", 1), lambda: api.say("x"),
                 lambda: api.show_bubble("x"), lambda: api.speak("x"), lambda: api.state(),
                 lambda: api.show_subtitle("x"),
                 lambda: api.translate("x", "en"), lambda: api.set_mic(True), lambda: api.room(),
                 lambda: api.hotkey("f8", print), lambda: api.osc_on("/a", print),
                 lambda: api.on("translated", print), lambda: api.on("mute", print)):
        with pytest.raises(PluginPermissionError, match="permissions"):
            call()
    with pytest.raises(ValueError):
        api.on("nope", print)
    assert set(filter(None, EVENTS.values())) <= set(PERMISSIONS)


def test_min_app_and_unknown_permissions(tmp_path):
    ok = read_manifest(make(tmp_path, "old", permissions=["say", "fly"], min_app="1.0.0"))
    assert not ok.error and ok.permissions == ["say"]
    assert "99.0.0" in read_manifest(make(tmp_path, "new", min_app="99.0.0")).error


def test_engine_events_reach_plugins_once(load):
    h, api = load()
    got = []
    for name in EVENTS:
        api.on(name, lambda data, n=name: got.append((n, data)))
    h.dispatch("published", {"src": "你好", "dst": "hi", "channel": "mic", "ts": 5.0})
    for phase in ("recording", "recording", "finalizing", "ready"):
        h.dispatch("state", {"phase": phase, "speaker": {"phase": "idle"}})
    h.dispatch("speaker_label", {"src": "嗨", "name": "小明", "number": 2, "also": []})
    now = time.time()
    h.dispatch("vrc_room", {"world": "W", "players": ("A",),
                            "events": [(now - 3600, "join", "旧"), (now, "join", "A")]})
    h.write_config("demo", {"k": 1})
    assert wait(lambda: len(got) == 7)
    assert got == [
        ("translated", {"src": "你好", "dst": "hi", "channel": "mic", "ts": 5.0, "typed": False}),
        ("mic", {"on": True}), ("mic", {"on": False}),
        ("speaker", {"src": "嗨", "name": "小明", "number": 2, "also": []}),
        ("room", {"world": "W", "players": ["A"]}),
        ("player_join", {"name": "A", "ts": now}), ("config", {"k": 1})]


def test_osc_in_matching_mute_and_avatar(load):
    h, api = load()
    got = []
    assert not h.wants_osc()
    api.osc_on("/avatar/parameters/Vis*", lambda a, v: got.append((a, v)))
    api.osc_on("/avatar/parameters/Hat", lambda a, v: got.append((a, v)))
    api.on("mute", lambda d: got.append(d))
    api.on_avatar_change(lambda d: got.append(d))
    assert h.wants_osc() and h.services.osc >= 1
    h.osc_message("/avatar/parameters/Viseme", (3,))
    h.osc_message("/avatar/parameters/HatBig", (True,))
    for value in (True, False, True):                       # 布尔一条不少
        h.osc_message("/avatar/parameters/Hat", (value,))
    for muted in (True, True, False):
        h.osc_message("/avatar/parameters/MuteSelf", (muted,))
    h.osc_message("/avatar/change", ("avtr_1",))
    assert wait(lambda: len(got) == 7)
    assert got == [("/avatar/parameters/Viseme", 3), *[("/avatar/parameters/Hat", v)
                   for v in (True, False, True)], {"muted": True}, {"muted": False},
                   {"id": "avtr_1"}]
    assert api.state() == {"mic": False, "muted": False}
    h._enabled = lambda: set()
    h.load_enabled()
    assert not h.wants_osc()


def test_vrsystem_pose_is_asked_for_only_while_a_plugin_listens(load):
    from lcsay import oscquery

    h, api = load()
    try:
        api.osc_on("/avatar/parameters/Hat", lambda a, v: None)
        assert oscquery.lookup("/tracking/vrsystem") is None
        api.osc_on("/tracking/vrsystem/*", lambda a, v: None)
        assert oscquery.lookup("/tracking/vrsystem/head/pose") is not None
        h._enabled = lambda: set()
        h.load_enabled()                                   # 插件关掉：不再向 VRChat 要位姿
        assert oscquery.lookup("/tracking/vrsystem") is None
    finally:
        oscquery.set_vrsystem(False)


def test_osc_out_really_sends_and_protects_the_chatbox(load):
    from pythonosc.dispatcher import Dispatcher
    from pythonosc.osc_server import BlockingOSCUDPServer

    h, api = load()
    got = []
    dispatcher = Dispatcher()
    dispatcher.set_default_handler(lambda a, *v: got.append((a, v)))
    server = BlockingOSCUDPServer(("127.0.0.1", 0), dispatcher)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    h.services.osc_target = lambda: server.server_address
    try:
        assert api.osc_send("/avatar/parameters/Smile", True)
        assert wait(lambda: got == [("/avatar/parameters/Smile", (True,))])
        for bad in ("/chatbox/input", "/ChatBox", "/chatbox", "no-slash", "/a b", "/chat*/input"):
            with pytest.raises(ValueError):
                api.osc_send(bad, "x")
        with pytest.raises(ValueError):
            api.osc_send("/a", {"x": 1})
        assert api.osc_send("/chatbox/typing", True)                   # 只有“正在输入”放行
        assert not all(api.osc_send("/a", 1) for _ in range(100))      # 限频
        assert all(api.osc_send("/tracking/trackers/1/position", [0.0, 1.0, 0.0])
                   for _ in range(100))
    finally:
        server.shutdown()
        server.server_close()


def test_output_and_control(load):
    h, api = load()
    assert api.say(" 你好 ") and not api.say("  ")
    assert api.speak("hi")
    assert api.translate("你好", "en") == "auto>en:你好"
    api.set_mic(True)
    api.set_speaker_channel(False)
    api.set_tts(True)
    assert api.switch_scene("游戏") and api.switch_scene("s1") and not api.switch_scene("没有")
    assert h.services.calls == [
        ("say", "你好"), ("speak", "hi"), ("mic", {"on": True}), ("speaker", {"on": False}),
        ("tts", {"on": True}), ("scene", {"id": "s1"}), ("scene", {"id": "s1"})]
    assert not all(api.say("x") for _ in range(10))        # 听译文又发话的插件不会没完没了


def test_plugin_data_lives_outside_the_plugin_folder(load, tmp_path):
    """更新插件会换掉整个插件文件夹：记录不能放在里面。"""
    _h, api = load()
    (api.store_dir / "notes.json").write_text("[]", encoding="utf-8")
    assert api.store_dir == tmp_path.parent / "plugin-data" / "demo"
    assert api.data_dir not in api.store_dir.parents


def test_private_subtitle_line(load):
    h, api = load(name="记一下")
    assert api.show_subtitle(" 记下了 ") and not api.show_subtitle("  ")
    assert h.services.calls == [("note", "记一下", "记下了")]
    assert not all(api.show_subtitle("x") for _ in range(10))       # 太密的不显示


def test_bubble_waits_and_keeps_only_the_latest(load, monkeypatch):
    monkeypatch.setattr("lcsay.plugins.BUBBLE_RETRY_S", 0.1)
    h, api = load()
    h.services.busy = True
    assert api.show_bubble("一") and api.show_bubble("二")
    time.sleep(0.3)
    assert h.services.bubbles == []
    h.services.busy = False
    assert wait(lambda: h.services.bubbles == ["二"])
    monkeypatch.setattr("lcsay.plugins.BUBBLE_WAIT_S", 0.2)
    h.services.busy = True
    api.show_bubble("过时")
    assert wait(lambda: api._bubble is None)
    h.services.busy = False
    time.sleep(0.2)
    assert h.services.bubbles == ["二"]


def test_timers_stop_with_the_plugin(load):
    h, api = load()
    ticks = []
    api.every(0.1, lambda: ticks.append(threading.current_thread().name))
    once = api.after(0.1, lambda: ticks.append("不该来"))
    once.cancel()
    assert wait(lambda: len(ticks) >= 2) and set(ticks) == {"plugin-demo"}
    h.unload("demo")
    time.sleep(0.15)
    count = len(ticks)
    time.sleep(0.3)
    assert len(ticks) == count
    assert not api.say("x") and not api.osc_send("/a", 1)


def test_worker_coalesces_errors_and_isolates():
    import logging

    worker = Worker("w", logging.getLogger("test"))
    got = []
    worker.post(lambda: 1 / 0)                              # 出错不影响后面的
    worker.post(got.append, 1, latest="x")
    worker.post(got.append, 2, latest="x")
    worker.post(got.append, 3)
    worker.start()
    assert wait(lambda: len(got) == 2) and got == [2, 3]
    worker.stop()
    assert not worker.post(got.append, 4)
    full = Worker("f", logging.getLogger("test"))
    assert not all(full.post(print) for _ in range(plugin_runtime.QUEUE_MAX + 1))


def test_slow_plugin_does_not_block_the_other(tmp_path):
    slow = ("import threading\ngate = threading.Event()\n"
            "def register(api):\n    api.on_text(lambda t, c: gate.wait(5))\n")
    fast = "got = []\ndef register(api):\n    api.on_text(lambda t, c: got.append(t))\n"
    make(tmp_path, "aslow", body=slow)
    make(tmp_path, "bfast", body=fast)
    h = PluginHost(root=tmp_path, enabled=lambda: {"aslow", "bfast"})
    h.load_enabled()
    h.dispatch("asr", {"text": "嗨", "channel": "mic"})
    assert wait(lambda: h._loaded["bfast"].module.got == ["嗨"], 2)
    h._loaded["aslow"].module.gate.set()
    h.close()


def test_password_is_encrypted_on_disk(load, monkeypatch):
    from lcsay import secrets

    monkeypatch.setattr(secrets, "protect", lambda v: secrets.PREFIX + v[::-1])
    monkeypatch.setattr(secrets, "unprotect", lambda v: v[len(secrets.PREFIX):][::-1])
    h, api = load(settings=[{"key": "token", "type": "password"}, {"key": "name"},
                            {"type": "section", "label": "标题"}, {"label": "没有键"}])
    assert len(h._loaded["demo"].manifest.settings) == 3
    h.write_config("demo", {"token": "abc", "name": "n"})
    raw = json.loads(api.config_path.read_text(encoding="utf-8"))
    assert raw == {"token": "dpapi:cba", "name": "n"}
    assert api.config() == h.read_config("demo") == {"token": "abc", "name": "n"}
    api.config()["name"] = "m"
    api.save_config()
    assert json.loads(api.config_path.read_text(encoding="utf-8"))["token"] == "dpapi:cba"


def test_hotkey_problems_do_not_break_the_plugin(load, monkeypatch):
    from lcsay import hotkey

    made = []

    class Listener:
        def __init__(self, spec, callback):
            self.spec, self.callback, self.stopped = spec, callback, False
            made.append(self)

        def start(self):
            pass

        def wait_ready(self):
            if self.spec == "ctrl+f9":
                raise hotkey.HotkeyError("被占用")

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(hotkey, "HotkeyListener", Listener)
    h, api = load()
    got = []
    key = api.hotkey("Alt+Ctrl+K", lambda: got.append(1))
    assert key.ok and key.spec == "ctrl+alt+k"
    made[0].callback()
    assert wait(lambda: got == [1])
    assert not api.hotkey("ctrl+f9", print).ok and any("被占用" in n for n in h.notes)
    assert not api.hotkey("k", print).ok                    # 单个字母会让人打不了字
    assert not Hotkey("", print).error                      # 没设置不算出错
    h.unload("demo")
    assert made[0].stopped


def test_several_cards_by_title(load):
    body = ("def register(api):\n    global A\n    A = api\n"
            "    for t in ('甲', '乙'):\n"
            "        api.on_list(t, lambda t=t: [{'id': t, 'text': t}], print)\n"
            "        api.on_actions(t, lambda: [], lambda i, c, t=t: t + i)\n")
    h, _api = load(body=body)
    assert h.list_titles("demo") == h.action_titles("demo") == ["甲", "乙"]
    assert h.list_items("demo", "乙")[0]["id"] == "乙"
    assert h.action_run("demo", "乙", "x") == "乙x" and h.action_run("demo", "丙", "x") == ""


def test_bucket_refills():
    bucket = Bucket(50, 2)
    assert bucket.take() and bucket.take() and not bucket.take()
    time.sleep(0.05)
    assert bucket.take()


def test_example_plugin_works(tmp_path):
    shutil.copytree(EXAMPLES / "keyword-osc", tmp_path / "keyword-osc",
                    ignore=shutil.ignore_patterns("__pycache__"))
    assert not read_manifest(tmp_path / "keyword-osc").error
    h = PluginHost(root=tmp_path, enabled=lambda: {"keyword-osc"}, services=FakeServices())
    sent = []
    h.osc_out.send = lambda a, v: sent.append((a, v)) or True
    assert h.load_enabled() == ["keyword-osc"]
    h.write_config("keyword-osc", {"seconds": 0.2, "parameter": "Joy"})
    h.dispatch("asr", {"text": "哈哈真的吗", "channel": "speaker"})     # 别人说的不算
    h.dispatch("asr", {"text": "哈哈真的吗", "channel": "mic"})
    address = "/avatar/parameters/Joy"
    assert wait(lambda: sent == [(address, True), (address, False)])
    h.write_config("keyword-osc", {"seconds": 5})
    h.dispatch("asr", {"text": "开心", "channel": "mic"})
    assert wait(lambda: len(sent) == 3)
    h.unload("keyword-osc")                                            # 卸载时收尾
    assert sent[-1] == (address, False)


# ---------- 引擎这一侧 ----------
def test_engine_wiring(tmp_path, monkeypatch):
    from lcsay.engine import Engine
    from lcsay.settings import Settings

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    events = []
    settings = Settings(osc_enabled=True)
    engine = Engine(lambda: settings, on_event=lambda n, p: events.append((n, p)))
    services = engine.plugins.services
    services.say("嗨")
    services.control("mic", on=True)
    assert events == [("api_say", {"text": "嗨"}),
                      ("plugin_control", {"what": "mic", "on": True})]
    assert services.state()["mic"] is False and services.room() == {}
    assert services.osc_target() == (settings.osc_host, settings.osc_port)
    settings.tts_enabled = False
    assert services.speak("嗨") is False

    shown = []
    monkeypatch.setattr(engine, "_put_board", lambda text: shown.append(text) or True)
    settings.osc_board = False                  # 只管看板，插件自己放的字照发
    assert not engine.show_board("看板") and not shown
    assert engine.show_note("字") and not engine.show_note("又来")     # 刚用过，要等几秒
    engine._chat_at = float("-inf")
    engine._typing_lit = True                                        # 正在说话 / 打字
    assert not engine.show_note("字")
    assert shown == ["字"]


def test_journal_reports_rooms_without_history():
    from types import SimpleNamespace

    from lcsay.journal import Journal
    from lcsay.vrchat_log import Room

    events = []
    journal = Journal(lambda: SimpleNamespace(history_enabled=False),
                      emit=lambda n, p: events.append((n, p)))
    room = Room("W", ("A",), 5.0, 1)
    journal._on_room(Room("W", (), 0.0, 0), [])              # 还在加载
    journal._on_room(room, [])
    journal._on_room(room, [])
    journal._on_room(Room(), [])
    assert [(n, p["world"], p["players"]) for n, p in events] == [
        ("vrc_room", "W", ("A",)), ("vrc_room", "", ())]


def test_plugin_picks_which_player_counts(load, monkeypatch):
    from lcsay import board_sources

    host, api = load()
    seen = []
    monkeypatch.setattr(board_sources, "now_playing", lambda players: seen.append(players) or {})
    monkeypatch.setattr(board_sources, "media_control",
                        lambda action, players: seen.append((action, players)) or True)
    api.now_playing()
    api.use_player("CloudMusic", " ")
    api.now_playing()
    assert api.media_control("pause")
    host._media_from = lambda: "any"                 # 用户改成什么都认：以用户的为准
    api.now_playing()
    assert seen == [board_sources.MUSIC_APPS, ("cloudmusic",), ("pause", ("cloudmusic",)), None]
    api.use_player()
    host._media_from = lambda: "music"
    assert host.players() == board_sources.MUSIC_APPS
