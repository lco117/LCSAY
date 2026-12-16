"""音效包：导入、整理、播放到选定设备（设备和解码都用假的）。"""

from __future__ import annotations

import threading
import time
import wave

import numpy as np
import pytest
import sounddevice as sd

from lcsay import soundpad
from lcsay.settings import Settings


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    return tmp_path


def fake_decode(_path):
    return np.ones((480, 2), dtype=np.float32) * 0.5


def test_clean_drops_bad_items_and_duplicates():
    items = soundpad.clean([
        {"id": "a", "file": "a.wav", "name": "  鼓  ", "hotkey": " ctrl+1 "},
        {"id": "a", "file": "b.wav"},                       # 重复 id
        {"id": "b", "file": "../evil.wav"},                 # 想跳出目录
        {"id": "", "file": "c.wav"},
        {"id": "d", "file": "d.mp3"},                       # 没名字：用文件名
        "垃圾",
    ])
    assert items == [{"id": "a", "name": "鼓", "file": "a.wav", "hotkey": "ctrl+1",
                      "volume": 1.0},
                     {"id": "d", "name": "d", "file": "d.mp3", "hotkey": "", "volume": 1.0}]
    assert soundpad.clean("x") == []
    assert Settings.from_dict({"soundpad_items": [{"id": "z", "file": "z.wav"}]}
                              ).soundpad_items[0]["name"] == "z"


def test_nothing_is_built_in():
    assert Settings().soundpad_items == []


def test_import_many_copies_files_and_skips_bad_ones(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for name in ("鼓.wav", "笑声.MP3", "说明.txt", "坏.ogg"):
        (src / name).write_bytes(b"x")

    def decoder(path):
        if path.name == "坏.ogg":
            raise ValueError("bad")
        return fake_decode(path)

    names = ("鼓.wav", "笑声.MP3", "说明.txt", "坏.ogg", "不存在.wav")
    added, failed = soundpad.import_files([src / n for n in names], [], decoder)
    assert [a["name"] for a in added] == ["鼓", "笑声"]
    assert sorted(failed) == ["不存在.wav", "坏.ogg", "说明.txt"]
    for item in added:
        assert (soundpad.sounds_dir() / item["file"]).is_file()
    assert len({a["id"] for a in added}) == 2
    soundpad.remove_file(added[0])
    assert not (soundpad.sounds_dir() / added[0]["file"]).exists()


class FakeStream:
    def __init__(self, device, callback):
        self.device, self.callback = device, callback
        self.started = self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True


def make_pad(settings):
    streams: list[FakeStream] = []

    def opener(device, callback):
        stream = FakeStream(device, callback)
        streams.append(stream)
        return stream

    pad = soundpad.SoundPad(lambda: settings, opener=opener, decoder=fake_decode)
    return pad, streams


def wait(cond, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_play_goes_to_the_output_and_the_monitor():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}],
                 soundpad_output="CABLE Input (VB-Audio)", soundpad_monitor=True,
                 playback_device="耳机", soundpad_volume=0.5)
    pad, streams = make_pad(s)
    assert pad.play("a")
    assert wait(lambda: len(streams) == 2)
    assert sorted(st.device for st in streams) == ["CABLE Input (VB-Audio)", "耳机"]
    assert all(st.started for st in streams)
    out = np.zeros((512, 2), dtype=np.float32)
    with pytest.raises(sd.CallbackStop):
        streams[0].callback(out, 512, None, None)             # 音频只有 480 帧：放完就停
    assert np.allclose(out[:480], 0.25)                       # 0.5 的样本 × 音量 0.5
    assert np.allclose(out[480:], 0.0)
    pad.stop_all()
    assert all(st.closed for st in streams)


def test_same_device_for_monitor_plays_once_and_unknown_id_is_ignored():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}],
                 soundpad_output="X", soundpad_monitor=True, playback_device="X")
    pad, streams = make_pad(s)
    assert not pad.play("nope")
    assert pad.play("a")
    assert wait(lambda: len(streams) == 1)
    time.sleep(0.1)
    assert len(streams) == 1


