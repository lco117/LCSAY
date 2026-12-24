"""本地推理服务、气泡与剪贴板、文字识别引擎、朗读声音路由：外部依赖全部换假的。"""

from __future__ import annotations

import ctypes
import io
import itertools
import os
import sys
import urllib.error
import urllib.request
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import chunking, local_engine, ocr, outputs, tts_route


def boom(*_a, **_k):
    raise OSError("boom")


# ---------------------------------------------------------------- 本地推理服务
class Proc:
    pid = 1

    def __init__(self, exits=False, stubborn=False):
        self.exits, self.stubborn = exits, stubborn
        self.log: list = []

    def poll(self):
        return 1 if self.exits else None

    def terminate(self):
        self.log.append("terminate")
        if self.stubborn:
            raise OSError

    def wait(self, timeout=0):
        return 0

    def kill(self):
        self.log.append("kill")
        if self.stubborn:
            raise OSError


@pytest.fixture
def server(monkeypatch, tmp_path):
    exe, gguf = tmp_path / "server.exe", tmp_path / "m.gguf"
    exe.write_bytes(b"x")
    gguf.write_bytes(b"x")
    state = SimpleNamespace(proc=Proc(), probes=[], spawn_error=False)

    def popen(*_a, **_k):
        if state.spawn_error:
            raise OSError("denied")
        return state.proc

    monkeypatch.setattr(local_engine.subprocess, "Popen", popen)
    monkeypatch.setattr(local_engine, "POLL_INTERVAL", 0.001)
    engine = local_engine.LocalEngine(exe, gguf, port=1)
    monkeypatch.setattr(engine, "_probe", lambda: state.probes.pop(0) if state.probes else False)
    state.engine, state.exe, state.gguf = engine, exe, gguf
    return state


def test_local_server_lifecycle(server):
    engine = server.engine
    server.probes = [False, False, True]
    assert engine.start()["ok"] and engine.running and engine.start()["already"]
    assert engine.status()["running"]
    assert engine.stop()["was_running"] and not engine.stop()["was_running"]
    assert server.proc.log == ["terminate"]


def test_local_server_problems(server, monkeypatch):
    engine = server.engine
    server.probes = [True]
    assert engine.start()["external"]
    server.spawn_error = True
    assert "denied" in engine.start()["error"]
    server.spawn_error, server.proc = False, Proc(exits=True)
    assert not engine.start()["ok"]
    engine._proc = None
    server.proc = Proc(stubborn=True)
    ticks = itertools.count(0.0, 3.0)
    monkeypatch.setattr(local_engine, "time", SimpleNamespace(time=lambda: next(ticks)))
    assert not engine.start(timeout=1)["ok"] and server.proc.log == ["terminate", "kill"]
    server.proc = Proc()
    monkeypatch.setattr(engine, "_probe", lambda: engine._cancel.set() or False)
    assert engine.start(timeout=100)["error"] == "已取消"
    server.gguf.unlink()
    assert "模型" in engine.start()["error"]
    server.exe.unlink()
    assert "运行时" in engine.start()["error"]
    with pytest.raises(RuntimeError), engine:
        pass


def test_local_server_warmup_and_probe(monkeypatch, tmp_path):
    engine = local_engine.LocalEngine(tmp_path, tmp_path, port=1)
    def respond(*_a, **_k):
        response = io.BytesIO(b"{}")
        response.status = 200
        return response

    monkeypatch.setattr(urllib.request, "urlopen", respond)
    assert engine._probe() and engine.warmup() >= 0
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert not engine._probe() and engine.warmup() == -1.0
    monkeypatch.setattr(engine, "start", lambda: {"ok": True})
    with engine as entered:
        assert entered is engine


# ---------------------------------------------------------------- 气泡与剪贴板
class Client:
    fail = False

    def __init__(self):
        self.sent: list = []

    def send_message(self, address, args):
        if self.fail:
            raise OSError("no vrchat")
        self.sent.append((address, args))


