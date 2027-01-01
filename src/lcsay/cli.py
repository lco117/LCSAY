"""命令行：模型下载、设备列表、WAV/文本翻译、自检。

打包成窗口程序（`console=False`）后 `sys.stdout` 是 None，直接 print 会抛异常；
所以入口先试 `AttachConsole(ATTACH_PARENT_PROCESS)` 抢回父进程的控制台 ——
从 cmd/PowerShell 里跑 `LCSAY.exe --list-devices` 就能正常看到输出。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from . import __version__
from .i18n import set_language, tr
from .logsetup import setup_logging
from .paths import is_appimage, is_onefile
from .settings import LANG_LABELS, Settings
from .translator import cli_backend_names

log = logging.getLogger("cli")


def _ensure_console() -> None:
    """给窗口程序抢回控制台（没有控制台就算了）。"""
    if sys.stdout is not None and sys.stderr is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        return
    try:
        import ctypes

        if ctypes.windll.kernel32.AttachConsole(-1):
            # 这两条是进程级重绑，必须活到进程结束，不能套 with（出 with 就关了）。
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    except Exception:  # noqa: BLE001
        pass


def _p(*args) -> None:
    out = sys.stdout
    if out is None:
        return
    try:
        print(*args)
    except Exception:  # noqa: BLE001
        pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lcsay",
        description=tr("LCSAY —— 实时语音翻译（Qwen3-ASR + Index-Translate）"),
    )
    p.add_argument("--version", action="version", version=f"LCSAY {__version__}")
    p.add_argument("--list-devices", action="store_true", help=tr("列出可用麦克风"))
    p.add_argument("--fetch-model", action="store_true", help=tr("下载 ASR 模型（断点续传）"))
    p.add_argument("--mirror", default=None,
                   help=tr("指定下载源：modelscope | hf-mirror | huggingface"))
    p.add_argument("--wav", metavar="FILE", help=tr("翻译一个 16-bit 单声道 WAV"))
    p.add_argument("--text", metavar="TEXT", help=tr("翻译一段文本（走批量数组路）"))
    p.add_argument("--target", default=None, choices=sorted(LANG_LABELS), help=tr("目标语言"))
    p.add_argument("--source", default=None, choices=sorted(LANG_LABELS), help=tr("源语言"))
    p.add_argument("--engine", default=None, choices=cli_backend_names(),
                   help=tr("翻译引擎：index（默认，免费）或 openai（自定义兼容端点）"))
    p.add_argument("--base-url", default=None, help=tr("覆盖接口地址"))
    p.add_argument("--model", default=None, help=tr("覆盖模型名"))
    p.add_argument("--json", action="store_true", help=tr("以 JSON 输出结果"))
    p.add_argument("--self-test", action="store_true", help=tr("自检：依赖/模型/端点/设备"))
    p.add_argument("--check-update", action="store_true", help=tr("查 GitHub Release 有没有新版本"))
    p.add_argument("--update", action="store_true",
                   help=tr("下载并安装新版本（会替换安装目录并重启）"))
    p.add_argument("--no-restart", action="store_true", help=tr("配合 --update：装完不自动启动"))
    p.add_argument("--force", action="store_true",
                   help=tr("配合 --update：源码运行时也允许覆盖当前目录"))
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--smoke-ui", action="store_true", help=argparse.SUPPRESS)   # 打包冒烟
    return p


def _settings_from_args(args) -> Settings:
    s = Settings.load()
    if args.engine:
        s.apply_engine_preset(args.engine)
    if args.base_url:
        s.base_url = args.base_url
    if args.model:
        s.model = args.model
    if args.target:
        s.target_lang = args.target
    if args.source:
        s.source_lang = args.source
    s.normalize()
    return s


def _cmd_list_devices() -> int:
    from .audio import list_devices

    devices = list_devices()
    if not devices:
        _p("没有找到可用的输入设备")
        return 1
    for d in devices:
        mark = "*" if d["default"] else " "
        _p(f"{mark} [{d['index']:>2}] {d['name']}  ({d['hostapi']}, {d['samplerate']:.0f} Hz)")
    return 0


def _cmd_fetch_model(mirror: str | None) -> int:
    from . import gpulib
    from .models import ModelDownloader, model_status

    settings = Settings.load()
    backend = settings.asr_backend
    status = model_status(backend, settings.asr_model)
    if status["present"] and not gpulib.needed(backend):
        _p(f"模型已就绪：{status['path']}（{status['size_label']}）")
        return 0

    last = {"pct": -1}
    done = False

    def progress(task: dict) -> None:
        nonlocal done
        pct = int(task.get("percent") or 0)
        if task.get("phase") == "downloading" and pct != last["pct"]:
            last["pct"] = pct
            bar = "#" * (pct // 4)
            _p(f"\r[{bar:<25}] {pct:3d}%  {task['done_label']} / {task['total_label']}"
               f"  {task.get('speed_label', '')}")
        if task.get("phase") == "done":
            done = True
        if task.get("phase") in ("error", "canceled"):
            _p("")
            _p(task.get("error") or task.get("message"))

    downloader = ModelDownloader(on_progress=progress)
    downloader.start(mirror, backend=backend, model=settings.asr_model)
    while downloader.running:
        time.sleep(0.3)
    _p("")
    if downloader.task.warning:
        _p(downloader.task.warning)
        return 1
    if done:
        got = (gpulib.runtime_dir() / gpulib.DLL if status["present"]
               else model_status(backend, settings.asr_model)["path"])
        _p(f"下载完成：{got}")
        return 0
    return 1


def _cmd_translate(args) -> int:
    from .engine import Engine

    settings = _settings_from_args(args)
    engine = Engine(lambda: settings)
    try:
        if args.wav:
            result = engine.translate_wav(args.wav, args.target)
            if args.json:
                _p(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _p(f"原文：{result['text']}")
                for pair in result["pairs"]:
                    _p(f"译文：{pair['dst']}    ({pair['src']})")
                _p(f"音频 {result['audio_s']}s / 识别 {result['infer_s']}s / RTF {result['rtf']}")
            return 0
        pairs = engine.translate_text(args.text, args.target)
        if args.json:
            _p(json.dumps(pairs, ensure_ascii=False, indent=2))
        else:
            for pair in pairs:
                _p(f"{pair['dst']}    ({pair['src']})")
        return 0
    finally:
        engine.close()


def _check_chinese_tools() -> bool:
    """拼音与繁体各真转一次：词典文件没打进包时只 import 是查不出来的。"""
    try:
        from .romanize import to_pinyin
        from .zhconv import to_traditional

        _p(f"  [ok] 拼音 / 繁体（{to_pinyin('拼音')} / {to_traditional('软件')}）")
        return True
    except Exception as exc:  # noqa: BLE001
        _p(f"  [!!] 拼音 / 繁体: {exc}")
        return False


def _cmd_self_test(args) -> int:
    ok = True
    _p(f"LCSAY {__version__} 自检")
    import ssl

    _p(f"  [ok] {ssl.OPENSSL_VERSION}" if ssl.OPENSSL_VERSION_INFO >= (3, 5)
       else f"  [--] {ssl.OPENSSL_VERSION}：低于 3.5，TLS 不带后量子密钥交换")

    for module in ("numpy", "onnxruntime", "sounddevice", "httpx", "pythonosc", "opencc",
                   "pypinyin", "soundfile"):
        try:
            __import__(module)
            _p(f"  [ok] 依赖 {module}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            _p(f"  [!!] 依赖 {module}: {exc}")

    from . import gpulib

    try:
        gpulib.prepare()
        import transcribe_cpp

        _p(f"  [ok] transcribe_cpp {getattr(transcribe_cpp, '__version__', '')}")
        _p("  [ok] 显卡加速库已就绪" if gpulib.installed()
           else "  [--] 显卡加速库未下载（vulkan 后端需要，`lcsay --fetch-model`）")
    except Exception as exc:  # noqa: BLE001
        ok = False
        _p(f"  [!!] transcribe_cpp: {exc}")

    from .models import model_status

    settings = Settings.load()
    status = model_status(settings.asr_backend, settings.asr_model)
    if status["present"]:
        _p(f"  [ok] ASR 模型 {status['size_label']} · {status['path']}")
    else:
        ok = False
        _p("  [!!] ASR 模型缺失，运行 `lcsay --fetch-model`")

    from .vad import SileroVadModel, default_model_path

    try:
        vad = SileroVadModel(default_model_path())
        import numpy as np

        _p(f"  [ok] Silero VAD（静音概率 {vad.probability(np.zeros(512, dtype=np.float32)):.3f}）")
    except Exception as exc:  # noqa: BLE001
        ok = False
        _p(f"  [!!] Silero VAD: {exc}")

    ok = _check_chinese_tools() and ok

    settings = _settings_from_args(args)
    from .translator import build_translator

    try:
        translator = build_translator(settings)
        warm = translator.warmup(timeout=8.0)
        if warm >= 0:
            _p(f"  [ok] 翻译端点 {settings.base_url}（握手 {warm * 1000:.0f} ms）")
            pairs = translator.translate_batch(["今天天气不错。"])
            _p(f"  [ok] 试翻：{pairs[0][1] if pairs else '（空）'}")
        else:
            _p(f"  [!!] 翻译端点连不上：{settings.base_url}")
        translator.close()
    except Exception as exc:  # noqa: BLE001
        ok = False
        _p(f"  [!!] 翻译端点: {exc}")

    from .audio import list_devices

    devices = list_devices()
    _p(f"  [ok] 输入设备 {len(devices)} 个")
    _p("自检通过" if ok else "自检发现问题（见上面 [!!]）")
    return 0 if ok else 1


def _updater(settings):
    from .update import Updater

    return Updater(settings)


def _cmd_check_update(args) -> int:
    from .update import UpdateError

    settings = _settings_from_args(args)
    updater = _updater(settings)
    _p(f"当前版本 {updater.current_version} · 仓库 {updater.repo}"
       f"{'（带 token）' if updater.token else '（匿名）'}")
    try:
        info = updater.check(manual=True)
    except UpdateError as exc:
        _p(f"检查失败：{exc}")
        return 1
    if info is None:
        _p("已是最新版本")
        return 0
    _p(f"发现新版本 {info.tag}（{info.published_at[:10]}）")
    if info.zip_asset:
        _p(f"  安装包：{info.zip_asset.name}  "
           f"{info.zip_asset.size / 1024 / 1024:.1f} MB")
    digest = info.zip_asset.sha256 if info.zip_asset else ""
    _p(f"  校验和：{'SHA256SUMS.txt 有' if info.sums_asset else 'SHA256SUMS.txt 无'}"
       f" · asset digest {'有' if digest else '无'} · 线路 {info.route or '未记录'}")
    # 当前版本 → 新版本之间每个版本的说明（本站取不到就退回这一版的 body）
    for note in updater.fetch_changelog(info, limit=5):
        _p(f"  更新说明 {note.tag}{('（' + note.date + '）') if note.date else ''}：")
        for line in [x for x in note.body.strip().splitlines() if x.strip()][:8]:
            _p(f"    {line}")
    _p(f"  页面：{info.html_url}")
    _p("")
    _p("运行 `lcsay --update` 直接下载并安装。")
    return 0


def _cmd_update(args) -> int:
    from .update import DownloadProgress, UpdateError

    settings = _settings_from_args(args)
    updater = _updater(settings)
    try:
        info = updater.check(manual=True)
    except UpdateError as exc:
        _p(f"检查失败：{exc}")
        return 1
    if info is None:
        _p("已是最新版本，无需更新")
        return 0

    if is_onefile():
        _p("单文件版没法原地替换自己，请到下载页下载新的 exe：")
        _p(info.html_url)
        return 1
    if is_appimage():
        _p("Linux 版还不能自动更新，请到下载页看有没有新的 AppImage：")
        _p(info.html_url)
        return 1
    if not updater.can_auto_install(info):
        _p(f"{info.tag} 没有 SHA256SUMS.txt.sig（Release 信息来自 {info.route}），不自动安装。")
        _p(f"手动下载：{info.html_url}")
        _p("这个版本没有签名，验不了来源；确认要装就手动下。")
        _p("（老的无签名发布想自动装：设 LCSAY_UPDATE_ALLOW_UNSIGNED=1，风险自负。）")
        return 1

    _p(f"更新 {updater.current_version} → {info.tag}"
       f"（线路 {info.route or '未记录'} · 锚{'官方' if info.trusted else '代理'}）")
    progress = DownloadProgress()
    last = {"pct": -1}

    def on_progress(_seconds: float) -> None:
        pct = int(progress.percent)
        if progress.phase == "downloading" and pct != last["pct"]:
            last["pct"] = pct
            _p(f"下载中 {pct:3d}%  {progress.done / 1024 / 1024:.1f} / "
               f"{progress.total / 1024 / 1024:.1f} MB")
        elif progress.phase == "verifying":
            _p("")

    original_download = updater.download

    def download_with_progress(rel_info, target_dir=None, progress_obj=None, cancel=None):
        import threading

        stop = threading.Event()

        def ticker() -> None:
            while not stop.wait(0.5):
                on_progress(0.0)

        thread = threading.Thread(target=ticker, daemon=True)
        thread.start()
        try:
            return original_download(rel_info, target_dir=target_dir,
                                     progress=progress_obj or progress, cancel=cancel)
        finally:
            stop.set()

    try:
        zip_path = download_with_progress(info)
        updater.verify_package(info, zip_path)
    except UpdateError as exc:
        _p(f"更新中止：{exc}")
        return 1

    _p("")
    _p(f"安装包已就绪：{zip_path}")
    root = updater.install_root()
    import sys

    if not getattr(sys, "frozen", False) and not args.force:
        _p("当前是源码运行，自动替换会覆盖工作目录，已停止。")
        _p("发布版 exe 里直接 `lcsay --update` 即可；源码更新请 git pull。")
        _p(f"（确实要覆盖 {root} 就加 --force）")
        return 1
    try:
        plan = updater.apply(zip_path, restart=not args.no_restart)
    except UpdateError as exc:
        _p(f"启动更新脚本失败：{exc}")
        return 1
    _p(f"替换命令已发出（脚本不落盘）：工作目录 {plan['work']}")
    _p(f"日志：{plan['log']}")
    _p("本进程退出后脚本会覆盖文件" + ("并启动新版本。" if not args.no_restart else "（不重启）。"))
    return 0


def main(argv: list[str] | None = None) -> int:
    _ensure_console()
    try:                       # 帮助文字按用户在界面里选的语言显示（读不到配置就用默认）
        set_language(Settings.load().ui_lang)
    except Exception:  # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    setup_logging("DEBUG" if args.verbose else "INFO", to_file=not args.self_test)
    from . import gpulib

    gpulib.cleanup_install()

    if args.list_devices:
        return _cmd_list_devices()
    if args.fetch_model:
        return _cmd_fetch_model(args.mirror)
    if args.self_test:
        return _cmd_self_test(args)
    if args.check_update:
        return _cmd_check_update(args)
    if args.update:
        return _cmd_update(args)
    if args.wav or args.text:
        return _cmd_translate(args)

    from .ui.app import main as gui_main

    return gui_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