def test_monitor_is_a_switch_that_follows_the_send_page_device():
    s = Settings(soundpad_output="CABLE Input (VB-Audio)", playback_device="耳机")
    assert s.soundpad_monitor is True                         # 默认就放给自己听
    pad, _streams = make_pad(s)
    assert pad.targets() == ["CABLE Input (VB-Audio)", "耳机"]
    s.playback_device = ""                                    # 发送页没选：系统默认
    assert pad.targets() == ["CABLE Input (VB-Audio)", soundpad.SYSTEM_DEFAULT]
    s.soundpad_monitor = False
    assert pad.targets() == ["CABLE Input (VB-Audio)"]


def test_stop_hotkey_is_a_normal_hotkey_row():
    from lcsay.ui_common import HOTKEY_DEFAULTS, HOTKEY_ROWS

    assert "sound_stop_hotkey" in dict(HOTKEY_ROWS)
    assert Settings().sound_stop_hotkey == HOTKEY_DEFAULTS["sound_stop_hotkey"]
    assert Settings.from_dict({"sound_stop_hotkey": ""}).sound_stop_hotkey == "shift+alt+z"


def test_a_missing_device_reports_and_does_not_crash():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}])
    errors: list[str] = []

    def opener(device, callback):
        raise RuntimeError("没有这个设备")

    pad = soundpad.SoundPad(lambda: s, opener=opener, decoder=fake_decode)
    pad.on_error = errors.append
    pad.play("a")
    assert wait(lambda: bool(errors))
    assert "没有这个设备" in errors[0]
    assert threading.active_count() >= 1


def test_page_imports_lists_and_deletes(qtbot, tmp_path):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.sounds import SoundsPage

    src = tmp_path / "a.wav"
    src.write_bytes(b"x")
    ctx = AppContext(Settings())
    spec = next(p for p in PAGES if p.key == "sounds")
    page = SoundsPage(ctx, spec)
    qtbot.addWidget(page)
    orig = soundpad.decode
    soundpad.decode = fake_decode
    try:
        page.import_paths([str(src)])
    finally:
        soundpad.decode = orig
    assert [i["name"] for i in ctx.settings.soundpad_items] == ["a"]
    item = ctx.settings.soundpad_items[0]
    page._set_hotkey(item["id"], "ctrl+alt+1")
    assert ctx.settings.soundpad_items[0]["hotkey"] == "ctrl+alt+1"
    page._rename(item["id"], "鼓点")
    assert ctx.settings.soundpad_items[0]["name"] == "鼓点"
    page._delete(item["id"])
    assert ctx.settings.soundpad_items == []
    assert not (soundpad.sounds_dir() / item["file"]).exists()


def test_clicking_the_bar_before_any_play_goes_through_the_bridge(qtbot):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.sounds import SoundsPage

    ctx = AppContext(Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}]))
    posted: list = []
    ctx.bridge.post = lambda name, data=None: posted.append((name, data))
    assert ctx.soundpad is None                         # 还没放过：播放器没建
    page = SoundsPage(ctx, next(p for p in PAGES if p.key == "sounds"))
    qtbot.addWidget(page)
    page._seek("a", 0.4)
    assert posted == [("sound_seek", {"id": "a", "fraction": 0.4})]


def test_reorder_moves_one_item_to_a_position():
    items = [{"id": c} for c in "abc"]
    assert [i["id"] for i in soundpad.reorder(items, "c", 0)] == ["c", "a", "b"]
    assert [i["id"] for i in soundpad.reorder(items, "a", 9)] == ["b", "c", "a"]
    assert soundpad.reorder(items, "b", 1) is items
    assert soundpad.reorder(items, "zzz", 1) is items


