"""匿名使用统计。发送的全部字段见 docs/TELEMETRY.md —— 改这里必须同步改那份文档。

边界：

- 只发数字、开关、内置选项的代号和硬件概况。音频、原文、译文、热词、密钥、自定义端点
  地址和模型名、文件路径、错误消息一概不进上报内容。
- 默认开启，「通用与关于」页可以关。
- 只有打包版会发到线上；源码运行要显式设 `LCSAY_TELEMETRY_URL`。`update_home = "none"`
  的用户视为不愿联系本站，同样不发。
- 任何失败都不能影响主功能。
"""

from __future__ import annotations

import json
import locale
import logging
import os
import platform
import sys
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path

from . import __version__, request_stats
from .paths import data_dir, is_frozen
from .vr import shortcuts as vr_shortcut_table

log = logging.getLogger("telemetry")

URL_ENV = "LCSAY_TELEMETRY_URL"          # 开发时指向本地 Worker
DETAILS_URL = "https://lcsay.lamacoco.live/privacy"
STATE_FILE = "telemetry.json"
ID_FILE = "telemetry-id"                 # 只有安装编号，卸载程序读它
TICK_S = 60.0
SEND_S = 30 * 60.0
FIRST_SEND_S = 15.0
SEND_TIMEOUT_S = 10.0
QUIT_WAIT_S = 1.5
MAX_QUEUE = 200
MAX_DAYS = 30

