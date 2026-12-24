"""只听某个程序：根进程挑选、等程序打开 / 重开、引擎和界面的选择（采集本身用假的）。"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from lcsay import audio_process
from lcsay.settings import Settings


def test_root_of_walks_up_to_the_oldest_process_with_the_same_name():
    table = {1: (0, "explorer.exe"), 10: (1, "Discord.exe"), 11: (10, "discord.exe"),
             12: (11, "Discord.exe"), 20: (12, "other.exe")}
    assert audio_process.root_of(table, 12) == 10
    assert audio_process.root_of(table, 20) == 20
    assert audio_process.root_of(table, 99) == 99


def test_stream_waits_for_the_app_and_reattaches(monkeypatch):
    monkeypatch.setattr(audio_process, "supported", lambda: True)
    monkeypatch.setattr(audio_process, "FIND_INTERVAL_S", 0.02)
    running: list[int] = []
    attached: list[int] = []
    chunks: list[np.ndarray] = []

    def capturer(pid, on_packet, stop, alive):
        attached.append(pid)
        on_packet(np.ones(48000, dtype=np.float32) * 0.1)
        while not stop.wait(0.01) and alive():
            pass

    stream = audio_process.ProcessStream(
        "VRChat.exe", chunks.append, finder=lambda _n: running[0] if running else None,
        capturer=capturer)
    stream.start()
    try:
        def wait(cond):
            end = time.monotonic() + 3
            while time.monotonic() < end and not cond():
                time.sleep(0.01)
            return cond()

        time.sleep(0.1)
        assert not attached                         # 没开着：等着
        running.append(7)
        assert wait(lambda: attached == [7] and chunks)
        assert all(len(c) == 1024 for c in chunks)
        running[0] = 8                              # 退出重开：换了进程号
        assert wait(lambda: attached == [7, 8])
    finally:
        stream.stop()
    assert not [t for t in threading.enumerate() if t.name.startswith("process-")]


def test_small_packets_are_worked_out_together_without_adding_delay(monkeypatch):
    monkeypatch.setattr(audio_process, "supported", lambda: True)
    chunks, sizes, came = [], [], []
    stream = audio_process.ProcessStream("a.exe", chunks.append)
    measure = stream._measure
    stream._measure = lambda raw: (sizes.append(raw.size // 2), measure(raw))
    sound = np.random.default_rng(1).normal(0, 0.1, (48000, 2)).astype(np.float32)
    for start in range(0, 48000, 480):
        stream._packet(sound[start:start + 480].reshape(-1))
        came.append(len(chunks))
    want = sound.mean(axis=1)[::3]
    assert np.allclose(np.concatenate(chunks), want[:len(chunks) * 1024], atol=1e-6)
    # 第 n 包到手时该有几块就有几块，没有因为攒着算而晚到
    assert came == [-(-((n + 1) * 480 - 1) // 3) // 1024 for n in range(100)]
    assert len(sizes) == len(chunks)


def test_speaker_page_picks_a_program(qtbot, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.speaker import SpeakerPage

    monkeypatch.setattr(audio_process, "supported", lambda: True)
    windows = [("msedge.exe", "文档 - Microsoft Edge"), ("VRChat.exe", "VRChat")]
    monkeypatch.setattr(audio_process, "list_window_apps", lambda: list(windows))
    monkeypatch.setattr(audio_process, "find_pid", lambda _n: None)
    ctx = AppContext(Settings())
    page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
    qtbot.addWidget(page)
    combo = page.source_combo
    assert [combo.itemData(i) for i in range(combo.count())] == ["", "msedge.exe", "VRChat.exe"]
    assert combo.itemText(1).endswith("文档 - Microsoft Edge")
    assert "—" not in combo.itemText(2)             # 标题和程序名一样就不重复
    combo.setCurrentIndex(2)
    assert ctx.settings.speaker_process == "VRChat.exe"
    assert not page.speaker_device_combo.isEnabled()
    assert "VRChat" in page.speaker_device_label.text()
    del windows[1]                                  # 选中的关掉了：还留在框里
    page._fill_sources()
    assert combo.currentData() == "VRChat.exe"
    combo.setCurrentIndex(0)
    assert ctx.settings.speaker_process == "" and page.speaker_device_combo.isEnabled()
    page._fill_sources()                            # 没选中又没窗口：不列
    assert [combo.itemData(i) for i in range(combo.count())] == ["", "msedge.exe"]


def test_app_list_round_trip():
    assert audio_process.split_apps("") == []
    assert audio_process.split_apps("VRChat.exe") == ["VRChat.exe"]
    assert audio_process.join_apps(["a.exe", "B.exe", "A.exe", ""]) == "a.exe|B.exe"


def test_a_program_started_by_another_chosen_one_is_not_captured_twice(monkeypatch):
    table = {1: (0, "explorer.exe"), 10: (1, "steam.exe"), 11: (10, "VRChat.exe"),
             20: (1, "Discord.exe")}
    monkeypatch.setattr(audio_process, "_processes", lambda: table)
    chosen = ["steam.exe", "VRChat.exe", "Discord.exe"]
    assert [audio_process.find_pid_among(e, chosen) for e in chosen] == [10, None, 20]
    assert audio_process.find_pid_among("VRChat.exe", chosen[1:]) == 11


def test_mixer_adds_active_sources_and_does_not_wait_for_quiet_ones():
    now, out = [0.0], []
    mixer = audio_process.ChunkMixer(2, out.append, clock=lambda: now[0])

    def push(index, level):
        mixer.push(index, np.full(4, level, dtype=np.float32))

    push(0, 0.25)
    assert len(out) == 1                            # 另一路没出过声：不等
    push(1, 0.5)                                    # 第 0 路刚送过：等它这一块
    assert len(out) == 1
    push(0, 0.25)
    assert len(out) == 2 and np.allclose(out[1], 0.75)
    push(0, 0.9)
    push(1, 0.9)
    assert np.allclose(out[2], 1.0)                 # 加起来超了：削到 1
    now[0] += 1.0                                   # 第 0 路停了：第 1 路照走
    push(1, 0.5)
    assert len(out) == 4 and np.allclose(out[3], 0.5)


def test_mix_stream_hears_every_chosen_program(monkeypatch):
    monkeypatch.setattr(audio_process, "supported", lambda: True)
    pids, attached, chunks = {"a.exe": 1, "b.exe": 2}, set(), []

    def capturer(pid, on_packet, stop, _alive):
        attached.add(pid)
        on_packet(np.ones(48000, dtype=np.float32) * 0.1)
        stop.wait(3)

    stream = audio_process.ProcessMixStream(["a.exe", "b.exe"], chunks.append,
                                            finder=pids.get, capturer=capturer)
    stream.start()
    try:
        end = time.monotonic() + 3
        while time.monotonic() < end and not (attached == {1, 2} and chunks):
            time.sleep(0.01)
        assert attached == {1, 2} and chunks and stream.attached and not stream.error
    finally:
        stream.stop()
    assert not [t for t in threading.enumerate() if t.name.startswith("process-")]


def test_mixed_programs_share_one_direction_tracker(monkeypatch):
    from lcsay.spatial import SpatialTracker

    monkeypatch.setattr(audio_process, "supported", lambda: True)
    stream = audio_process.ProcessMixStream(["a.exe", "b.exe"], lambda _c: None)
    tracker = stream.spatial = SpatialTracker()
    right = np.zeros(960, dtype=np.float32)
    right[1::2] = 0.2
    stream.streams[0]._measure(np.zeros(960, dtype=np.float32))    # 没出声的那个不把方位拉回中间
    stream.streams[1]._measure(right)
    tracker.commit(True)
    info = tracker.take()
    assert info is not None and info.pan > 0.99


def test_speaker_page_picks_several_programs(qtbot, monkeypatch):
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.speaker import SpeakerPage

    monkeypatch.setattr(audio_process, "supported", lambda: True)
    monkeypatch.setattr(audio_process, "list_window_apps", lambda: [
        ("Discord.exe", "Discord"), ("msedge.exe", "Edge"), ("VRChat.exe", "VRChat")])
    monkeypatch.setattr(audio_process, "find_pid", lambda n: 5 if n == "VRChat.exe" else None)
    ctx = AppContext(Settings())
    page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
    qtbot.addWidget(page)
    menu = page.multi_menu()
    for index in (0, 2):
        menu.actions()[index].setChecked(True)
    assert ctx.settings.speaker_process == ""       # 菜单收起才生效
    menu.aboutToHide.emit()
    assert ctx.settings.speaker_process == "Discord.exe|VRChat.exe"
    assert page.source_combo.currentData() == "Discord.exe|VRChat.exe"
    assert "Discord + VRChat" in page.source_combo.currentText()
    assert "VRChat" in page.speaker_device_label.text()
    assert "Discord" in page.speaker_device_label.text()
    menu = page.multi_menu()
    assert [a.isChecked() for a in menu.actions()] == [True, False, True]
    for action in menu.actions():
        action.setChecked(False)
    menu.aboutToHide.emit()                         # 全取消：回到整个系统
    assert ctx.settings.speaker_process == "" and page.source_combo.currentIndex() == 0


def test_far_skip_and_name_tags_stay_reachable_in_the_chat_window_view(qtbot, monkeypatch):
    """这两项哪种显示样式下都起作用，切到聊天窗口后不能找不到开关。"""
    pytest.importorskip("PySide6")
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.speaker import SpeakerPage

    monkeypatch.setattr(audio_process, "list_window_apps", lambda: [])
    ctx = AppContext(Settings(speaker_view="window"))
    page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
    qtbot.addWidget(page)
    place, names = page.place_form.widgets, page.names_form.widgets
    place["spatial_far_skip"].setChecked(True)
    for view in ("window", "subtitle"):
        ctx.settings.speaker_view = view
        page._show_view_rows()
        for box in (place["spatial_far_skip"], place["spatial_far_db"], names["spatial_read_name"]):
            assert box.isVisibleTo(page), view
        assert place["spatial_mark"].isVisibleTo(page) == (view == "subtitle")


def test_reading_name_tags_also_turns_the_names_on(qtbot, monkeypatch):
    """名字标在「显示说话人」那个位置：它关着时认出来了也看不到，像是没反应。"""
    pytest.importorskip("PySide6")
    from lcsay import ocr_models
    from lcsay.ui.context import AppContext
    from lcsay.ui.pages import PAGES
    from lcsay.ui.pages.speaker import SpeakerPage

    monkeypatch.setattr(audio_process, "list_window_apps", lambda: [])
    monkeypatch.setattr(ocr_models, "status", lambda: {"installed": True})
    ctx = AppContext(Settings(speaker_show_name=False))
    page = SpeakerPage(ctx, next(p for p in PAGES if p.key == "speaker"))
    qtbot.addWidget(page)
    changed: list[str] = []
    ctx.settings_changed.connect(changed.append)
    widgets, show = page.names_form.widgets, page.look_form.widgets["speaker_show_name"]
    assert not ctx.settings.speaker_show_name and not show.isChecked()
    every = widgets["spatial_name_every_s"]
    assert not every.isVisibleTo(page)              # 没开看名牌时不显示隔多久看一次
    widgets["spatial_read_name"].setChecked(True)
    assert every.isVisibleTo(page)
    assert ctx.settings.speaker_show_name and show.isChecked()
    assert "speaker_show_name" in changed           # 开着的字幕窗口当场跟上
    widgets["spatial_read_name"].setChecked(False)
    assert ctx.settings.speaker_show_name           # 关掉看名牌不动它
    assert Settings.from_dict({"spatial_name_every_s": 99}).spatial_name_every_s == 3.0
