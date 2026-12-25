"""会话历史里的 VRChat 照片：按文件名里的时间找，插进聊天记录，点开看原图。"""

from __future__ import annotations

import json
import os
import time

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage

from lcsay import vrchat_photos
from lcsay.i18n import current_language, set_language
from lcsay.journal import Journal
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.history.chat_view import ALL, PHOTOS
from lcsay.ui.history.photos import THUMB_H, THUMB_MAX_W, Album, PhotoRow, Thumb
from lcsay.ui.pages import PAGES, page_index
from lcsay.ui.pages.history import HistoryPage
from lcsay.vrchat_photos import PhotoBook, photo_dir, read_name


def shoot(root, ts, size=(192, 108), month=True):
    """在照片文件夹里放一张 VRChat 照片。"""
    local = time.localtime(ts)
    folder = root / time.strftime("%Y-%m", local) if month else root
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S", local)
    path = folder / f"VRChat_{stamp}.{int(ts % 1 * 1000):03d}_{size[0]}x{size[1]}.png"
    image = QImage(*size, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.darkCyan)
    assert image.save(str(path))
    return path


def test_name_gives_time_and_size(tmp_path):
    photo = read_name(tmp_path / "VRChat_2026-12-25_01-11-03.687_1920x1080.png")
    assert photo is not None and (photo.width, photo.height) == (1920, 1080)
    assert time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(photo.ts)) == "2026-12-25 01:11:03"
    assert photo.ts % 1 == pytest.approx(0.687, abs=0.001)
    for name in ("photo.png", "VRChat_2026-12-25_01-11-03.687_1920x1080.txt",
                 "VRChat_2026-99-25_01-11-03.687_1920x1080.png",
                 "VRChat_2026-12-25_01-11-03.687_0x0.png"):
        assert read_name(tmp_path / name) is None


def test_finds_across_months_and_unsorted_folders(tmp_path):
    new_year = time.mktime((2027, 1, 1, 0, 0, 0, 0, 0, -1))
    shots = [shoot(tmp_path, new_year - 60), shoot(tmp_path, new_year + 60),
             shoot(tmp_path, new_year + 5, month=False)]
    shoot(tmp_path, new_year + 9000)
    found = PhotoBook(tmp_path).between(new_year - 100, new_year + 100)
    assert [p.path for p in found] == [shots[0], shots[2], shots[1]]
    assert PhotoBook(tmp_path / "没有这个文件夹").between(0.0, 100.0) == []


def test_new_photos_show_up(tmp_path):
    book, now = PhotoBook(tmp_path), time.time() // 1
    first = shoot(tmp_path, now)
    assert len(book.between(now - 10, now + 10)) == 1
    shoot(tmp_path, now + 2)
    os.utime(first.parent, (now + 50, now + 50))        # 有的文件系统时间不够细，这里说死它变了
    assert len(book.between(now - 10, now + 10)) == 2


def test_folder_can_be_moved_in_vrchat_config(tmp_path, monkeypatch):
    monkeypatch.setattr(vrchat_photos, "log_dir", lambda: tmp_path)
    assert photo_dir(tmp_path / "Pictures") == tmp_path / "Pictures" / "VRChat"
    (tmp_path / "config.json").write_text(json.dumps({"picture_output_folder": "E:/shots"}))
    assert photo_dir(tmp_path / "Pictures").as_posix() == "E:/shots"
    for broken in ("[]", "{", "null"):
        (tmp_path / "config.json").write_text(broken)
        assert photo_dir(tmp_path) == tmp_path / "VRChat"


