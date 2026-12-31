"""设置的导出和导入：换电脑、重装时把习惯搬过去。

不带走的有两类（`STAY`）：只对这台电脑有意义的（设备、路径、窗口位置、代理、显卡相关），
和不该由一份文件替用户决定的（录音与声纹的同意、本机接口、启用哪些插件、更新渠道、OSC 发到哪）。
密钥一律不写进文件。文件可能是别人发来的，所以服务地址换了就把这台电脑上对应的密钥清掉，
免得把密钥发给陌生地址。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .i18n import tr
from .settings import ENGINE_INDEX, ENGINE_LOCAL, ENGINE_PRESETS, SECRET_FIELDS, Settings

FORMAT = "lcsay-settings"
SUFFIX = ".lcsay.json"
#: 比这还大的肯定不是设置文件
MAX_BYTES = 8 * 1024 * 1024
#: 导入前的设置存一份在数据目录里，想反悔就把它再导入一次
UNDO_NAME = "config-before-import.json"

#: 留在这台电脑上的
STAY = frozenset({
    # 设备、别的程序
    "mic_device", "mic_device_name", "mic_hostapi", "tts_output", "tts_voice", "playback_device",
    "speaker_device_name", "speaker_device_index", "speaker_process", "relay_apps", "relay_output",
    "soundpad_items", "soundpad_output",
    # 路径
    "send_sound_file", "subtitle_image", "bg_image",
    # 位置、大小
    "speaker_pin_x", "speaker_pin_y", "speaker_pin_width", "speaker_pin_height",
    "subtitle_placed", "subtitle_x", "subtitle_y", "ocr_region", "ocr_pin_x", "ocr_pin_y",
    "pet_x", "pet_y", "dictation_x", "dictation_y", "history_col_widths", "ui_scale",
    # 和这台电脑的性能、已经下好的模型有关
    "asr_backend", "asr_backend_picked", "asr_recommended", "asr_model", "sensevoice_threads",
    "speaker_embed", "speaker_embed_prompt", "mt_local_enabled", "mt_local_quant", "mt_local_port",
    "mt_local_ctx", "mt_local_ngl", "mt_local_runtime",
    # 网络
    "translate_proxy_enabled", "translate_proxy_port", "tts_proxy_enabled", "asr_proxy_enabled",
    "osc_host", "osc_port", "osc_listen_port",
    # 隐私、授权
    "history_enabled", "history_audio", "history_audio_self", "record_consent",
    "voiceprint_consent", "speaker_id_enabled", "speaker_id_all", "history_keep_days",
    "history_max_gb", "history_audio_format", "unnamed_voices_keep_days", "usage_stats",
    "api_enabled", "api_port", "api_history", "api_control", "plugins_enabled",
    # 软件自己的状态、更新渠道
    "remote_engine", "remote_base_url", "remote_model", "speaker_enabled",
    "check_updates", "auto_update", "update_repo", "dev_unlocked", "update_drafts",
    "update_mirror", "update_home", "update_trust_proxy", "update_allow_unsigned",
    "skipped_version", "log_level", "wizard_done", "langs_init", "highlights_seen",
    "config_version",
})

#: 地址字段 → 跟着它的密钥字段、界面上怎么叫
ENDPOINTS: dict[str, tuple[str, str]] = {
    "base_url": ("api_key", "翻译"),
    "asr_api_url": ("asr_api_key", "云端识别"),
}


class SettingsFileError(ValueError):
    """不是设置文件，或者读不了。文案可以直接给用户看。"""


def portable_keys() -> list[str]:
    return [f.name for f in fields(Settings)
            if f.name not in STAY and f.name not in SECRET_FIELDS]


def dump(settings: Settings, now: float | None = None) -> str:
    plain = settings.to_dict()
    return json.dumps({
        "format": FORMAT,
        "app": __version__,
        "exported_at": int(time.time() if now is None else now),
        "config_version": settings.config_version,
        "settings": {key: plain[key] for key in portable_keys()},
    }, ensure_ascii=False, indent=2)


def default_name(now: float | None = None) -> str:
    stamp = time.strftime("%Y%m%d", time.localtime(now))
    return f"LCSAY-settings-{stamp}{SUFFIX}"


def write(path: Path, settings: Settings) -> Path:
    path.write_text(dump(settings), encoding="utf-8")
    return path


@dataclass
class Incoming:
    """读进来、还没生效的一份设置。"""

    values: dict[str, Any]
    app: str = ""
    exported_at: float = 0.0
    #: 和现在不一样的字段
    changed: list[str] = field(default_factory=list)
    #: 要换的服务地址：(界面上怎么叫, 新主机名)；这台电脑上对应的密钥会清掉
    moved: list[tuple[str, str]] = field(default_factory=list)


def _origin(url: object) -> tuple[str, str]:
    try:
        parts = urlsplit(str(url or "").strip())
        return parts.scheme.lower(), parts.netloc.lower()
    except ValueError:
        return "", str(url)


def read(path: Path, current: Settings) -> Incoming:
    """读一份导出的设置。直接选 config.json 也认（比如从旧电脑拷来的）。"""
    try:
        if path.stat().st_size > MAX_BYTES:
            raise SettingsFileError(tr("这不是 LCSAY 的设置文件"))
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise SettingsFileError(tr("读不了这个文件：{err}", err=exc)) from exc
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, SettingsFileError):
            raise
        raise SettingsFileError(tr("这不是 LCSAY 的设置文件")) from exc
    if not isinstance(data, dict):
        raise SettingsFileError(tr("这不是 LCSAY 的设置文件"))
    if data.get("format") == FORMAT and isinstance(data.get("settings"), dict):
        raw = dict(data["settings"], config_version=data.get("config_version"))
    elif "config_version" in data and "target_lang" in data:
        raw = dict(data)
        data = {}
    else:
        raise SettingsFileError(tr("这不是 LCSAY 的设置文件"))
    wanted = [key for key in portable_keys() if key in raw]
    # 走一遍正常的读配置：旧版本的写法会升级，越界的值会拉回来；密钥先拿掉，别去解别人的密文
    parsed = Settings.from_dict({key: value for key, value in raw.items()
                                 if key not in SECRET_FIELDS})
    values = {key: getattr(parsed, key) for key in wanted if _same_shape(key, raw[key])}
    if values.get("engine") == ENGINE_LOCAL != current.engine:
        # 那台电脑用的是本机翻译模型，这台不一定下过：翻译服务保持现在的
        for key in ("engine", "base_url", "model", "user_agent"):
            values.pop(key, None)
    found = Incoming(values, str(data.get("app") or "")[:20])
    stamp = data.get("exported_at")
    if isinstance(stamp, (int, float)) and 0 < stamp < 4e9:
        found.exported_at = float(stamp)
    found.changed = [key for key in values if getattr(current, key) != values[key]]
    for url, (_key, label) in ENDPOINTS.items():
        if (url in values and _origin(values[url]) != _origin(getattr(current, url))
                and values[url] != ENGINE_PRESETS[ENGINE_INDEX]["base_url"]):
            found.moved.append((label, _origin(values[url])[1] or "—"))
    return found


def _same_shape(key: str, value: object) -> bool:
    """列表、字典类的设置，类型不对就不要：读配置时不转换它们。"""
    now = getattr(Settings(), key)
    return not isinstance(now, (list, dict)) or isinstance(value, type(now))


def apply(settings: Settings, incoming: Incoming) -> None:
    """换上去。存盘、重启由调用方做。"""
    for url, (key, _label) in ENDPOINTS.items():
        if url in incoming.values and _origin(incoming.values[url]) != _origin(
                getattr(settings, url)):
            default = ENGINE_PRESETS[ENGINE_INDEX]      # 默认翻译服务的密钥是公开的，不用填
            setattr(settings, key, default["api_key"]
                    if incoming.values[url] == default["base_url"] else "")
    settings.assign(incoming.values)
    settings.normalize()
