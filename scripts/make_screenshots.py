"""重新生成 README 用的截图。

真起一次 GUI（临时 LCSAY_HOME，不碰用户配置），切页签、切主题、调悬浮条，
再用 scripts/capture_window.py 的 GDI 抓图落盘。全部截图都是这台机器上
真实渲染出来的界面，没有一张是手绘或占位图。

用法：
    python scripts/make_screenshots.py            # 全量重出
    python scripts/make_screenshots.py --keep     # 保留已有文件（不覆盖）

说明：
- 窗口用 PrintWindow 抓客户区；悬浮条是分层窗口，必须先 set_transparent(False)
  才抓得到（圆角外露 backdrop），抓完再恢复。
- 表格里的示例内容是真控件 + 示例数据（界面本来就靠 _append_row 填），
  不是贴图。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets"
sys.path.insert(0, str(ROOT / "src"))

# 临时 home：避免读写真实的 %LOCALAPPDATA%/LCSAY
SHOT_HOME = ROOT / "_tmp" / "shot-home"
os.environ["LCSAY_HOME"] = str(SHOT_HOME)

_spec = importlib.util.spec_from_file_location(
    "capture_window", ROOT / "scripts" / "capture_window.py")
capture_window = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(capture_window)  # type: ignore[union-attr]

ROWS = [
    ("今天天气不错，我们一起去打游戏吧", "今日は天気がいいね、一緒にゲームをしよう", 268, 341),
    ("这个方案可行吗？", "この案は実現可能かな？", 212, 356),
    ("稍等我一下，马上回来", "ちょっと待って、すぐ戻るね", 196, 402),
    ("你玩什么角色？", "どんなキャラをやってる？", 187, 328),
    ("昨天那局打得太离谱了", "昨日の試合はひどすぎたね", 243, 377),
    ("我先去换个装备", "先に装備を変えてくるね", 205, 349),
]

CAPTION = "今日は天気がいいね、一緒にゲームをしよう"
OVERLAY_TEXT = "今日は天気がいいね、一緒にゲームをしよう"


CURRENT_LANG = "zh"
SUFFIX = ""          # 由 --lang 设置；zh 不加后缀


def named(name: str) -> Path:
    """按语言给文件名加后缀：ui-dark.png / ui-dark-en.png。"""
    path = Path(name)
    return OUT / (path.stem + SUFFIX + path.suffix)


def pump(root, times: int = 14) -> None:
    for _ in range(times):
        root.update_idletasks()
        root.update()
        time.sleep(0.02)


def snap_window(root, app, path: Path) -> Path:
    """抓主窗口客户区（PrintWindow）。"""
    pump(root)
    hwnd = root.winfo_id()
    width, height = root.winfo_width(), root.winfo_height()
    return Path(capture_window.capture(hwnd, width, height, str(path)))


def snap_widget(root, widget, path: Path) -> Path:
    """抓任意子控件的屏幕区域（悬浮条这类分层窗口只能走屏幕抓取）。"""
    pump(root)
    x, y = widget.winfo_rootx(), widget.winfo_rooty()
    width, height = widget.winfo_width(), widget.winfo_height()
    return Path(capture_window.capture_screen((x, y, (width, height)), str(path)))


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """取窗口在屏幕上的物理像素矩形（GetWindowRect）。

    不能用 Tk 的 winfo_rootx/winfo_width：高分屏下 Tk 给的是逻辑坐标
    （app 里 tk scaling 设了 1.25），直接喂给 GDI 的 BitBlt 会抓偏 —— 抓出来的
    是屏幕别处的内容。
    """
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def snap_overlay(root, app, size: str, path: Path) -> Path:
    app.overlay.configure_style(size=size)
    app.overlay.show(OVERLAY_TEXT)                  # 先显示（show 会恢复透明）
    app.overlay.set_transparent(False, backdrop="#2b3138")   # 再关掉键色
    app.overlay.set_level(0.42)
    pump(root, 20)
    try:
        hwnd = app.overlay._toplevel_hwnd()
        x, y, width, height = _window_rect(hwnd)
        return Path(capture_window.capture_screen((x, y, (width, height)), str(path)))
    finally:
        app.overlay.set_transparent(True)
        app.overlay.hide()
        pump(root, 4)


class _Asset:
    """假的 Release 资产，只为把更新提示卡渲染出来。"""
    size = 68 * 1024 * 1024


class _Release:
    tag = "v1.1.0"
    zip_asset = _Asset()
    html_url = "https://github.com/lco117/LCSAY/releases"


def _seed_stats(home) -> None:
    """给统计页灌一份示例数据（只写数字，不含任何文本）。"""
    import sys
    from datetime import date, timedelta

    sys.path.insert(0, str(ROOT / "src"))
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


def _make_settings():
    from lcsay.settings import Settings

    SHOT_HOME.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    settings.theme = "dark"
    settings.check_updates = False        # 不联网检查更新
    settings.auto_load_model = False      # 不加载 850 MB 模型
    settings.overlay_enabled = True
    settings.show_source = True
    settings.separator = "nl"
    settings.asr_backend = "vulkan"
    settings.ui_lang = CURRENT_LANG
    settings.save(SHOT_HOME / "config.json")
    _seed_stats(SHOT_HOME)
    return settings


def overlay_shots(args) -> None:
    """单独起一个 Tk 实例拍悬浮条。

    不能在 App 里拍：App 的 _tick 每 80 ms 跑一次，没在录音就把悬浮条 hide 掉，
    show() 与抓图之间它已经消失了，抓出来是空白。
    """
    import tkinter as tk

    from lcsay.overlay import OverlayBar
    from lcsay.theme import palette_for

    root = tk.Tk()
    root.geometry("200x120+40+40")
    overlay = OverlayBar(root, palette_for("dark"), "medium", 0.92, 64)
    pump(root, 10)
    for size, palette_name, name in (
        ("medium", "dark", "overlay-dark.png"),
        ("small", "light", "overlay-light.png"),
        ("large", "dark", "overlay-large.png"),
    ):
        if args.keep and named(name).exists():
            print(f"skip  {name}")
            continue
        overlay.configure_style(palette_for(palette_name), size=size)
        overlay.show(OVERLAY_TEXT)
        overlay.set_transparent(False, backdrop="#2b3138")
        overlay.set_level(0.42)
        pump(root, 18)
        hwnd = overlay._toplevel_hwnd()
        x, y, width, height = _window_rect(hwnd)
        path = Path(capture_window.capture_screen_rounded(
            (x, y, (width, height)), str(named(name)), radius=max(2, height // 2)))
        print(f"write {name}  {path.stat().st_size / 1024:.1f} KB")
        overlay.set_transparent(True)
        overlay.hide()
        pump(root, 4)
    root.destroy()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--lang", default="zh",
                        choices=["zh", "en", "ja", "de", "ko", "es", "ru"],
                        help="界面语言；zh 用原文件名，其它语言加 -<lang> 后缀")
    parser.add_argument("--only-overlay", action="store_true",
                        help="只拍悬浮条（父进程用子进程方式调用，避免多 Tk 实例冲突）")
    args = parser.parse_args()
    global CURRENT_LANG, SUFFIX
    CURRENT_LANG = args.lang
    SUFFIX = "" if args.lang == "zh" else f"-{args.lang}"
    if args.only_overlay:
        overlay_shots(args)
        return 0
    if args.keep:
        print("--keep：已有文件不覆盖")
    OUT.mkdir(parents=True, exist_ok=True)

    import tkinter as tk

    from lcsay.app import LCSAYApp
    from lcsay.theme import palette_for

    settings = _make_settings()
    root = tk.Tk()
    app = LCSAYApp(root, settings)
    pump(root, 25)

    for row in ROWS:
        app._append_row({"src": row[0], "dst": row[1],
                         "stt_ms": row[2], "translate_ms": row[3]})
    app.caption_label.configure(text=CAPTION)
    # 截图里不要出现本机环境的提示（例如热键被别的程序占用）
    try:
        app.status_label.configure(text="")
    except Exception:
        pass
    pump(root)

    def shot(name: str) -> None:
        path = named(name)
        if args.keep and path.exists():
            print(f"skip  {name}")
            return
        snap_window(root, app, path)
        print(f"write {name}  {path.stat().st_size / 1024:.1f} KB")

    # ---- 深色：五个页签 ----
    app._apply_theme("dark")
    app._switch_tab(0)
    shot("ui-dark.png")
    shot("ui-dark-table.png")
    app._switch_tab(1)
    shot("ui-dark-stats.png")
    app._switch_tab(2)
    shot("ui-dark-asr.png")
    app._switch_tab(3)
    shot("ui-dark-translate.png")
    app._switch_tab(4)
    shot("ui-dark-output.png")
    app._switch_tab(5)
    shot("ui-dark-log.png")
    app._switch_tab(6)
    shot("ui-dark-model.png")

    # ---- 深色：连续监听 + 实时字幕 ----
    app._switch_tab(0)
    app.caption_label.configure(text=CAPTION)
    app.toggle_btn.configure_text("停止监听")
    pump(root)
    shot("ui-dark-vad-caption.png")

    # ---- 更新提示卡（真实控件，假数据） ----
    app._show_update_toast(_Release())
    pump(root, 20)
    if not (args.keep and named("update-toast.png").exists()):
        path = snap_widget(root, app.toast, named("update-toast.png"))
        print(f"write update-toast.png  {path.stat().st_size / 1024:.1f} KB")
    app._hide_update_toast()
    pump(root, 4)

    # ---- 浅色：控制 / 识别 / 输出 / 模型 ----
    app._apply_theme("light")
    app._switch_tab(0)
    app.caption_label.configure(text=CAPTION)
    pump(root, 20)
    shot("ui-light.png")
    shot("ui-light-table.png")
    app._switch_tab(1)
    shot("ui-light-stats.png")
    app._switch_tab(2)
    shot("ui-light-asr.png")
    app._switch_tab(4)
    shot("ui-light-output.png")
    app._switch_tab(5)
    shot("ui-light-model.png")

    pump(root, 6)
    try:
        app.quit()
    except Exception:
        root.destroy()

    # ---- 悬浮条：单开一个进程拍（同一进程里再建一个 Tk 会和已销毁的抢默认根） ----
    import subprocess

    subprocess.run([sys.executable, str(Path(__file__).resolve()), "--only-overlay",
                    "--lang", args.lang] + (["--keep"] if args.keep else []), check=False)
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