def test_toggle_pauses_resumes_and_reports_progress():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}],
                 soundpad_output="X", soundpad_monitor=False)
    pad, streams = make_pad(s)
    assert pad.state("a") == ("idle", 0.0)
    assert pad.toggle("a")                                     # 没在放：开始
    assert wait(lambda: len(streams) == 1)
    out = np.zeros((240, 2), dtype=np.float32)
    streams[0].callback(out, 240, None, None)                  # 480 帧放了一半
    assert pad.state("a") == ("playing", 0.5)
    pad.toggle("a")                                            # 暂停：位置不动、送静音
    assert pad.state("a") == ("paused", 0.5)
    out[:] = 1
    streams[0].callback(out, 240, None, None)
    assert np.allclose(out, 0.0) and pad.state("a")[1] == 0.5
    pad.toggle("a")                                            # 接着放
    assert pad.state("a")[0] == "playing"
    pad.stop_all()
    assert pad.state("a") == ("idle", 0.0)


def test_missing_file_is_detected_and_a_bad_decode_is_reported():
    item = {"id": "a", "file": "gone.wav", "name": "鼓"}
    assert soundpad.missing(item)
    s = Settings(soundpad_items=[item], soundpad_output="X")
    errors: list[str] = []

    def bad(_path):
        raise FileNotFoundError("没有这个文件")

    pad = soundpad.SoundPad(lambda: s, opener=lambda *_a: None, decoder=bad)
    pad.on_error = errors.append
    assert pad.play("a")
    assert wait(lambda: bool(errors))
    assert "鼓" in errors[0]


def test_master_volume_reaches_sounds_already_playing():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓", "volume": 0.5}],
                 soundpad_output="X", soundpad_monitor=False, soundpad_volume=1.0)
    pad, streams = make_pad(s)
    assert pad.play("a")
    assert wait(lambda: len(streams) == 1)
    s.soundpad_volume = 0.5
    pad.apply_volume()
    out = np.zeros((240, 2), dtype=np.float32)
    streams[0].callback(out, 240, None, None)
    assert np.allclose(out, 0.125)


def test_per_sound_volume_is_clamped_multiplied_and_changes_live():
    assert soundpad.clamp_volume(None) == 1.0
    assert soundpad.clamp_volume("坏") == 1.0
    assert soundpad.clamp_volume(-1) == 0.0
    assert soundpad.clamp_volume(9) == 1.0
    assert soundpad.clamp_volume(0.456) == 0.46
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓", "volume": 0.5}],
                 soundpad_output="X", soundpad_monitor=False, soundpad_volume=0.5)
    pad, streams = make_pad(s)
    assert pad.play("a")
    assert wait(lambda: len(streams) == 1)
    out = np.zeros((240, 2), dtype=np.float32)
    streams[0].callback(out, 240, None, None)
    assert np.allclose(out, 0.125)                            # 0.5 × 总音量 0.5 × 本条 0.5
    pad.set_volume("a", 1.0)                                  # 放着的时候改，立刻生效
    streams[0].callback(out, 240, None, None)
    assert np.allclose(out, 0.25)


def test_playing_another_pauses_the_current_one():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"},
                                 {"id": "b", "file": "b.wav", "name": "钟"}],
                 soundpad_output="X", soundpad_monitor=False)
    pad, streams = make_pad(s)
    pad.play("a")
    assert wait(lambda: pad.state("a")[0] == "playing")
    pad.play("b")
    assert wait(lambda: pad.state("b")[0] == "playing")
    assert pad.state("a")[0] == "paused"
    pad.toggle("a")                                  # 接着放 a：b 让出来
    assert (pad.state("a")[0], pad.state("b")[0]) == ("playing", "paused")
    pad.play("a")                                    # 再按一次热键：从头放，不叠两层
    assert wait(lambda: len(streams) == 3)
    assert streams[0].closed
    pad.stop_all()


