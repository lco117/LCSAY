"""重新生成 README 用的截图。

真起一次 GUI（临时 LCSAY_HOME，不碰用户配置），切页、切主题，用 `QWidget.grab()`
落盘。全部截图都是真实渲染出来的界面，没有一张是手绘或占位图；表格与字幕里的示例
内容是真控件 + 示例数据。不注册全局热键、不开麦克风、不联网。

用法：
    python scripts/make_screenshots.py                 # 全量重出到 docs/assets/
    python scripts/make_screenshots.py --keep          # 保留已有文件（不覆盖）
    python scripts/make_screenshots.py --lang en       # 其它界面语言，文件名加 -en
    python scripts/make_screenshots.py --out _tmp/shots

`grab()` 不依赖屏幕内容，想完全不弹窗可以设 `QT_QPA_PLATFORM=offscreen`
（离屏平台的字体渲染和真实窗口略有差别，正式出图建议不设）。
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

#: 主题 -> [(页面键, 文件名)]
SHOTS = {
    "dark": [("home", "ui-dark.png"), ("home", "ui-dark-table.png"),
             ("stats", "ui-dark-stats.png"), ("asr", "ui-dark-asr.png"),
             ("translate", "ui-dark-translate.png"), ("output", "ui-dark-output.png"),
             ("log", "ui-dark-log.png"), ("about", "ui-dark-model.png")],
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
    today = date.today()
    pattern = [0, 3, 8, 15, 22, 31, 12, 0, 6, 19, 27]
    for i in range(30):
        day = (today - timedelta(days=29 - i)).isoformat()
        n = pattern[i % len(pattern)]
        st.daily[day] = {"sentences": n, "chars": n * 14, "seconds": round(n * 7.4, 1)}
    st.first_used = (today - timedelta(days=29)).isoformat()
    st.last_used = today.isoformat()
    st.save()


def _settings(lang: str):
    from lcsay.settings import Settings

    return Settings(theme="dark", ui_lang=lang, check_updates=False, auto_load_model=False,
                    wizard_done=True, overlay_enabled=True, show_source=True, separator="nl",
                    asr_backend="vulkan", speaker_pin=False)


def _release():
    from lcsay.update import Asset, ReleaseInfo

    asset = Asset("LCSAY-win64.zip", 96 * 1024 * 1024, "https://example.invalid/pkg.zip")
    return ReleaseInfo("v1.3.0", "1.3.0", "v1.3.0", "界面整体换成 Qt，切页不再闪烁。", "",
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

    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from lcsay.i18n import tr
    from lcsay.ui.app import LcsayQtApp
    from lcsay.ui.overlay_bar import OverlayBar
    from lcsay.ui.theme import tokens_for

    app = QApplication.instance() or QApplication(sys.argv[:1])
    shell = LcsayQtApp(app, _settings(args.lang))      # 不调 start()：不抢热键、不开设备
    window = shell.window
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
        if not widget.grab().save(str(target)):
            raise OSError(f"写不出 {target}")
        print(f"write {target.name}  {target.stat().st_size / 1024:.1f} KB")

    assert shell.ctx.session is not None
    start = time.time() - 45 * len(ROWS)
    for index, (src, dst, stt, translate) in enumerate(ROWS):
        shell.ctx.session.add({"ts": start + 45 * index, "src": src, "dst": dst, "stt_ms": stt,
                               "translate_ms": translate, "chatbox": [{"args": [dst]}]})
    shell.ctx.session.set_caption(CAPTION)

    def page(key: str) -> None:
        window.show_page_key(key)
        shell.ctx.flash("")             # 截图里不要出现本机环境的提示
        window.current_page.on_state({"phase": "ready", "level": 0.0})

    for theme, shots in SHOTS.items():
        shell.ctx.set_theme(theme)
        for key, name in shots:
            page(key)
            save(window, name)
        if theme == "dark":
            page("home")
            window.current_page.toggle_btn.setText(tr("停止监听"))
            save(window, "ui-dark-vad-caption.png")
            shell.updates.show_toast(_release())
            save(shell.updates.toast, "update-toast.png")
            shell.updates.hide_toast()

    for size, theme, name in OVERLAYS:
        bar = OverlayBar(tokens_for(theme), size=size)
        bar.show("监听中")
        bar.set_caption(CAPTION)
        bar.set_level(0.42)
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