#: 每日记录里的累计项 → `Stats` 上的属性名。取两次读数之差。
COUNTERS = {
    "sessions": "sessions", "recordingSeconds": "recording_seconds",
    "sentences": "sentences", "charsSource": "chars_source", "charsTarget": "chars_target",
    "oscSent": "osc_sent", "clipboardWrites": "clipboard_writes",
    "sttCount": "stt_count", "sttSeconds": "stt_seconds",
    "modelLoads": "model_loads", "modelLoadSeconds": "model_load_seconds",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gpu_name() -> str:
    """主显示适配器的型号；读不到返回空串。"""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class DisplayDevice(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                        ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                        ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]

        first, index = "", 0
        while index < 32:
            device = DisplayDevice()
            device.cb = ctypes.sizeof(device)
            if not ctypes.windll.user32.EnumDisplayDevicesW(None, index, ctypes.byref(device), 0):
                break
            if device.StateFlags & 0x4:              # 主显示器所在的那块
                return device.DeviceString
            first = first or device.DeviceString
            index += 1
        return first
    except Exception:                                # noqa: BLE001
        return ""


def ram_gb() -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes

        kib = ctypes.c_ulonglong(0)
        if not ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
            return 0
        return round(kib.value / 1024 / 1024)
    except Exception:                                # noqa: BLE001
        return 0


def time_zone() -> str:
    """时区名（如 `Asia/Shanghai`）。取自系统自带的 ICU；拿不到就报 UTC 偏移。"""
    if os.name == "nt":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(128)
            error = ctypes.c_int(0)
            length = ctypes.cdll.icu.ucal_getDefaultTimeZone(buffer, 128, ctypes.byref(error))
            if error.value <= 0 and length > 0 and buffer.value != "Etc/Unknown":
                return buffer.value
        except Exception:                            # noqa: BLE001 - 老系统没有 icu.dll
            pass
    offset = datetime.now().astimezone().utcoffset()
    if offset is None:
        return ""
    minutes = int(offset.total_seconds() // 60)
    return f"UTC{'+' if minutes >= 0 else '-'}{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"


def system_info() -> dict:
    info = {
        "os": platform.system(), "osRelease": platform.version(), "arch": platform.machine(),
        "locale": (locale.getlocale()[0] or "").replace(" ", "_").replace("(", "").replace(")", ""),
        "timeZone": time_zone(),
        "gpu": gpu_name(), "ramGB": ram_gb(), "cpuCores": os.cpu_count() or 0,
    }
    return {key: value for key, value in info.items() if value}


def describe_settings(settings) -> dict:
    tts = settings.tts_enabled
    annotated = (settings.pinyin_enabled or settings.speaker_pinyin_enabled,
                 settings.ja_bubble_enabled or settings.ja_speaker_enabled
                 or settings.ja_source_enabled or settings.ja_bubble_source_enabled)
    # 服务器最多收 20 个，加新项前先数
    flags = {
        "mt_local": settings.mt_local_enabled, "ocr": settings.ocr_enabled,
        "speaker": settings.speaker_enabled, "mute_sync": settings.mode == "mute",
        "hotwords": settings.hotword_enabled, "pinyin": annotated[0],
        "translate_proxy": settings.translate_proxy_enabled,
        "speaker_id": settings.speaker_id_enabled, "vr": settings.vr_enabled,
        "vr_ocr": settings.vr_enabled and any(
            s.enabled and s.action == "ocr" for s in vr_shortcut_table.resolve(settings)),
        "tts": tts, "tts_private": tts and not settings.tts_to_others,
        "tts_echo": tts and settings.tts_echo_suppress,
        "ja_reading": annotated[1], "annotate_inline": any(annotated) and settings.annotate_inline,
        "live_asr": settings.partial_translate, "bilingual": settings.second_lang_enabled,
        "vrc_room": settings.vrchat_roster_enabled,
        "vrc_events": settings.vrchat_roster_enabled and settings.vrchat_events_enabled,
        "board": settings.board_enabled,
    }
    return {
        "asrBackend": settings.asr_backend, "uiLang": settings.ui_lang,
        "sourceLang": settings.source_lang, "targetLang": settings.target_lang,
        "mode": settings.mode, "theme": settings.theme,
        "components": [name for name, on in flags.items() if on],
        "oscEnabled": bool(settings.osc_enabled), "overlayEnabled": bool(settings.overlay_enabled),
        "clipboardEnabled": bool(settings.clipboard_enabled),
        "historyEnabled": bool(getattr(settings, "history_enabled", True)),
        "checkUpdates": bool(settings.check_updates),
    }


def crash_fields(exc: BaseException) -> dict:
    """异常类名、错误码和本程序内最里面的 3 个位置。

    位置由模块名拼出来，不读文件路径：用户名和安装目录进不来。错误消息整个不要。
    """
    frames: list[str] = []
    tb = exc.__traceback__
    while tb is not None:
        module = str(tb.tb_frame.f_globals.get("__name__", ""))
        if module == "lcsay" or module.startswith("lcsay."):
            frames.append(f"{module.replace('.', '/')}.py:{tb.tb_lineno}")
        tb = tb.tb_next
    out: dict = {"error": type(exc).__name__, "frames": frames[::-1][:3]}
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    if isinstance(code, int):
        out["code"] = str(code)
    return out


def _merge_requests(rows: list[dict], added: list[dict]) -> None:
    keys = ("engine", "model", "endpointKind")
    for item in added:
        row = next((r for r in rows if all(r[k] == item[k] for k in keys)), None)
        if row is None:
            rows.append(item)
            continue
        for name in ("calls", "failed"):
            row[name] += item[name]
        for name in ("failedStatus", "durations"):
            for key, value in item[name].items():
                row[name][key] = row[name].get(key, 0) + value


class Telemetry:
    def __init__(self, settings: Callable[[], object], stats: Callable[[], object],
                 directory: Path | None = None,
                 post: Callable[[str, bytes, float], int] | None = None) -> None:
        self._settings = settings
        self._stats = stats
        self._dir = directory
        self._post = post or self._http_post
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._info: dict | None = None
        self._last: dict = {}
        self._state: dict | None = None
        self._unreadable = False         # 状态文件在但读不出来：本次运行不写不发

    # ---------- 开关与地址 ----------
    def url(self) -> str:
        override = (os.environ.get(URL_ENV) or "").strip()
        if override:
            return override.rstrip("/")
        if not is_frozen():
            return ""
        from .update import Updater

        return Updater(self._settings).home

    @property
    def active(self) -> bool:
        """这个构建、这份配置会不会参与统计（不看用户开关）。"""
        return bool(self.url())

    @property
    def enabled(self) -> bool:
        return self.active and bool(self._settings().usage_stats)

    # ---------- 状态文件 ----------
    def _path(self, name: str) -> Path:
        return (self._dir or data_dir()) / name

    def _load(self) -> dict:
        with self._lock:
            if self._state is not None:
                return self._state
            try:
                data = json.loads(self._path(STATE_FILE).read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                data = None
            except OSError as exc:       # 被占用之类：当成「没有」会换编号，多算一个人
                log.info("读统计状态失败：%s", exc)
                self._unreadable = True
                data = {}
            fresh = {"installId": str(uuid.uuid4()), "firstDate": date.today().isoformat(),
                     "sent": False, "enabled": True,
                     "queue": [], "days": {}}
            first = not isinstance(data, dict)
            self._state = fresh if first else {**fresh, **data}
            if first:
                self._event("first_launch")
                self._save()
            return self._state

    def _save(self) -> None:
        if self._state is None or self._unreadable:
            return
        try:
            path = self._path(STATE_FILE)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            if self._state["enabled"] and self._state["sent"]:
                self._path(ID_FILE).write_text(self._state["installId"], encoding="ascii")
            else:
                self._path(ID_FILE).unlink(missing_ok=True)
        except OSError as exc:
            log.info("写统计状态失败：%s", exc)

    # ---------- 记录 ----------
    def _event(self, kind: str, **fields: object) -> None:
        assert self._state is not None
        queue = self._state["queue"]
        queue.append({"type": kind, "ts": _now_iso(), **fields})
        del queue[:-MAX_QUEUE]

    def event(self, kind: str, **fields: object) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._load()
            self._sync()
            self._event(kind, **fields)
            self._save()

    def push(self, kind: str, **fields: object) -> None:
        """记一条事件并马上发，不等定时：启动失败、更新这类事等到半小时后再报就太晚了。

        发送放在后台线程里，失败不丢——事件已经在队列里，下次定时发送会带上。
        """
        self.event(kind, **fields)
        if self.active and self.enabled:
            threading.Thread(target=self._push_send, name="telemetry-push", daemon=True).start()

    def _push_send(self) -> None:
        try:
            self.send()
        except Exception as exc:                       # noqa: BLE001
            log.debug("即时上报失败：%s", exc)

    def set_source(self, answer: str) -> None:
        """「从哪里认识的」：改主意就换掉上一条；空串是不回答。"""
        if not self.enabled:
            return
        with self._lock:
            state = self._load()
            state["queue"] = [e for e in state["queue"] if e["type"] != "source"]
            if answer:
                self._event("source", answer=answer)
            self._save()

    def crash(self, where: str, exc: BaseException) -> None:
        try:
            self.event("crash", where=where, **crash_fields(exc))
        except Exception:                            # noqa: BLE001
            pass

    def _sync(self) -> None:
        """跟上用户开关：关掉时只留一条 `telemetry_disabled`（发过东西才需要告诉服务器）。"""
        state = self._load()
        on = bool(self._settings().usage_stats)
        if on == state["enabled"]:
            return
        state["enabled"] = on
        state["days"] = {}
        state["queue"] = []
        self._last = self._read_counters()
        request_stats.drain()
        if on:
            self._event("telemetry_enabled")
        elif state["sent"]:
            self._event("telemetry_disabled")
        self._save()

    def _read_counters(self) -> dict:
        stats = self._stats()
        out = {key: getattr(stats, attr, 0) for key, attr in COUNTERS.items()}
        out["byChannel"] = dict(getattr(stats, "by_channel", {}) or {})
        return out

    def sample(self, minutes: int = 0) -> None:
        """把上次读数到现在的增量记到今天。"""
        if not self.active:
            return
        with self._lock:
            state = self._load()
            self._sync()
            now, before = self._read_counters(), self._last
            self._last = now
            requests = request_stats.drain()
            if not state["enabled"]:
                return
            today = date.today().isoformat()
            day = state["days"].setdefault(today, {"date": today, "runningMinutes": 0})
            day["runningMinutes"] += minutes

            def delta(new, old) -> float:
                return round(max(0, new - old), 1)

            if before:
                for key in COUNTERS:
                    day[key] = round(day.get(key, 0) + delta(now[key], before[key]), 1)
                channels = day.setdefault("byChannel", {})
                for name, value in now["byChannel"].items():
                    added = delta(value, before["byChannel"].get(name, 0))
                    channels[name] = channels.get(name, 0) + added
            settings = self._settings()
            day.update(describe_settings(settings))
            if requests:
                _merge_requests(day.setdefault("engines", []), requests)
            for old in sorted(state["days"])[:-MAX_DAYS]:
                state["days"].pop(old)
            self._save()

    # ---------- 发送 ----------
    def _http_post(self, url: str, body: bytes, timeout: float) -> int:
        from .update import USER_AGENT

        request = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status

    def send(self, timeout: float = SEND_TIMEOUT_S) -> bool:
        base = self.url()
        if not base:
            return False
        with self._lock:
            state = self._load()
            self._sync()
            if self._unreadable or (not state["enabled"] and not state["queue"]):
                return False
            if self._info is None:
                self._info = system_info() if state["enabled"] else {}
            queue = list(state["queue"])
            days = [dict(d) for d in state["days"].values()]
            payload = {"installId": state["installId"], "version": __version__,
                       "firstDate": state["firstDate"], "sentAt": _now_iso(),
                       **(self._info if state["enabled"] else {}),
                       "events": queue, "days": days}
            body = json.dumps(payload).encode("utf-8")
        try:
            status = self._post(f"{base}/v1/report", body, timeout)
        except Exception as exc:                     # noqa: BLE001 - 下次再发
            log.debug("统计发送失败：%s", exc)
            return False
        if not 200 <= status < 300:
            return False
        with self._lock:
            state["sent"] = True
            state["queue"] = [e for e in state["queue"] if e not in queue]
            today = date.today().isoformat()
            state["days"] = {k: v for k, v in state["days"].items() if k == today}
            self._save()
        return True

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if not self.active or self._thread is not None:
            return
        with self._lock:
            self._load()
            self._last = self._read_counters()
        self.sample()
        self._thread = threading.Thread(target=self._run, name="telemetry", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        last_tick = time.monotonic()
        due = last_tick + FIRST_SEND_S
        while not self._stop.wait(5.0):
            try:
                now = time.monotonic()
                if now - last_tick >= TICK_S:
                    # 休眠醒来只记一分钟，不把睡着的时间算成在用
                    self.sample(minutes=1)
                    last_tick = now
                if now >= due:
                    self.sample()
                    sent = self.send()
                    due = now + (SEND_S if sent else TICK_S)
            except Exception:
                log.debug("统计线程出错", exc_info=True)

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop.set()
        self._thread = None

        def last() -> None:
            self.sample()
            self.send(timeout=QUIT_WAIT_S)

        worker = threading.Thread(target=last, name="telemetry-quit", daemon=True)
        worker.start()
        worker.join(QUIT_WAIT_S)

    def install_hooks(self) -> None:
        """记下未捕获的异常，再交给原来的钩子处理。"""
        previous, previous_thread = sys.excepthook, threading.excepthook

        def main_hook(kind, exc, tb) -> None:
            self.crash("main", exc.with_traceback(tb))
            previous(kind, exc, tb)

        def thread_hook(args) -> None:
            if args.exc_value is not None:
                self.crash("thread", args.exc_value.with_traceback(args.exc_traceback))
            previous_thread(args)

        sys.excepthook, threading.excepthook = main_hook, thread_hook