def test_chatbox_sender(monkeypatch):
    sender = outputs.ChatboxSender(SimpleNamespace(host="h", port=1, play_sound=False))
    sender._client = client = Client()
    assert sender.send("  ") == "" and sender.send("x" * 500) == "x" * outputs.MAX_CHARS
    assert not sender.live("too soon")
    sender._last_send = sender._last_live = 0.0
    assert sender.live("ok") and not sender.live("again")
    sender.typing(True)
    assert sender.refresh("r") == "r"
    sender.clear()
    slept: list = []
    monkeypatch.setattr(outputs.time, "sleep", slept.append)
    assert sender.wait_turn(5.0) > 0 and slept
    assert sender.wait_turn(0.0) == 0.0
    client.fail = True
    sender._last_send = sender._last_live = 0.0
    assert sender.send("x") == "" and not sender.live("x")
    sender.clear()
    sender.typing(False)


class Api:
    """假 user32 / kernel32：不碰真的剪贴板，也不往前台窗口发按键。"""

    def __init__(self, fail=""):
        self.fail, self.calls = fail, []
        self.buffer = ctypes.create_string_buffer(4096)

    def __getattr__(self, name):
        class Function:
            def __call__(_self, *_args):
                self.calls.append(name)
                if name == self.fail:
                    return 0
                if name == "GlobalLock":
                    return ctypes.addressof(self.buffer)
                return 1

        function = Function()
        setattr(self, name, function)
        return function


@pytest.mark.skipif(os.name != "nt", reason="Win32")
@pytest.mark.parametrize("fail", ["", "OpenClipboard", "GlobalAlloc", "GlobalLock"])
def test_clipboard_and_paste(monkeypatch, fail):
    api = Api(fail)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: api)
    assert outputs.set_clipboard("") is False
    assert outputs.set_clipboard("你好") is (not fail)
    if not fail:
        assert api.buffer.raw[:4] == "你好".encode("utf-16-le")
    assert outputs.paste_text("  ") is False
    assert outputs.paste_text("x", delay_ms=1) is (not fail)
    monkeypatch.setattr(ctypes, "WinDLL", boom)
    assert not outputs.set_clipboard("x") and not outputs.send_ctrl_v()


def test_history_file(monkeypatch, tmp_path):
    history = outputs.HistoryLog(tmp_path / "h.jsonl")
    assert history.tail() == []
    history.append("dst", "src", "ja")
    with open(tmp_path / "h.jsonl", "a", encoding="utf-8") as handle:
        handle.write("broken\n")
    assert len(history.tail()) == 1
    monkeypatch.setattr("builtins.open", boom)
    history.append("d", "s")
    assert history.tail() == []


# ---------------------------------------------------------------- 切分
def test_separators_and_even_split():
    cases = {None: "\n", "": "", " ": " ", "nl": "\n", "space": " ", "none": "", "auto": "\n",
             " | ": " | "}
    for value, expected in cases.items():
        assert chunking.resolve_separator(value) == expected
    assert chunking.split_even("abc", 1, 10) == ["abc"]
    assert chunking.split_even("ab", 5, 10) == ["a", "b"]
    assert len(chunking.split_even("one two three four five six", 3, 10)) >= 3
    assert all(len(p) <= 4 for p in chunking.split_even("一二三四五六七八九十", 2, 4))
    assert chunking.split_for_translation("很长的一句话，" * 30, 20)


# ---------------------------------------------------------------- 文字识别
def test_pure_box_helpers():
    assert ocr._runs(np.zeros(3, bool)) == []
    assert ocr._runs(np.array([1, 0, 0, 1, 1], bool)) == [(0, 1), (3, 5)]
    assert ocr._runs(np.array([1, 0, 1], bool), max_gap=2) == [(0, 3)]
    assert ocr.ctc_decode(np.zeros((0, 3)), ["a"])[0] == ""
    assert ocr.rec_input(np.zeros((0, 0, 3), np.uint8)).shape[-1] == 16


