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

    def capturer(pid, on_pcm, stop, alive, _measure):
        attached.append(pid)
        on_pcm(np.ones(48000, dtype=np.float32) * 0.1)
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