def test_drag_reorders_and_menu_holds_hotkey_and_delete(qtbot):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.sounds import SoundsPage

    ctx = AppContext(Settings(soundpad_items=[
        {"id": c, "file": f"{c}.wav", "name": c * 40, "hotkey": ""} for c in "abc"]))
    page = SoundsPage(ctx, next(p for p in PAGES if p.key == "sounds"))
    qtbot.addWidget(page)
    page.resize(900, 900)
    page.show()
    qtbot.wait(50)
    last = page.rows[2]
    bottom = last.mapToGlobal(last.rect().center()).y()
    first = page.rows[0]
    page._drag_start("a", first.mapToGlobal(first.rect().center()).y())
    page._drag(bottom)
    page._drop_done()
    assert [i["id"] for i in ctx.settings.soundpad_items] == ["b", "c", "a"]
    qtbot.wait(250)
    assert [page.list_box.indexOf(r) for r in page.rows] == [0, 1, 2]
    menu = page._menu("a", page.rows[0])
    assert len(menu.actions()) == 2
    menu.actions()[1].trigger()
    assert [i["id"] for i in ctx.settings.soundpad_items] == ["b", "c"]


def test_loudness_gain_levels_quiet_and_loud_sounds():
    t = np.arange(soundpad.RATE) / soundpad.RATE
    tone = np.sin(2 * np.pi * 440 * t, dtype=np.float32)[:, None].repeat(2, axis=1)

    def level(pcm):
        out = pcm * soundpad.loudness_gain(pcm)
        voiced = out[np.abs(out).sum(axis=1) > 0]
        return float(np.sqrt(np.mean(voiced ** 2)))

    assert level(tone * 0.9) == pytest.approx(soundpad.TARGET_RMS, rel=0.02)
    assert level(tone * 0.05) == pytest.approx(soundpad.TARGET_RMS, rel=0.02)
    padded = np.concatenate([tone * 0.05, np.zeros_like(tone), np.zeros_like(tone)])
    assert level(padded) == pytest.approx(soundpad.TARGET_RMS, rel=0.05)     # 静音不算
    spiky = tone * 0.01
    spiky[100] = 0.9                                                         # 有尖峰：受峰值限制
    assert np.abs(spiky * soundpad.loudness_gain(spiky)).max() <= soundpad.PEAK_CEIL + 1e-6
    assert soundpad.loudness_gain(np.zeros((100, 2), dtype=np.float32)) == 1.0


def test_normalize_switch_applies_the_gain_only_when_on():
    for on in (False, True):
        s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}],
                     soundpad_output="X", soundpad_monitor=False, soundpad_normalize=on)
        pad, streams = make_pad(s)
        pad.play("a")
        assert wait(lambda st=streams: len(st) == 1)
        out = np.zeros((480, 2), dtype=np.float32)
        streams[0].callback(out, 480, None, None)
        assert out[0, 0] == pytest.approx(soundpad.TARGET_RMS if on else 0.5, rel=0.01)


def test_decode_reads_files_with_non_ascii_names(tmp_path):
    """miniaudio 按路径打开不了非 ASCII 文件名；中文、日文名和用户目录都很常见。"""
    folder = tmp_path / "ユーザー"
    folder.mkdir()
    path = folder / "拍手.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(soundpad.RATE)
        out.writeframes(bytes(soundpad.RATE))          # 半秒静音
    assert soundpad.decode(path).shape == (soundpad.RATE // 2, 2)


def test_seek_moves_a_playing_sound_and_starts_idle_ones_from_there():
    s = Settings(soundpad_items=[{"id": "a", "file": "a.wav", "name": "鼓"}],
                 soundpad_output="CABLE Input (VB-Audio)", soundpad_monitor=False)
    pad, streams = make_pad(s)
    assert not pad.seek("nope", 0.5)                    # 条目不存在
    assert pad.seek("a", 0.25) and pad.seek("a", 0.5)   # 没在放：拖一下就开始，连拖只更新位置
    assert wait(lambda: bool(streams))
    assert wait(lambda: pad.playing)
    assert len(streams) == 1
    assert pad.state("a")[1] == pytest.approx(0.5, abs=0.05)
    assert pad.seek("a", 0.75)
    assert pad.state("a")[1] == pytest.approx(0.75, abs=0.01)
    pad.stop_all()