class Session:
    def __init__(self, path, *_a, **_k):
        self.path = str(path)

    def get_inputs(self):
        return [SimpleNamespace(name="x")]

    def run(self, _out, feed):
        tensor = feed["x"]
        if "det" in self.path:
            prob = np.zeros(tensor.shape[2:], np.float32)
            if Session.text:
                height, width = prob.shape
                for top, left in ((0.1, 0.1), (0.11, 0.55), (0.6, 0.1)):
                    y, x = int(height * top), int(width * left)
                    prob[y:y + int(height * 0.15), x:x + int(width * 0.3)] = 0.9
            return [prob[None, None]]
        logits = np.zeros((1, 4, 3), np.float32)
        logits[0, :, Session.char] = 1.0
        return [logits]


def test_ocr_engine_with_fake_models(monkeypatch):
    entries: dict = {}
    module = SimpleNamespace(
        SessionOptions=lambda: SimpleNamespace(add_session_config_entry=entries.__setitem__),
        InferenceSession=Session)
    monkeypatch.setitem(sys.modules, "onnxruntime", module)
    engine = ocr.OcrEngine("det.onnx", "rec.onnx", ["a", "b"], threads=2)
    assert entries == {"session.intra_op.allow_spinning": "0"}     # 后台跑：算完就让出 CPU
    assert engine.recognize(None).text == ""
    frame = np.full((320, 640, 3), 200, np.uint8)
    Session.text, Session.char = False, 1
    assert engine.recognize(frame).text == ""
    Session.text = True
    out = engine.recognize(frame)
    assert out.text and out.blocks and out.total_ms >= 0
    Session.char = 0                                    # 全是空白符：有框没字
    empty = engine.recognize(frame)
    assert empty.text == "" and empty.boxes


def test_watcher_waits_for_a_stable_picture(monkeypatch):
    frames = [None] + [np.full((40, 40, 3), v, np.uint8) for v in (0, 255, 255, 255, 255, 255)]
    monkeypatch.setattr("lcsay.screen.grab", lambda _r: frames.pop(0))
    texts = iter(["一", "一", ""])
    engine = SimpleNamespace(recognize=lambda _f: SimpleNamespace(text=next(texts, "")))
    got: list = []

    def on_text(text, _meta):
        got.append(text)
        raise RuntimeError("callback")

    watcher = ocr.OcrWatcher(engine, on_text, interval_ms=1, stable_frames=1, scale=2)
    for _ in range(7):
        watcher.tick()
    assert got == ["一"] and watcher.snapshot()["frames"] == 7
    waits = iter([False, True])
    watcher._stop = SimpleNamespace(wait=lambda _t: next(waits), is_set=lambda: next(waits),
                                    set=lambda: None)
    monkeypatch.setattr(watcher, "tick", boom)
    watcher.run()
    watcher.stop()
    assert watcher.last_error == "boom"


# ---------------------------------------------------------------- 朗读声音路由
class Stream:
    fail: set = set()  # noqa: RUF012

    def __init__(self, **kw):
        self.kw = kw
        kind = "monitor" if kw.get("callback").__name__ == "_listen" else "main"
        if kind in Stream.fail:
            raise OSError(kind)

    def start(self):
        pass

    def abort(self):
        raise OSError

    def close(self):
        pass


@pytest.fixture
def sd(monkeypatch):
    Stream.fail = set()
    module = SimpleNamespace(
        OutputStream=Stream, InputStream=Stream, WasapiSettings=lambda **_k: "wasapi",
        query_devices=lambda: [], query_hostapis=lambda: [])
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    monkeypatch.setattr(tts_route, "mme_twin", lambda _d, _h, index, _k: None if index == 1 else 9)


def test_route_streams(sd):
    route = tts_route.Route(1, 2, None, True)
    assert route.monitoring and route.has_mic
    out = np.zeros((8, 2), np.float32)
    route._out(out, 8)
    route._in(np.zeros((8, 1), np.float32), 8)
    mono = np.zeros((8, 1), np.float32)
    route._listen(mono, 8)
    assert not route.stalled(60)
    route.last_mic -= 100
    assert route.stalled(60)
    route.close()


def test_route_failures(sd):
    Stream.fail = {"main"}
    with pytest.raises(OSError):
        tts_route.Route(1, None, None, False)
    Stream.fail = {"monitor"}
    assert not tts_route.Route(1, None, None, True).monitoring
    with pytest.raises(OSError):
        tts_route.Route(None, None, None, True)
    assert urllib.error.URLError
