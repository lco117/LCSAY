"""诊断包：把「排查问题需要的信息」打成一个 zip，用户检查后自己发给开发者。

只在用户点「导出诊断包」时才生成，写在本地，不会自动上传。里面有：

  report.txt   版本、系统、显卡加速库、模型、输入设备、数据目录
  config.json  当前设置，**已脱敏**（见 :func:`redact_settings`）
  logs/*.log   滚动日志，**已脱敏**（见 :func:`scrub_text`）

不放：录音、会话历史、模型文件、热词与自定义风格的内容（只记条数）。
脱敏是尽力而为：日志里的路径、密钥、Bearer 令牌会被换掉，但我们没法保证
日志里一个词都不会漏，所以界面上会提醒「发出去之前可以自己解压看一眼」。
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from . import __version__
from .paths import data_dir, logs_dir

log = logging.getLogger(__name__)

#: 内容属于用户隐私（词表、自定义文案），只留条数
_COUNT_ONLY = ("hotwords", "custom_styles", "custom_style_tones", "custom_langs",
               "pinyin_overrides", "ja_overrides", "rules", "scenes", "mention_words")
#: 带地址的字段：去掉用户名密码和查询串
_URL_FIELDS = ("base_url", "asr_api_url", "remote_base_url", "update_mirror", "update_home")
#: 字段名里带这些词的，一律当密钥
_SECRET_NAME = re.compile(r"(^|_)(api_?)?key$|token|secret|password|_profiles$", re.IGNORECASE)

# 日志里可能出现的密钥形状
_SCRUBBERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}"), "Bearer ***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "gh*_***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_***"),
    (re.compile(r"(?i)\b(api[_-]?key|token|secret|password|authorization)(\"?\s*[:=]\s*\"?)"
                r"[^\s\"',;&]+"), r"\1\2***"),
    # URL 里的 user:pass@ 与查询串
    (re.compile(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1***:***@"),
)


# ---------- 脱敏 ----------

def _home_variants() -> list[str]:
    """用户主目录的几种写法（正斜杠 / 反斜杠 / 双反斜杠），长的在前。"""
    home = str(Path.home())
    names = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
    return sorted((n for n in names if len(n) > 3), key=len, reverse=True)


def scrub_text(text: str) -> str:
    """去掉文本里的密钥形状、用户主目录与 Windows 用户名。"""
    for pattern, repl in _SCRUBBERS:
        text = pattern.sub(repl, text)
    for home in _home_variants():
        text = text.replace(home, "~")
    # 别的盘上的 C:\Users\<name>\ 也换掉（路径来自别人的日志片段时）
    return re.sub(r"(?i)([A-Z]:[\\/]+Users[\\/]+)[^\\/\s\"']+", r"\1<user>", text)


def _strip_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return "<无法解析>"
    if not parts.scheme or not parts.netloc:
        return value
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def redact_settings(data: dict[str, Any]) -> dict[str, Any]:
    """设置的脱敏视图：密钥 → 是否已填；词表 → 条数；地址 → 去掉账号与查询串。"""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if _SECRET_NAME.search(key):
            out[key] = "<已填>" if value else "<空>"
        elif key in _COUNT_ONLY and isinstance(value, str):
            lines = [x for x in re.split(r"[\r\n,，、;；]+", value) if x.strip()]
            out[key] = f"<{len(lines)} 条>"
        elif key in _COUNT_ONLY and isinstance(value, list):     # 规则和场景里有用户写的文字
            out[key] = f"<{len(value)} 条>"
        elif key in _URL_FIELDS and isinstance(value, str):
            out[key] = _strip_url(value)
        elif isinstance(value, str):
            out[key] = scrub_text(value)
        else:
            out[key] = value
    return out


# ---------- 各段信息 ----------

def _section(title: str, fn: Callable[[], list[str]]) -> list[str]:
    """一段信息出错只记一行，不拖垮整个诊断包。"""
    try:
        lines = fn()
    except Exception as exc:  # noqa: BLE001
        lines = [f"（读取失败：{type(exc).__name__}: {scrub_text(str(exc))}）"]
    return [f"## {title}", *lines, ""]


def _system_lines() -> list[str]:
    import ssl

    return [
        f"LCSAY: {__version__}",
        f"系统: {platform.platform()}",
        f"Python: {sys.version.split()[0]} ({platform.machine()})"
        f"{'，打包版' if getattr(sys, 'frozen', False) else '，源码运行'}",
        f"OpenSSL: {ssl.OPENSSL_VERSION}",
        f"数据目录: {scrub_text(str(data_dir()))}",
    ]


def _packages_lines() -> list[str]:
    from importlib import metadata

    names = ("numpy", "onnxruntime", "sounddevice", "PyAudioWPatch", "httpx", "python-osc",
             "transcribe-cpp", "PySide6-Essentials", "openvr", "OpenCC", "pypinyin")
    lines = []
    for name in names:
        try:
            lines.append(f"{name}: {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            lines.append(f"{name}: （未安装）")
    return lines


def _asr_lines(settings: Any) -> list[str]:
    from . import gpulib
    from .models import model_status

    requested = str(getattr(settings, "asr_backend", "") or "vulkan")
    status = model_status(requested, str(getattr(settings, "asr_model", "") or "0.6b"))
    effective, why = gpulib.effective_backend(requested)
    return [
        f"识别模型: {'已就绪' if status['present'] else '缺失'} · {status['size_label']}"
        f"（{status['filename']}）",
        f"识别后端: 设置={requested}，实际={effective}"
        f"{'，原因=' + why if why else ''}",
        f"显卡加速库: {'已安装' if gpulib.installed() else '未安装'}",
    ]


def _device_lines() -> list[str]:
    from .audio import list_devices

    devices = list_devices()
    if not devices:
        return ["（没有找到输入设备）"]
    return [
        f"{'*' if d['default'] else ' '} [{d['index']:>2}] {d['name']}  "
        f"({d['hostapi']}, {d['channels']}ch, {d['samplerate']:.0f} Hz)"
        for d in devices
    ]


def _translate_lines(settings: Any) -> list[str]:
    return [
        f"引擎: {getattr(settings, 'engine', '')}",
        f"端点: {_strip_url(str(getattr(settings, 'base_url', '')))}",
        f"模型: {getattr(settings, 'model', '')}",
        f"语言: {getattr(settings, 'source_lang', '')} → {getattr(settings, 'target_lang', '')}",
        f"OSC: {getattr(settings, 'osc_host', '')}:{getattr(settings, 'osc_port', '')}",
    ]


def build_report(settings: Any) -> str:
    """report.txt 的内容。"""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    lines = [f"LCSAY 诊断报告 · {stamp}", ""]
    lines += _section("系统", _system_lines)
    lines += _section("依赖版本", _packages_lines)
    lines += _section("语音识别", lambda: _asr_lines(settings))
    lines += _section("翻译", lambda: _translate_lines(settings))
    lines += _section("输入设备（* = 系统默认）", _device_lines)
    return "\n".join(lines)


# ---------- 打包 ----------

def default_filename(now: datetime | None = None) -> str:
    return f"lcsay-diagnostics-{(now or datetime.now()):%Y%m%d-%H%M%S}.zip"


def _log_files() -> list[Path]:
    base = logs_dir()
    files = [base / "lcsay.log", *(base / f"lcsay.log.{i}" for i in range(1, 6))]
    return [p for p in files if p.is_file()]


def build_bundle(dest: str | os.PathLike[str], settings: Any) -> Path:
    """生成诊断包，返回写出的路径。写到临时名再改名，中途失败不留半个 zip。"""
    target = Path(dest)
    tmp = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("report.txt", build_report(settings))
            try:
                payload = redact_settings(settings.to_dict())
            except Exception as exc:  # noqa: BLE001
                payload = {"error": f"{type(exc).__name__}: {scrub_text(str(exc))}"}
            zf.writestr("config.json", json.dumps(payload, ensure_ascii=False, indent=2))
            for path in _log_files():
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    text = f"（读取失败：{exc}）"
                zf.writestr(f"logs/{path.name}", scrub_text(text))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    log.info("已导出诊断包：%s", target.name)
    return target
