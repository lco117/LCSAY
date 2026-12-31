"""录音格式：各格式读写不错位、旧录音压缩不丢东西、导入导出认得新后缀。"""

from __future__ import annotations

import json
import time
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest

from lcsay import history_io, recordings
from lcsay.history_store import RATE, HistoryStore
from lcsay.settings import Settings
from lcsay.squeeze import SqueezeTask, is_busy, left_text


def speech(seconds: float, seed: int = 1) -> np.ndarray:
    """有起伏的谐波，像人声：能看出有没有错位。"""
    t = np.arange(int(seconds * RATE)) / RATE
    pitch = 140 + 40 * np.sin(2 * np.pi * (0.7 + seed * 0.1) * t)
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    wave = sum(np.sin(phase * n) / n for n in range(1, 12))
    return (0.15 * wave * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)


@pytest.fixture()
def store(tmp_path):
    item = HistoryStore(tmp_path / "history")
    yield item
    item.close()


def filled(store: HistoryStore, count: int = 3) -> tuple[str, list[int]]:
    sid = store.new_session(1000.0)
    lines = [store.add_line(sid, "speaker", f"第 {n} 句", ts=1001.0 + n) for n in range(count)]
    for n, line in enumerate(lines):
        store.save_audio(line, speech(1.0 + n * 0.37, n))
    return sid, lines


@pytest.mark.parametrize("key", list(recordings.FORMATS))
@pytest.mark.parametrize("seconds", [0.05, 1.0, 3.123])
def test_round_trip_keeps_length_and_position(key, seconds):
    fmt = recordings.FORMATS[key]
    before = recordings.to_int16(speech(seconds))
    after = recordings.decode(recordings.encode(before, key), fmt.suffix)
    assert len(after) == len(before)
    if seconds >= 1:
        assert recordings.same_sound(before, after, exact=key in ("wav", "flac"))
        moved = np.roll(after, 400)                      # 错开 25 毫秒就该看得出来
        assert not recordings.same_sound(before, moved, exact=False)


def test_bitrates_match_the_sizes_shown_in_settings():
    samples = recordings.to_int16(speech(30))
    for key, fmt in recordings.FORMATS.items():
        if key != "flac":                                # 无损的大小随内容变
            per_hour = len(recordings.encode(samples, key)) / 30 * 3600 / 1e6
            assert per_hour == pytest.approx(fmt.mb_per_hour, rel=0.4), key


def test_settings_default_and_bad_value():
    assert Settings().history_audio_format == recordings.DEFAULT
    assert Settings.from_dict({}).history_audio_format == recordings.DEFAULT
    assert Settings.from_dict({"history_audio_format": "ape"}).history_audio_format \
        == recordings.DEFAULT
    for key in recordings.FORMATS:
        assert Settings.from_dict({"history_audio_format": key}).history_audio_format == key


def test_broken_encoder_still_saves_the_line(store, monkeypatch):
    real = recordings.encode

    def encode(samples, key):
        if key != "wav":
            raise RuntimeError("no codec")
        return real(samples, key)

    monkeypatch.setattr(recordings, "encode", encode)
    line = store.add_line(store.new_session(), "mic", "x")
    assert store.save_audio(line, speech(1), "opus-24").endswith(".wav")
    assert len(store.load_audio(line)) == RATE


@pytest.mark.parametrize("key", ["opus-24", "mp3-24", "flac"])
def test_squeeze_replaces_files_and_counts(store, key):
    sid, lines = filled(store)
    before = {line: store.load_audio(line) for line in lines}
    count, size, seconds = store.squeezable(key)
    assert count == 3 and size == store.audio_bytes() and seconds > 3
    seen = []
    out = store.squeeze(key, pace=lambda done, _seconds: seen.append(done))
    assert (out.done, out.kept, out.cancelled) == (3, 0, False) and sum(seen) == size
    assert out.freed == size - store.audio_bytes() > 0
    files = sorted((store.root / "audio" / sid).iterdir())
    assert {f.suffix for f in files} == {recordings.FORMATS[key].suffix} and len(files) == 3
    for line in lines:
        assert len(store.load_audio(line)) == len(before[line])
    assert store.squeezable(key)[0] == 0
    assert store.squeezable("mp3-16")[0] == (3 if key == "flac" else 0)   # 有损的不再压第二遍


def test_squeeze_can_stop_and_resume(store):
    filled(store)
    calls = []
    out = store.squeeze("opus-24", cancel=lambda: calls.append(1) or len(calls) > 1)
    assert out.cancelled and out.done == 1 and store.squeezable("opus-24")[0] == 2
    assert store.squeeze("opus-24").done == 2