@pytest.fixture
def page(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    settings = Settings(ui_lang="zh")
    ctx = AppContext(settings)
    journal = Journal(lambda: settings, root=tmp_path / "history")
    ctx.engine = type("Engine", (), {"journal": journal, "player": None})()
    store, start = journal.store, time.time() - 1000
    sid = store.new_session(start)
    store.add_line(sid, "mic", "看这边", ts=start + 10)
    store.add_line(sid, "speaker", "拍好了", ts=start + 100)
    widget = HistoryPage(ctx, PAGES[page_index("history")])
    qtbot.addWidget(widget)
    widget.hub.book = PhotoBook(tmp_path / "VRChat")
    widget.resize(1000, 700)
    widget.sid, widget.start, widget.root = sid, start, tmp_path / "VRChat"
    widget.show()
    yield widget
    journal.close()
    set_language(previous)


def test_photos_sit_between_the_lines(page, qtbot, monkeypatch):
    shots = [shoot(page.root, page.start + 50 + n) for n in range(5)]
    shoot(page.root, page.start - 500)                       # 开始之前拍的不算
    page.open_session(page.sid)
    chat = page.chat
    (row,) = chat.findChildren(PhotoRow)
    first, second = (chat.bubbles[n][1] for n in sorted(chat.bubbles))
    order = [chat.list.itemAt(i).widget() for i in range(chat.list.count())]
    assert order.index(first) < order.index(row) < order.index(second)
    assert [t.photo.path for t in row.thumbs] == shots
    assert row.face.letter and row.name.text()               # 像我发的消息：有头像、有名字
    assert row.face.geometry().right() == row.width() - 1
    assert all(t.geometry().right() < row.face.x() for t in row.thumbs)
    opened = []
    monkeypatch.setattr(row, "_open", opened.append)
    row.thumbs[1].click()
    assert opened == [shots[1]]


def test_only_photos_and_back(page, qtbot):
    shoot(page.root, page.start + 50)
    page.open_session(page.sid)
    chat = page.chat
    chat.set_filter(PHOTOS)
    assert not chat.bubbles and len(chat.photos) == 1
    chat.jump_time(page.start + 50)
    assert chat.filter == ALL and len(chat.bubbles) == 2
    chat.set_filter(PHOTOS)
    chat.search.setText("拍好")                              # 照片里没有字可搜：回到全部
    assert chat.filter == ALL


def test_switch_turns_them_off(page):
    shoot(page.root, page.start + 50)
    page.hub.ctx.settings.history_photos = False
    page.open_session(page.sid)
    assert page.chat.photos == [] and page.chat.findChildren(PhotoRow) == []


def test_rows_wrap_and_never_overlap(qtbot, tmp_path):
    now = time.time() // 1
    sizes = ((192, 108), (108, 192), (400, 100), (192, 108), (192, 108))
    photos = [read_name(shoot(tmp_path, now + n, size)) for n, size in enumerate(sizes)]
    row = PhotoRow(Album(), photos, lambda _p: None, None, None)
    qtbot.addWidget(row)
    for width in (300, 520, 1200):
        row.resize(width, row.heightForWidth(width))
        row.show()
        areas = [t.geometry() for t in row.thumbs]
        assert all(row.rect().contains(a) for a in areas), width
        assert not any(a.intersects(b) for i, a in enumerate(areas) for b in areas[i + 1:])
    assert all(t.height() == THUMB_H and t.width() <= THUMB_MAX_W for t in row.thumbs)


def test_thumbnails_load_in_the_background(qtbot, tmp_path):
    good = shoot(tmp_path, time.time())
    bad = good.with_name(good.name.replace("192x108", "192x109"))
    bad.write_bytes(b"not an image")
    album = Album()
    for path, empty in ((good, False), (bad, True)):
        with qtbot.waitSignal(album.loaded):
            assert album.get(path, QSize(96, 54)) is None
        image = album.get(path, QSize(96, 54))
        assert image is not None and image.isNull() is empty
        thumb = Thumb(album, read_name(path), None)
        qtbot.addWidget(thumb)
        assert not thumb.grab().isNull()                     # 坏图只画一个空框，不报错


def test_thumbnail_memory_is_capped(monkeypatch, tmp_path):
    from lcsay.ui.history import photos

    monkeypatch.setattr(photos, "KEEP_BYTES", 40_000)
    album = Album()
    for n in range(5):
        album._store(tmp_path / str(n), QImage(64, 64, QImage.Format.Format_RGB32))     # 16 KB
    assert [p.name for p in album._ready] == ["3", "4"] and album._size <= 40_000
    kept = album._size
    album._store(tmp_path / "4", QImage(64, 64, QImage.Format.Format_RGB32))    # 同一张又读一遍
    assert album._size == kept
