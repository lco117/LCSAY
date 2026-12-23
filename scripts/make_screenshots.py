"""重新生成 README 用的截图。

真起一次 GUI（临时 LCSAY_HOME，不碰用户配置），切页、切主题，用 `QWidget.grab()`
落盘。全部截图都是真实渲染出来的界面，没有一张是手绘或占位图；表格与字幕里的示例
内容是真控件 + 示例数据。不注册全局热键、不开麦克风、不联网。

用法：
    python scripts/make_screenshots.py                 # 全量重出到 docs/assets/
    python scripts/make_screenshots.py --keep          # 保留已有文件（不覆盖）
    python scripts/make_screenshots.py --lang en       # 其它界面语言，文件名加 -en
    python scripts/make_screenshots.py --out _tmp/shots

窗口都带 `WA_DontShowOnScreen`：走系统原生平台渲染字体，但屏幕上什么也不弹。
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

WINDOW_SIZE = (1200, 820)

ROWS = [
    ("今天天气不错，我们一起去打游戏吧", "今日は天気がいいね、一緒にゲームをしよう", 268, 341),
    ("这个方案可行吗？", "この案は実現可能かな？", 212, 356),
    ("稍等我一下，马上回来", "ちょっと待って、すぐ戻るね", 196, 402),
    ("你玩什么角色？", "どんなキャラをやってる？", 187, 328),
    ("昨天那局打得太离谱了", "昨日の試合はひどすぎたね", 243, 377),
    ("我先去换个装备", "先に装備を変えてくるね", 205, 349),
]
CAPTION = "今日は天気がいいね、一緒にゲームをしよう"
#: 频谱柱的示例值（一帧说话声：低中频高、高频渐低）
BANDS = [0.12, 0.34, 0.58, 0.82, 0.71, 0.76, 0.69, 0.52, 0.57, 0.44, 0.39, 0.48, 0.41, 0.22]
#: 首页气泡里「正在说」的那一句：(已确认, 还在猜)
LIVE = ("今天晚上要不要一起", "去打副本")
#: 扬声器窗口里对面说的话：界面语言 -> [(原文, 译文)]
HEARD = {
    "zh": [("こんばんは、聞こえますか？", "晚上好，听得到吗？"),
           ("このワールド、すごくきれいですね", "这个世界好漂亮啊"),
           ("次はどこに行きましょうか", "接下来去哪里呢")],
    "en": [("こんばんは、聞こえますか？", "Good evening, can you hear me?"),
           ("このワールド、すごくきれいですね", "This world is really beautiful"),
           ("次はどこに行きましょうか", "Where should we go next?")],
    "ko": [("こんばんは、聞こえますか？", "안녕하세요, 들리세요?"),
           ("このワールド、すごくきれいですね", "이 월드 정말 예쁘네요"),
           ("次はどこに行きましょうか", "다음엔 어디로 갈까요?")],
    "es": [("こんばんは、聞こえますか？", "Buenas noches, ¿me oyes?"),
           ("このワールド、すごくきれいですね", "Este mundo es precioso"),
           ("次はどこに行きましょうか", "¿Adónde vamos ahora?")],
    "de": [("こんばんは、聞こえますか？", "Guten Abend, hörst du mich?"),
           ("このワールド、すごくきれいですね", "Diese Welt ist wirklich schön"),
           ("次はどこに行きましょうか", "Wohin gehen wir als Nächstes?")],
    "ru": [("こんばんは、聞こえますか？", "Добрый вечер, меня слышно?"),
           ("このワールド、すごくきれいですね", "Этот мир очень красивый"),
           ("次はどこに行きましょうか", "Куда пойдём дальше?")],
    "ja": [("Good evening, can you hear me?", "こんばんは、聞こえますか？"),
           ("This world is really beautiful", "このワールド、すごくきれいですね"),
           ("Where should we go next?", "次はどこに行きましょうか")],
}

#: 主题 -> [(页面键, 文件名)]
SHOTS = {
    "dark": [("home", "ui-dark.png"), ("home", "ui-dark-table.png"),
             ("stats", "ui-dark-stats.png"), ("asr", "ui-dark-asr.png"),
             ("translate", "ui-dark-translate.png"), ("output", "ui-dark-output.png"),
             ("about", "ui-dark-model.png"), ("hotwords", "ui-dark-hotwords.png"),
             ("ocr", "ui-dark-ocr.png"), ("vr", "ui-dark-vr.png"),
             ("speaker", "ui-dark-speaker.png"), ("interpret", "ui-dark-interpret.png"),
             ("sounds", "ui-dark-sounds.png"), ("pet", "ui-dark-pet.png"),
             ("board", "ui-dark-board.png"), ("plugins", "ui-dark-plugins.png")],
    "light": [("home", "ui-light.png"), ("home", "ui-light-table.png"),
              ("stats", "ui-light-stats.png"), ("asr", "ui-light-asr.png"),
              ("output", "ui-light-output.png"), ("about", "ui-light-model.png")],
}
OVERLAYS = (("medium", "dark", "overlay-dark.png"), ("small", "light", "overlay-light.png"),
            ("large", "dark", "overlay-large.png"))


def _seed_stats(home: Path) -> None:
    """给统计页灌一份示例数据（只写数字，不含任何文本）。"""
    from lcsay.stats import Stats

    st = Stats.load(home / "stats.json")
    st.sentences = 1284
    st.chars_target = 18420
    st.chars_source = 21033
    st.sessions = 47
    st.recording_seconds = 9275.0
    st.longest_session = 812.0
    st.stt_seconds = 268.4
    st.stt_count = 1240
    st.translate_seconds = 431.9
    st.translate_count = 1275
    st.guard_rejected = 63
    st.retries = 21
    st.failed = 4
    st.osc_sent = 1198
    st.clipboard_writes = 52
    st.model_loads = 3
    st.model_load_seconds = 5.6
    st.asr_backend = "vulkan"
    st.by_target = {"ja": 968, "en": 214, "ko": 61, "de": 27, "es": 14}
    st.by_source = {"zh": 1284}
    channels = {"mic": (968, 214, 339), "speaker": (241, 236, 352), "ocr": (75, 410, 388)}
    for channel, (n, stt_ms, translate_ms) in channels.items():       # 分通道那一块
        st.by_channel[channel] = n
        st.channel_stt_count[channel] = st.channel_translate_count[channel] = n
        st.channel_stt_seconds[channel] = n * stt_ms / 1000
        st.channel_translate_seconds[channel] = n * translate_ms / 1000
    today = date.today()
    pattern = [0, 3, 8, 15, 22, 31, 12, 0, 6, 19, 27]
    for i in range(90):
        day = (today - timedelta(days=89 - i)).isoformat()
        n = pattern[i % len(pattern)]
        st.daily[day] = {"sentences": n, "chars": n * 14, "seconds": round(n * 7.4, 1)}
    st.first_used = (today - timedelta(days=89)).isoformat()
    st.last_used = today.isoformat()
    st.save()


#: 示例世界名（虚构）
WORLDS = ("Sakura Terrace", "Midnight Café", "Cloud Harbor")
#: 声纹库里示例人物的名字
NAMES = {"zh": ("小雪", "阿凯"), "ja": ("ゆき", "けん")}


def _seed_history(store, lang: str) -> str:
    """给会话历史页灌几场示例会话，返回最新一场的 id。"""
    import numpy as np

    heard = HEARD.get(lang, HEARD["en"])
    now = time.time()
    people: list[int] = []
    sid = ""
    for days, world in zip((3, 1, 0), WORLDS, strict=True):
        start = now - days * 86400 - 1800 - days * 4000     # 错开钟点，活跃时段那张才有起伏
        sid = store.new_session(start)
        store.add_event(sid, "world", world, start, 6 + days)
        if not people:
            for name in NAMES.get(lang, ("Yuki", "Ken")):
                pid = store.new_person(sid)
                store.show_person(pid)
                store.rename_person(pid, name)
                store.set_library(pid)
                store.add_print(pid, np.ones(4, np.float32), clip=np.zeros(16000, np.float32))
                people.append(pid)
        for index, (src, dst) in enumerate(heard):
            at = start + 90 * index
            line = store.add_line(sid, "speaker", src, ts=at, seconds=3.2)
            store.add_translation(line, dst)
            store.update_line(line, person=people[index % 2], how="auto")
            mine_src, mine_dst = ROWS[index][:2]
            line = store.add_line(sid, "mic", mine_src, ts=at + 40, seconds=2.6)
            store.add_translation(line, mine_dst)
    return sid


#: 音效包页的示例条目：(名字, 秒数, 热键)
CLIPS = (("bruh", 1.2, "Ctrl+Num1"), ("airhorn", 2.6, "Ctrl+Num2"), ("drumroll", 4.0, ""))


def _seed_sounds(home: Path) -> list[dict]:
    """生成几段静音当示例音效（文件要真的在，页面才不会标「丢失」）。"""
    import wave

    from lcsay.soundpad import import_files

    sources = []
    for name, seconds, _key in CLIPS:
        path = home / f"{name}.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(bytes(int(seconds * 16000) * 2))
        sources.append(path)
    items, _failed = import_files(sources, [])
    for item, (_name, _seconds, key) in zip(items, CLIPS, strict=True):
        item["hotkey"] = key
    return items


def _rules(lang: str) -> list[dict]:
    """规则区的示例。"""
    words = {"zh": ("退下", "哈哈哈"), "ja": ("ないしょ", "ウケる")}
    word, tail = words.get(lang, ("secret", "haha"))
    return [{"where": "src", "find": word, "action": "skip", "text": ""},
            {"where": "src", "find": tail, "action": "append", "text": " www"}]


#: 首页示例场景的名字：日语、英语、只发原文
SCENES = {"zh": ("日语", "英语", "只发原文"), "ja": ("日本語", "英語", "原文のみ"),
          "de": ("Japanisch", "Englisch", "Nur Original"), "ko": ("일본어", "영어", "원문만"),
          "es": ("Japonés", "Inglés", "Solo original"),
          "ru": ("Японский", "Английский", "Только оригинал")}


def _seed_scenes(ctx, lang: str) -> None:
    """存三个示例场景，停在第一个。"""
    s, names = ctx.settings, SCENES.get(lang, ("Japanese", "English", "Original only"))
    ctx.scenes.save_as(names[0])
    s.target_lang, s.tts_target_lang = "en", "en"
    ctx.scenes.save_as(names[1])
    s.translate_enabled = False
    ctx.scenes.save_as(names[2])
    ctx.scenes.switch(s.scenes[0]["id"])


#: 气泡看板页的示例内容：界面语言 -> (名字, 挂机语, 已挂)
BOARDS = {"zh": ("挂机", "正在挂机，有事请留言~", "已挂"),
          "ja": ("離席", "離席中です。メッセージを残してね～", "離席"),
          "ko": ("자리 비움", "자리 비움 중이에요~", "경과"),
          "de": ("Abwesend", "Bin gerade weg~", "weg seit"),
          "es": ("Ausente", "Estoy ausente~", "fuera"),
          "ru": ("Отошёл", "Я отошёл~", "нет уже"),
          "en": ("AFK", "I'm AFK, leave a message~", "away")}
#: 看板变量的示例值：不读本机硬件，也不把正在听的歌拍进去
BOARD_VALUES = {"song": "Night Drive", "artist": "Sample Band", "song_time": "1:24/3:36",
                "song_bar": 0.39, "cpu": "23%", "cpu_bar": 0.23, "gpu": "61%", "gpu_bar": 0.61,
                "gpu_name": "RTX 4070", "gpu_temp": "64℃"}


def _seed_plugin(shell, home: Path) -> None:
    """插件页的截图：把兄弟仓库里的点歌装进临时目录并启用；官方清单不联网。"""
    import shutil

    source = ROOT.parent / "lcsay-plugins" / "songrequest"
    host = shell.ctx.engine.plugins
    target = host.root() / "songrequest"
    if source.is_dir() and not target.exists():
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    shell.ctx.settings.plugins_enabled = "songrequest"


def _seed_board(ctx, lang: str) -> None:
    from lcsay import board

    name, idle, away = BOARDS.get(lang, BOARDS["en"])
    item = board.create(name, [[idle, "{time} · " + away + " {afk}", "{line}",
                                "♪ {song} - {artist}", "CPU {cpu_bar} {cpu}",
                                "GPU {gpu_bar} {gpu}"], ["{gpu_name} {gpu_temp}"]])
    item["bar"] = "squares"                 # 默认的 ░ 在桌面字体下发虚
    ctx.settings.boards, ctx.settings.board_current = [item], item["id"]
    assert ctx.board is not None
    ctx.board._timer.stop()                 # 截图时不往本机的 VRChat 发东西
    ctx.board.sources.values = lambda: dict(BOARD_VALUES)


def _settings(lang: str):
    from lcsay.settings import HOTWORD_EXAMPLE, Settings

    return Settings(theme="dark", ui_lang=lang, check_updates=False, auto_load_model=False,
                    wizard_done=True, overlay_enabled=True, show_source=True, separator="nl",
                    asr_backend="edge", speaker_pin=False,
                    speaker_source_lang="en" if lang == "ja" else "ja",
                    speaker_target_lang=lang, ocr_enabled=True,
                    hotword_enabled=True, hotwords=HOTWORD_EXAMPLE, tts_enabled=True,
                    rules=_rules(lang))


#: 更新提示里的示例发布说明（版本号是虚构的下一版，所以只放占位句）
NOTES = {
    "zh": "这里显示新版本的更新摘要。",
    "en": "A short summary of what changed appears here.",
    "ja": "ここに更新内容の概要が表示されます。",
}


def _release(lang: str):
    from lcsay.update import Asset, ReleaseInfo

    asset = Asset("LCSAY-win64.zip", 55 * 1024 * 1024, "https://example.invalid/pkg.zip")
    return ReleaseInfo("v1.6.7", "1.6.7", "v1.6.7", NOTES.get(lang, NOTES["en"]), "",
                       "https://github.com/lco117/LCSAY/releases", zip_asset=asset)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--lang", default="zh",
                        choices=["zh", "en", "ja", "de", "ko", "es", "ru"],
                        help="界面语言；zh 用原文件名，其它语言加 -<lang> 后缀")
    parser.add_argument("--out", default=str(ROOT / "docs" / "assets"))
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suffix = "" if args.lang == "zh" else f"-{args.lang}"

    # 临时 home：避免读写真实的 %LOCALAPPDATA%/LCSAY
    home = Path(tempfile.mkdtemp(prefix="lcsay-shot-"))
    os.environ["LCSAY_HOME"] = str(home)
    _seed_stats(home)

    from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
    from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget

    from lcsay import audio_process
    from lcsay.i18n import tr
    from lcsay.probes import OK, Probe
    from lcsay.ui.app import LcsayQtApp
    from lcsay.ui.overlay_bar import OverlayBar
    from lcsay.ui.pin_window import PinWindow
    from lcsay.ui.subtitle import SubtitleWindow, preview_entries
    from lcsay.ui.subtitle_paint import SubtitleStyle
    from lcsay.ui.theme import tokens_for
    from lcsay.ui.widgets.vr_shortcuts_editor import VrShortcutsEditor

    # 「监听来源」列的是本机开着的窗口（带标题），别进截图
    windows = [("VRChat.exe", "VRChat"), ("msedge.exe", "Microsoft Edge")]
    audio_process.list_window_apps = lambda: windows
    audio_process.find_pid = lambda _exe: None

    app = QApplication.instance() or QApplication(sys.argv[:1])
    settings = _settings(args.lang)
    settings.soundpad_items = _seed_sounds(home)
    shell = LcsayQtApp(app, settings)                   # 不调 start()：不抢热键、不开设备
    window = shell.window
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(*WINDOW_SIZE)
    window.show()

    def settle(ms: int = 350) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def save(widget, name: str) -> None:
        path = Path(name)
        target = out / (path.stem + suffix + path.suffix)
        if args.keep and target.exists():
            print(f"skip  {target.name}")
            return
        settle()
        for label in widget.findChildren(QLabel):       # 临时目录里带本机用户名，别进截图
            text = label.text()
            temp = Path(os.environ["LCSAY_HOME"])
            for path_text in (str(temp), temp.as_posix()):
                text = text.replace(path_text, r"%LOCALAPPDATA%\LCSAY")
            output = tr("默认输出：{name}")               # 本机声卡名同样换掉
            if text.startswith(output.split("{name}")[0]):
                text = output.format(name="Speakers (High Definition Audio)")
            if text != label.text():
                label.setText(text)
        settle(100)
        if not widget.grab().save(str(target)):
            raise OSError(f"写不出 {target}")
        print(f"write {target.name}  {target.stat().st_size / 1024:.1f} KB")

    _seed_scenes(shell.ctx, args.lang)
    _seed_board(shell.ctx, args.lang)
    assert shell.ctx.session is not None
    start = time.time() - 45 * len(ROWS)
    for index, (src, dst, stt, translate) in enumerate(ROWS):
        shell.ctx.session.add({"ts": start + 45 * index, "src": src, "dst": dst, "stt_ms": stt,
                               "translate_ms": translate,
                               "chatbox": [{"address": "/chatbox/input",
                                            "args": [f"{dst}{chr(10)}({src})", True, False]}]})
    assert shell.ctx.health is not None
    for name in shell.ctx.health.probes:            # 没 start：状态点用示例值
        shell.ctx.health.set(name, Probe(OK, "OK"))
    assert shell.ctx.engine is not None             # 朗读也没起线程：卡片状态用示例值
    shell.ctx.engine.tts.status = ("ok", "CABLE Input (VB-Audio Virtual Cable)")

    def page(key: str, live: bool = False) -> None:
        shell.ctx.settings.board_enabled = key == "board"      # 只在这一页开着
        if key == "plugins":            # 装一个点歌（复制仓库里的，不联网查官方清单）
            _seed_plugin(shell, home)
        window.show_page_key(key)
        if key == "plugins":            # 官方清单不联网：用空的，别让网络状况进截图
            plugins = window.current_page
            plugins._catalog, plugins._catalog_error, plugins._fetching = [], "", False
            plugins.rebuild()
        shell.ctx.flash("")             # 截图里不要出现本机环境的提示
        if key == "home":               # live：气泡里正在出字；否则停着上一条发出去的
            assert shell.ctx.session is not None
            shell.ctx.session.set_caption(*(LIVE if live else ("", "")))
        state = {"phase": "recording" if live else "ready", "level": 0.45 if live else 0.0,
                 "spectrum": BANDS if live else None, "recording_s": 7.0 if live else 600.0}
        for _ in range(30):             # 频谱柱是逐帧回落的：多喂几帧让它落到位
            window.current_page.on_state(state)

    journal = shell.ctx.engine.journal          # 先灌历史：统计页的世界和常聊的人要用
    assert journal is not None
    sid = _seed_history(journal.store, args.lang)

    for theme, shots in SHOTS.items():
        shell.ctx.set_theme(theme)
        for key, name in shots:
            table = name.endswith("-table.png")
            page(key, live=key == "home" and not table)
            if table:                   # 表格那张展开一行，让详情看得见
                home = window.current_page
                home._on_row_double_clicked(home.model.index(1, 0))
            save(window, name)
            if name == "ui-dark-stats.png":         # 统计页一屏放不下：再拍下半截
                area = window.current_page.findChild(QScrollArea)
                bar = area.verticalScrollBar()
                bar.setValue(window.current_page.body.itemAt(3).geometry().top() - 12)
                save(window, "ui-dark-stats-more.png")
                bar.setValue(0)
            if table:
                window.current_page._hide_detail()
                window.current_page.table.clearSelection()      # 别带到下一个主题的图里
        if theme == "dark":
            shell.updates.toast.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            shell.updates.show_toast(_release(args.lang))
            save(shell.updates.toast, "update-toast.png")
            shell.updates.hide_toast()

    shell.ctx.set_theme("dark")
    page("history")
    window.current_page.on_shown()
    save(window, "ui-dark-history.png")
    window.current_page.open_session(sid)
    save(window, "ui-dark-history-chat.png")

    editor = VrShortcutsEditor(shell.ctx, window)
    editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    editor.resize(1320, 780)
    editor.show()
    save(editor, "vr-shortcuts.png")
    editor.close()

    pin = PinWindow(tokens_for("dark"), title=tr("扬声器通道"), width=520, lines=7)
    pin.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    pin.show()
    pin.set_status(tr("识别中"))
    now = time.time()
    heard = HEARD.get(args.lang, HEARD["en"])
    for index, (src, dst) in enumerate(heard):
        pin.feed.add_row(src, dst, ts=now - 12 * (len(heard) - index))
    for button in pin.buttons.values():     # 平时鼠标进窗口才出现
        button.show()
    save(pin, "speaker-window.png")
    pin.close()

    subtitles = SubtitleWindow(QPoint(600, 400), locked=True)
    subtitles.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    subtitles.render_entries(preview_entries(3, True, False, show_name=False),
                             SubtitleStyle.from_settings(settings), 70)
    backdrop = QImage(subtitles.size(), QImage.Format.Format_ARGB32)
    painter = QPainter(backdrop)                        # 字幕本身透明：垫一层场景色
    shade = QLinearGradient(0, 0, 0, backdrop.height())
    shade.setColorAt(0, QColor("#5a7aa8"))
    shade.setColorAt(1, QColor("#2b3548"))
    painter.fillRect(backdrop.rect(), shade)
    subtitles.render(painter, QPoint(), renderFlags=QWidget.RenderFlag.DrawChildren)
    painter.end()
    probe = QImage(subtitles.size(), QImage.Format.Format_ARGB32)
    probe.fill(0)                       # 窗口固定高度、字幕贴底：按有字的范围裁
    painter = QPainter(probe)
    subtitles.render(painter, QPoint(), renderFlags=QWidget.RenderFlag.DrawChildren)
    painter.end()
    rows = [y for y in range(probe.height())
            if any(probe.pixelColor(x, y).alpha() for x in range(0, probe.width(), 4))]
    top = max(0, (rows[0] if rows else 0) - 70)
    bottom = min(backdrop.height(), (rows[-1] if rows else backdrop.height()) + 40)
    keep = min(720, backdrop.width())                   # 两边空着的部分裁掉
    backdrop = backdrop.copy((backdrop.width() - keep) // 2, top, keep, bottom - top)
    if not backdrop.save(str(out / f"subtitle{suffix}.png")):
        raise OSError("写不出字幕图")
    print(f"write subtitle{suffix}.png")
    subtitles.close()

    for size, theme, name in OVERLAYS:
        bar = OverlayBar(tokens_for(theme), size=size)
        for part in (bar.capsule, bar.grip):
            part.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        bar.show("监听中")
        bar.set_caption(CAPTION)
        bar.set_audio(0.42, BANDS)
        save(bar.capsule, name)             # 胶囊外是透明的
        bar.close()

    shell.updates.close()
    shell.startup.close()
    print("done")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)                          # 引擎的后台线程不用等