def test_squeeze_keeps_what_it_cannot_verify(store, monkeypatch):
    sid, lines = filled(store, 2)
    store.file(store.line(lines[0])["audio"]).write_bytes(b"RIFF broken")
    monkeypatch.setattr(recordings, "same_sound", lambda *_a, **_k: False)
    out = store.squeeze("opus-24")
    assert out.done == 0 and out.kept == 2
    assert {f.suffix for f in (store.root / "audio" / sid).iterdir()} == {".wav"}


def test_line_removed_while_squeezing_leaves_nothing(store, monkeypatch):
    _sid, lines = filled(store, 1)
    real = recordings.write

    def write(path, data):
        real(path, data)
        store.purge(0, 1)                                # 正好这时候录音被清理

    monkeypatch.setattr(recordings, "write", write)
    assert store.squeeze("opus-24").done == 0
    assert store.line(lines[0])["audio"] == ""
    assert not list((store.root / "audio").rglob("*.*"))


def test_database_restored_from_before_squeezing_still_finds_audio(store):
    _sid, lines = filled(store, 1)
    old = store.line(lines[0])["audio"]
    store.squeeze("opus-24")
    store._run("UPDATE lines SET audio=? WHERE id=?", (old, lines[0]))
    assert store.load_audio(lines[0]) is not None
    store.purge(0, 1)
    assert not list((store.root / "audio").rglob("*.ogg"))


def test_export_and_import_compressed_audio(store, tmp_path):
    sid, lines = filled(store, 2)
    plain, packed = tmp_path / "wav.zip", tmp_path / "opus.zip"
    history_io.export_sessions(store, [sid], plain, with_audio=True)
    assert history_io.read_manifest(plain)["format"] == 1        # 旧版本也能导入
    store.squeeze("opus-24")
    history_io.export_sessions(store, [sid], packed, with_audio=True)
    assert history_io.read_manifest(packed)["format"] == 2
    other = HistoryStore(tmp_path / "other")
    try:
        result = history_io.import_package(other, packed)
        assert result.bad_audio == 0 and len(result.imported) == 1
        for mine, theirs in zip(lines, other.lines(result.imported[0]), strict=True):
            assert theirs["audio"].endswith(".ogg")
            assert np.array_equal(store.load_audio(mine), other.load_audio(theirs["id"]))
    finally:
        other.close()


def test_import_drops_audio_that_does_not_match_its_suffix(store, tmp_path):
    pkg = tmp_path / "odd.zip"
    flac = recordings.encode(recordings.to_int16(speech(1)), "flac")
    with zipfile.ZipFile(pkg, "w") as pack:
        pack.writestr("manifest.json", json.dumps(
            {"format": 2, "sessions": [{"dir": "s001", "title": "x"}]}))
        pack.writestr("sessions/s001/session.json", json.dumps({
            "session": {"uid": "u", "started": 1.0}, "people": {},
            "lines": [{"ts": 1.0, "channel": "mic", "src": "a", "audio": "audio/0001.ogg"},
                      {"ts": 2.0, "channel": "mic", "src": "b", "audio": "audio/0002.mp3"}]}))
        pack.writestr("sessions/s001/audio/0001.ogg", flac)
        pack.writestr("sessions/s001/audio/0002.mp3", b"junk")
    result = history_io.import_package(store, pkg)
    assert result.bad_audio == 2
    assert all(x["audio"] == "" for x in store.lines(result.imported[0]))


def wait_for(check, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "等太久了"
        time.sleep(0.01)


def test_task_pauses_resumes_and_finishes(store):
    filled(store, 4)
    task = SqueezeTask(store, "opus-24")
    task.pause()
    task.start()
    time.sleep(0.3)
    assert task.paused and not task.finished and task.handled == 0
    task.resume()
    wait_for(lambda: task.finished)
    assert task.result.done == 4 and task.fraction() == 1.0 and not task.error


def test_task_stops_while_paused_or_held(store):
    filled(store, 2)
    held = SqueezeTask(store, "opus-24", hold=lambda: True)     # 正在导出：等着
    held.start()
    time.sleep(0.3)
    assert held.handled == 0
    held.stop()
    wait_for(lambda: held.finished)
    assert held.result.cancelled and store.squeezable("opus-24")[0] == 2


def test_remaining_time_follows_recent_speed(store):
    task = SqueezeTask(store, "opus-24")
    task.total = 1000
    assert task.remaining() is None
    task.handled, task._spent = 400, 10.0
    task._recent.extend([(100, 1.0), (100, 3.0)])
    assert task.remaining() == pytest.approx(12.0)               # 剩 600，最近每 100 要 2 秒
    assert "1 分钟" in left_text(12.0) and "5" in left_text(300)
    assert "2" in left_text(7500) and "5" in left_text(7500)


def test_task_slows_down_while_talking():
    assert not is_busy(None) and not is_busy(SimpleNamespace(phase="idle"))
    assert is_busy(SimpleNamespace(phase="recording"))
    assert is_busy(SimpleNamespace(phase="ready", speaker_active=lambda: True))
