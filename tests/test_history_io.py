"""会话导出包与导入：往返、判重、恶意包、回滚。"""

from __future__ import annotations

import json
import zipfile

import numpy as np
import pytest

from lcsay import history_io
from lcsay.history_store import RATE, HistoryStore


@pytest.fixture()
def pair(tmp_path):
    a = HistoryStore(tmp_path / "a")
    b = HistoryStore(tmp_path / "b")
    yield a, b
    a.close()
    b.close()


def tone(seconds: float) -> np.ndarray:
    return np.full(int(seconds * RATE), 0.1, np.float32)


def make_session(store):
    sid = store.new_session(1000.0)
    mine = store.add_line(sid, "mic", "我说的", ts=1001.0, seconds=1.0)
    store.add_translation(mine, "I said")
    theirs = store.add_line(sid, "speaker", "他说的", ts=1003.0, seconds=2.0)
    pid = store.new_person(sid)
    store.rename_person(pid, "小王")
    vec = np.ones(4, np.float32).tobytes()
    store.update_line(theirs, person=pid, how="auto", score=0.9, vec=vec,
                      parts=[{"s": 0, "e": 10, "person": pid, "vec": "AAAA", "text": "他"}])
    store.save_audio(theirs, tone(2.0))
    store.rename_session(sid, "周会")
    return sid


def test_round_trip_with_audio(pair, tmp_path):
    a, b = pair
    sid = make_session(a)
    out = tmp_path / ("x" + history_io.SUFFIX)
    assert history_io.export_sessions(a, [sid], out, with_audio=True) == 1
    result = history_io.import_package(b, out)
    assert len(result.imported) == 1 and result.skipped == 0 and not result.failed
    lines = b.lines(result.imported[0])
    assert [r["src"] for r in lines] == ["我说的", "他说的"]
    assert lines[0]["dst"] == "I said"
    person = b.person(lines[1]["person"])
    assert person["name"] == "小王" and person["library"] == 0
    assert lines[1]["vec"] is None and lines[1]["score"] is None
    assert lines[1]["parts"][0]["person"] == person["id"] and "vec" not in lines[1]["parts"][0]
    assert len(b.load_audio(lines[1]["id"])) == 2 * RATE
    assert b.session(result.imported[0])["title"] == "周会"
    again = history_io.import_package(b, out)
    assert again.skipped == 1 and not again.imported


def test_text_only_has_no_audio_and_no_vectors(pair, tmp_path):
    a, _ = pair
    sid = make_session(a)
    out = tmp_path / "t.zip"
    history_io.export_sessions(a, [sid], out, with_audio=False)
    with zipfile.ZipFile(out) as pack:
        names = pack.namelist()
        assert not any(n.endswith(".wav") for n in names)
        blob = pack.read("sessions/s001/session.json").decode("utf-8")
        assert '"vec"' not in blob and "score" not in blob
        assert "小王" in pack.read("sessions/s001/transcript.md").decode("utf-8")


def test_purged_audio_is_marked(pair, tmp_path):
    a, _ = pair
    sid = make_session(a)
    a.purge(1, 0, now=10 ** 10)
    out = tmp_path / "p.zip"
    history_io.export_sessions(a, [sid], out, with_audio=True)
    with zipfile.ZipFile(out) as pack:
        lines = json.loads(pack.read("sessions/s001/session.json"))["lines"]
    assert all(item["audio"] == "" and item["audio_purged"] for item in lines)


def test_rejects_newer_format_and_garbage(pair, tmp_path):
    _, b = pair
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(history_io.PackageError):
        history_io.import_package(b, bad)
    newer = tmp_path / "new.zip"
    with zipfile.ZipFile(newer, "w") as pack:
        pack.writestr("manifest.json", json.dumps({"format": 99, "sessions": []}))
    with pytest.raises(history_io.PackageError):
        history_io.import_package(b, newer)


def test_rejects_hostile_paths_and_bad_wav(pair, tmp_path):
    _, b = pair
    meta = {"uid": "evil-1", "started": 1.0}
    line = {"ts": 1.0, "channel": "mic", "src": "x", "audio": "audio/../../evil.wav"}
    pkg = tmp_path / "evil.zip"
    with zipfile.ZipFile(pkg, "w") as pack:
        pack.writestr("manifest.json", json.dumps({"format": 1, "sessions": [
            {"dir": "s001", "title": "e"}, {"dir": "../x", "title": "f"},
            {"dir": "s002", "title": "g"}]}))
        pack.writestr("sessions/s001/session.json",
                      json.dumps({"session": meta, "people": {}, "lines": [line]}))
        pack.writestr("sessions/s002/session.json", json.dumps({
            "session": {"uid": "ok-2", "started": 2.0}, "people": {},
            "lines": [{"ts": 2.0, "channel": "mic", "src": "y", "audio": "audio/0001.wav"}]}))
        pack.writestr("sessions/s002/audio/0001.wav", b"RIFFnotreallyawav")
    result = history_io.import_package(b, pkg)
    assert len(result.failed) == 2 and len(result.imported) == 1 and result.bad_audio == 1
    assert b.lines(result.imported[0])[0]["audio"] == ""
    assert not list(tmp_path.rglob("evil.wav"))


def test_cancel_leaves_no_partial_file(pair, tmp_path):
    a, _ = pair
    sid = make_session(a)
    out = tmp_path / "c.zip"
    with pytest.raises(history_io.Cancelled):
        history_io.export_sessions(a, [sid], out, with_audio=True, cancel=lambda: True)
    assert not out.exists() and not list(tmp_path.glob("c.zip*"))


def test_estimate_size(pair):
    a, _ = pair
    sid = make_session(a)
    assert history_io.estimate_size(a, [sid], True) > history_io.estimate_size(a, [sid], False)


def test_import_cancel_keeps_finished_sessions_and_rolls_back_the_current(pair, tmp_path):
    a, b = pair
    first = make_session(a)
    second = a.new_session(2000.0)
    line = a.add_line(second, "speaker", "第二场", ts=2001.0, seconds=1.0)
    a.save_audio(line, tone(1.0))
    out = tmp_path / "two.zip"
    history_io.export_sessions(a, [first, second], out, with_audio=True)
    seen = []

    def cancel() -> bool:                    # 第一场导完后（读第二场录音时）才取消
        seen.append(1)
        return len(b.sessions()) >= 1 and len(seen) > 3

    result = history_io.import_package(b, out, cancel=cancel)
    assert result.cancelled and len(result.imported) == 1
    assert len(b.sessions()) == 1
    assert not any((b.root / "audio").rglob("*.wav")) or all(
        s["id"] == result.imported[0] for s in b.sessions())


@pytest.mark.parametrize("ts", [float("inf"), float("nan"), 1e18, -5])
def test_import_rejects_times_the_ui_cannot_draw(tmp_path, ts):
    """一场里时间不对整场不收：写进库的话历史页每次打开都会出错。"""
    store = HistoryStore(tmp_path / "history")
    package = tmp_path / "bad.lcsay.zip"
    with zipfile.ZipFile(package, "w") as pack:
        pack.writestr("manifest.json", json.dumps({"format": 1, "sessions": [{"dir": "s001"}]}))
        pack.writestr("sessions/s001/session.json", json.dumps(
            {"session": {"uid": "x", "started": 1000.0},
             "lines": [{"ts": ts, "channel": "mic", "src": "a"}]}))
    result = history_io.import_package(store, package)
    assert not result.imported and len(result.failed) == 1
    assert store.sessions() == []
    store.close()
