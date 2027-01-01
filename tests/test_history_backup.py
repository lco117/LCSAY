"""会话历史库：每天备份，坏了从备份恢复，坏库里读得出来的补回来。"""

from __future__ import annotations

import os
import sqlite3
import threading
import time

import pytest

from lcsay import history_backup
from lcsay.history_backup import BACKUP, EVERY_S, MARK, back_up, is_damaged
from lcsay.history_store import HistoryStore
from lcsay.journal import Journal
from lcsay.settings import Settings


def fill(root, count=400):
    store = HistoryStore(root)
    sid = store.new_session()
    for n in range(count):
        store.add_line(sid, "speaker", f"第 {n} 句，写长一点好占满几页。" * 4)
    return store, sid


def close(store):
    store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")     # 全写进主文件，才好弄坏它
    store.close()


def texts(store):
    return [row["src"] for row in store._rows("SELECT src FROM lines ORDER BY id")]


def smash_head(path):
    with open(path, "r+b") as file:
        file.write(b"garbage!" * 512)


def smash_middle(path):
    with open(path, "r+b") as file:
        file.seek(path.stat().st_size // 2 // 4096 * 4096)
        file.write(b"\0" * 4096 * 4)


def test_backs_up_once_a_day(tmp_path):
    store, _sid = fill(tmp_path, 3)
    assert back_up(store.path) and not back_up(store.path)
    assert back_up(store.path, force=True)
    assert back_up(store.path, now=time.time() + EVERY_S + 1)
    with sqlite3.connect(tmp_path / BACKUP) as copy:
        assert copy.execute("SELECT COUNT(*) FROM lines").fetchone()[0] == 3
    copy.close()
    store.close()
    assert not list(tmp_path.glob("*.part"))


def test_deleted_words_do_not_stay_in_the_backup(tmp_path):
    store, _sid = fill(tmp_path, 3)
    gone = store.new_session()
    for _ in range(200):
        store.add_line(gone, "mic", "SECRETWORD" * 20)
    store.delete_session(gone)
    assert back_up(store.path)
    store.close()
    assert b"SECRETWORD" not in (tmp_path / BACKUP).read_bytes()


def test_restores_the_backup_when_the_file_is_ruined(tmp_path):
    store, _sid = fill(tmp_path, 20)
    back_up(store.path)
    close(store)
    smash_head(tmp_path / "history.db")
    again = HistoryStore(tmp_path)
    assert again.recovery is not None and again.recovery.backed_up and again.recovery.lines == 20
    assert again.recovery.kept.is_file()                     # 坏的还在，没有删
    assert again.add_line(again.new_session(), "mic", "还能接着记")
    again.close()
    calm = HistoryStore(tmp_path)
    assert calm.recovery is None and len(texts(calm)) == 21
    calm.close()


def test_what_came_after_the_backup_is_read_back(tmp_path):
    store, sid = fill(tmp_path)
    back_up(store.path)
    store.add_line(sid, "mic", "备份之后说的")
    close(store)
    smash_middle(tmp_path / "history.db")
    assert not back_up(tmp_path / "history.db", force=True)  # 坏的库不拿去盖掉好的备份
    assert (tmp_path / MARK).exists()
    again = HistoryStore(tmp_path)
    found = texts(again)
    assert again.recovery is not None and len(found) == 401 and found[-1] == "备份之后说的"
    assert not (tmp_path / MARK).exists()
    again.close()


def test_starts_over_without_a_backup(tmp_path):
    store, _sid = fill(tmp_path, 5)
    close(store)
    smash_head(tmp_path / "history.db")
    again = HistoryStore(tmp_path)
    assert again.recovery is not None and not again.recovery.backed_up and texts(again) == []
    again.close()


@pytest.mark.parametrize("marked", [True, False])
@pytest.mark.parametrize("smash_backup", [smash_head, smash_middle])
def test_starts_over_when_the_backup_is_ruined_too(tmp_path, marked, smash_backup):
    store, sid = fill(tmp_path)
    back_up(store.path)
    store.add_line(sid, "mic", "备份之后说的")
    close(store)
    (smash_middle if marked else smash_head)(tmp_path / "history.db")
    if marked:
        (tmp_path / MARK).touch()
    ruined = (tmp_path / "history.db").read_bytes()
    smash_backup(tmp_path / BACKUP)
    again = HistoryStore(tmp_path)
    assert again.recovery is not None and not again.recovery.backed_up
    assert again.recovery.kept.read_bytes() == ruined            # 原来那个库没有被盖掉
    assert len(list(tmp_path.glob("history-damaged-*.db"))) == 2
    if marked:
        assert "备份之后说的" in texts(again)
    assert again.add_line(again.new_session(), "mic", "还能接着记")
    again.close()
    calm = HistoryStore(tmp_path)                                # 下次启动一切正常
    assert calm.recovery is None and "还能接着记" in texts(calm)
    calm.close()


def test_a_busy_file_is_not_treated_as_damaged(tmp_path):
    path = tmp_path / "a.db"
    one = sqlite3.connect(path, isolation_level=None)
    one.execute("CREATE TABLE t(x)")
    one.execute("BEGIN EXCLUSIVE")
    two = sqlite3.connect(path, timeout=0)
    with pytest.raises(sqlite3.OperationalError) as caught:
        two.execute("INSERT INTO t VALUES(1)")
    assert not is_damaged(caught.value)
    one.close()
    two.close()


def test_journal_backs_up_and_forgets_deleted_things(tmp_path):
    told = []
    settings = Settings(history_enabled=True)
    journal = Journal(lambda: settings, emit=lambda name, data: told.append((name, data)),
                      root=tmp_path)
    journal.line("mic", "要删掉的话")
    journal.maintain()
    assert journal.wait_idle() and (tmp_path / BACKUP).is_file()
    journal.store.delete_session(journal.session)
    journal.forget_backup()
    assert journal.wait_idle()
    with sqlite3.connect(tmp_path / BACKUP) as copy:
        assert copy.execute("SELECT COUNT(*) FROM lines").fetchone()[0] == 0
    copy.close()
    assert not [name for name, _data in told if name == "history_recovered"]
    journal.close()


def test_journal_left_open_for_days_still_backs_up(tmp_path, monkeypatch):
    settings = Settings(history_enabled=True)
    journal = Journal(lambda: settings, root=tmp_path)
    journal.line("mic", "刚打开")
    assert journal.wait_idle() and not (tmp_path / BACKUP).exists()
    monkeypatch.setattr("lcsay.journal.BACKUP_CHECK_S", 0.0)
    journal.line("mic", "过了很久")
    assert journal.wait_idle() and (tmp_path / BACKUP).is_file()
    before = (tmp_path / BACKUP).stat().st_mtime_ns
    journal.line("mic", "今天已经备份过")
    assert journal.wait_idle() and (tmp_path / BACKUP).stat().st_mtime_ns == before
    journal.close()


def test_deleting_many_things_remakes_the_backup_once(tmp_path, monkeypatch):
    settings = Settings(history_enabled=True)
    journal = Journal(lambda: settings, root=tmp_path)
    store, started, go, forced = journal.store, threading.Event(), threading.Event(), []

    def slow(force=False):
        forced.append(force)
        started.set()
        assert go.wait(5)

    monkeypatch.setattr(store, "back_up", slow)
    journal.forget_backup()
    assert started.wait(5)
    for _ in range(10):                                      # 第一次还在做，又删了十样
        journal.forget_backup()
    go.set()
    assert journal.wait_idle() and forced == [True, True]
    journal.close()


def test_journal_says_when_it_had_to_recover(tmp_path):
    store, _sid = fill(tmp_path, 3)
    back_up(store.path)
    close(store)
    smash_head(tmp_path / "history.db")
    told = []
    journal = Journal(lambda: Settings(), emit=lambda name, data: told.append((name, data)),
                      root=tmp_path)
    assert len(texts(journal.store)) == 3
    ((name, data),) = told
    assert name == "history_recovered" and data["recovery"].lines == 3
    journal.close()


def test_failed_backup_leaves_the_old_one(tmp_path, monkeypatch):
    store, _sid = fill(tmp_path, 2)
    back_up(store.path)
    before = (tmp_path / BACKUP).read_bytes()

    def fail(*_args):
        raise OSError("盘满了")

    monkeypatch.setattr(history_backup.os, "replace", fail)
    assert not back_up(store.path, force=True)
    monkeypatch.undo()
    assert (tmp_path / BACKUP).read_bytes() == before and os.path.exists(store.path)
    store.close()
