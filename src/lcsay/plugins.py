"""插件宿主：发现、校验、加载官方/第三方插件，并把"识别出的文字"分发给它们。

插件是一个目录，里面 `plugin.json` 声明身份和接口版本，
**读 manifest 不执行插件代码**；只有用户在设置里启用了的插件才会被导入。

目录：`<数据目录>/plugins/<id>/`
    plugin.json   {"id","name","version","api":1,"entry":"main.py"}
    main.py       def register(api): ...      （可选 def unregister(): ...）

插件能用的全在 `PluginApi` 里，写法见 `docs/plugins.md`。接口只增不改，`api` 一直是 1；
用到新接口的插件在 plugin.json 里写 `min_app`。较新的接口要在 `permissions` 里声明才能用，
插件页会把声明的列给用户看。插件跑在本进程里，声明只是告知，拦不住存心做坏事的代码，
所以只加载用户明确启用的。每个插件的回调在它自己的线程里跑，慢请求不会卡住识别。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .plugin_runtime import Bucket, Hotkey, OscOut, Timer, Worker, check_address

log = logging.getLogger("plugins")

API_VERSION = 1
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
MUTE_ADDRESS = "/avatar/parameters/MuteSelf"
AVATAR_ADDRESS = "/avatar/change"
#: 气泡排队最多等这么久，过时了就不发了
BUBBLE_WAIT_S = 30.0
BUBBLE_RETRY_S = 0.5
TEXT_MAX = 500
#: 插件自己的数据放在 `<数据目录>/plugin-data/<id>/`
STORE_NAME = "plugin-data"
TRANSLATE_MAX = 5000

#: 权限 id -> 给用户看的说明
PERMISSIONS: dict[str, str] = {
    "text": "听到识别出的每一句话",
    "translations": "读到每一句译文",
    "speakers": "知道每句话是谁说的",
    "status": "知道麦克风、扬声器、静音和当前场景的状态",
    "room": "知道你在哪个世界、房间里有谁",
    "osc_receive": "接收 VRChat 发来的模型参数",
    "osc_send": "给 VRChat 发 OSC：改模型参数、模拟按键和移动",
    "say": "替你发话：翻译后发到气泡",
    "bubble": "往你的气泡里写字",
    "subtitle": "在你的字幕里显示一行字（只有你看得见）",
    "speak": "用你设置的声音朗读",
    "translate": "用你的翻译服务翻译文字（可能产生费用）",
    "control": "开关麦克风、扬声器通道和同声传译，切换场景",
    "hotkey": "注册全局快捷键",
    "media": "读取正在放的歌、控制播放",
    "network": "联网",
}

#: `api.on()` 能订阅的事件 -> 要声明的权限（空 = 不用声明）
EVENTS: dict[str, str] = {
    "translated": "translations",
    "speaker": "speakers",
    "mic": "status",
    "speaker_channel": "status",
    "mute": "status",
    "room": "room",
    "player_join": "room",
    "player_leave": "room",
    "avatar": "osc_receive",
    "config": "",
}
#: 要开着 OSC 接收才会有的事件
OSC_EVENTS = ("mute", "avatar")


class PluginPermissionError(RuntimeError):
    """用了没在 plugin.json 的 permissions 里声明的接口。"""


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    entry: str
    directory: Path
    description: str = ""
    settings: list = field(default_factory=list)   # 界面表单：[{key,label,type,choices}]
    permissions: list[str] = field(default_factory=list)
    min_app: str = ""
    error: str = ""
    enabled: bool = False
    loaded: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "version": self.version,
                "description": self.description, "error": self.error,
                "enabled": self.enabled, "loaded": self.loaded,
                "path": str(self.directory)}


def needs_newer_app(min_app: str) -> bool:
    if not min_app:
        return False
    from . import __version__
    from .update import is_newer

    return is_newer(min_app, __version__)


def _secret_keys(settings: list) -> set[str]:
    return {str(x["key"]) for x in settings if x.get("type") == "password" and x.get("key")}


def _read_config(path: Path) -> dict:
    """读插件的 config.json；密码项在磁盘上是加密的，这里解开。"""
    from .secrets import PREFIX, unprotect

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: unprotect(v) if isinstance(v, str) and v.startswith(PREFIX) else v
            for k, v in data.items()}


def _write_config(path: Path, values: dict, secret: set[str]) -> None:
    from .secrets import protect

    data = {k: protect(v) if k in secret and isinstance(v, str) else v
            for k, v in values.items()}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_manifest(directory: Path) -> Manifest:
    """只读 plugin.json，不导入任何代码。不合格的带 error 返回。"""
    fallback = directory.name
    try:
        raw = json.loads((directory / "plugin.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return Manifest(fallback, fallback, "", "", directory, error=f"plugin.json 读不了：{exc}")
    if not isinstance(raw, dict):
        return Manifest(fallback, fallback, "", "", directory, error="plugin.json 不是对象")
    pid = str(raw.get("id") or "")
    name = str(raw.get("name") or pid)
    version = str(raw.get("version") or "")
    entry = str(raw.get("entry") or "main.py")
    desc = str(raw.get("description") or "")
    schema = raw.get("settings")
    wants = raw.get("permissions")
    m = Manifest(pid or fallback, name, version, entry, directory, description=desc,
                 settings=[x for x in schema if isinstance(x, dict)
                           and (x.get("key") or x.get("type") == "section")]
                 if isinstance(schema, list) else [],
                 permissions=[k for k in PERMISSIONS if k in wants]
                 if isinstance(wants, list) else [],
                 min_app=str(raw.get("min_app") or ""))
    if not _ID_RE.match(pid):
        m.error = "id 只能是小写字母、数字、-、_，且以字母开头"
    elif pid != directory.name:
        m.error = "id 必须和目录名一致"
    elif raw.get("api") != API_VERSION:
        m.error = f"接口版本 {raw.get('api')!r} 不兼容（本程序是 {API_VERSION}）"
    elif needs_newer_app(m.min_app):
        m.error = f"需要 LCSAY {m.min_app} 或更新的版本"
    else:
        target = (directory / entry).resolve()
        try:
            target.relative_to(directory.resolve())
        except ValueError:
            m.error = "entry 不能指到插件目录外面"
        else:
            if not target.is_file():
                m.error = f"入口文件 {entry} 不存在"
    return m


class PluginApi:
    """交给插件的全部能力。"""

    def __init__(self, host: PluginHost, manifest: Manifest) -> None:
        self._host = host
        self.id = manifest.id
        self._name = manifest.name or manifest.id
        self.data_dir = manifest.directory
        self.log = logging.getLogger(f"plugin.{manifest.id}")
        self.permissions = frozenset(manifest.permissions)
        self._secret = _secret_keys(manifest.settings)
        self._worker = Worker(f"plugin-{manifest.id}", self.log)
        self._closed = False
        self._text_handlers: list[Callable[[str, str], None]] = []
        self._events: dict[str, list[Callable[[dict], None]]] = {}
        self._osc: list[tuple[str, Callable[[str, Any], None]]] = []
        self._hotkeys: list[Hotkey] = []
        self._osc_rate = Bucket(30, 60)
        self._track_rate = Bucket(120, 240)      # /tracking/*：姿势要连续发，单独给大一点
        self._talk_rate = Bucket(0.5, 5)
        self._translate_rate = Bucket(2, 10)
        self._note_rate = Bucket(1, 5)
        self._bubble: tuple[str, float] | None = None
        self._bubble_lock = threading.Lock()
        self._players: tuple[str, ...] = ()
        self._status_fn: Callable[[], list[dict]] | None = None
        self._lists: dict[str, tuple[Callable[[], list[dict]], Callable[[str], None]]] = {}
        self._progress = ""
        self._flags: Callable[[], dict] | None = None
        self._actions: dict[str, tuple[Callable[[], list[dict]], Callable[[str, str], str]]] = {}
        self._board: tuple[str, list[tuple[str, str]], Callable[[dict], dict]] | None = None
        self._config: dict | None = None

    def _need(self, permission: str) -> None:
        if permission not in self.permissions:
            raise PluginPermissionError(
                f'要先在 plugin.json 的 "permissions" 里写上 "{permission}"')

    def _close(self) -> None:
        """卸载：停掉线程、定时器、快捷键，之后的输出一律不做。"""
        self._closed = True
        self._worker.stop()
        for key in self._hotkeys:
            key.cancel()
        self._hotkeys.clear()

    # 事件：handler(字典) 在插件自己的线程里调。能订阅什么、字典里有什么见 docs/plugins.md
    def on(self, event: str, handler: Callable[[dict], None]) -> None:
        if event not in EVENTS:
            raise ValueError(f"没有「{event}」这个事件；有：{'、'.join(EVENTS)}")
        if EVENTS[event]:
            self._need(EVENTS[event])
        self._events.setdefault(event, []).append(handler)
        if event in OSC_EVENTS:
            self._host.osc_changed(self.id)

    def on_translated(self, handler: Callable[[dict], None]) -> None:
        """每翻好一句：{"src" 原文, "dst" 译文, "channel", "ts", "typed" 是不是打字 / 插件发的}。"""
        self.on("translated", handler)

    def on_avatar_change(self, handler: Callable[[dict], None]) -> None:
        """换了 VRChat 模型：{"id": "avtr_…"}。"""
        self.on("avatar", handler)

    # OSC：收 VRChat 发来的。handler(地址, 值)；地址末尾可以写一个 * 匹配开头相同的一批
    def osc_on(self, address: str, handler: Callable[[str, Any], None]) -> None:
        self._need("osc_receive")
        self._osc.append((check_address(address, pattern=True), handler))
        self._host.osc_changed(self.id)

    # 发给 VRChat。值是布尔 / 整数 / 小数 / 文字或列表；每秒最多约 30 条，超了返回 False。
    # /chatbox 不能发（只有 /chatbox/typing 这个“正在输入”指示可以），气泡用 say() 或 show_bubble()
    def osc_send(self, address: str, value: Any) -> bool:
        self._need("osc_send")
        bucket = self._track_rate if address.lower().startswith("/tracking/") else self._osc_rate
        if self._closed or not bucket.take():
            return False
        return self._host.osc_out.send(address, value)

    # 输出。say 和打字说话一样：翻译、发气泡、朗读、进历史。平均两秒一句，太密返回 False
    def say(self, text: str) -> bool:
        self._need("say")
        text = str(text).strip()[:TEXT_MAX]
        services = self._host.services
        if not text or services is None or self._closed or not self._talk_rate.take():
            return False
        services.say(text)
        return True

    # 原样发到气泡，不翻译、不进历史。等你没在说话、译文也发完了才发；同一个插件只排最新的一条，
    # 30 秒还轮不到就不发了。返回 False = 没开「发送到 VRChat」或文字是空的
    def show_bubble(self, text: str) -> bool:
        self._need("bubble")
        text = str(text).strip()
        services = self._host.services
        if not text or services is None or self._closed or not services.bubble_on():
            return False
        with self._bubble_lock:
            waiting = self._bubble is not None
            self._bubble = (text, time.monotonic() + BUBBLE_WAIT_S)
        if not waiting:
            self._worker.schedule(0, self._pump_bubble)
        return True

    def _pump_bubble(self) -> None:
        with self._bubble_lock:
            if self._bubble is None:
                return
            text, until = self._bubble
            services = self._host.services
            if time.monotonic() > until or services is None or services.try_bubble(text):
                self._bubble = None
                return
        self._worker.schedule(BUBBLE_RETRY_S, self._pump_bubble)

    # 在扬声器通道的字幕 / 聊天窗口里显示一行，前面带插件名。只有用户自己看得见，不进历史。
    # 字幕关着时只在状态栏提示。每秒一条，太密返回 False
    def show_subtitle(self, text: str) -> bool:
        self._need("subtitle")
        text = str(text).strip()[:TEXT_MAX]
        services = self._host.services
        if not text or services is None or self._closed or not self._note_rate.take():
            return False
        services.note(self._name, text)
        return True

    # 用「同声传译」设置的声音读一段文字，不翻译。同声传译关着、太密时返回 False
    def speak(self, text: str) -> bool:
        self._need("speak")
        text = str(text).strip()[:TEXT_MAX]
        services = self._host.services
        if not text or services is None or self._closed or not self._talk_rate.take():
            return False
        return bool(services.speak(text))

    # 翻译一段文字，返回译文。会联网、会阻塞，别在界面线程调的那几个函数里用。
    # target / source 是 zh、en、ja 这样的代码。没翻出来、太频繁抛 RuntimeError
    def translate(self, text: str, target: str, source: str = "auto") -> str:
        self._need("translate")
        text = str(text)
        if not text.strip():
            return ""
        if len(text) > TRANSLATE_MAX:
            raise ValueError(f"一次最多翻译 {TRANSLATE_MAX} 字")
        services = self._host.services
        if services is None or self._closed or not self._translate_rate.take():
            raise RuntimeError("翻译太频繁，或者现在不能翻译")
        return str(services.translate(text, source, target))

    # 状态：{"mic","speaker","tts","muted"（没收到过是 None）,"source_lang","target_lang","scene"}
    def state(self) -> dict:
        self._need("status")
        services = self._host.services
        return {**(services.state() if services is not None else {}), "muted": self._host.muted}

    # 当前房间 {"world","players"}（不含自己）；没开「读取 VRChat 房间名单」或不在房间里是 {}
    def room(self) -> dict:
        self._need("room")
        services = self._host.services
        return services.room() if services is not None else {}

    def scenes(self) -> list[dict]:
        """[{"id","name","current"}]"""
        self._need("control")
        services = self._host.services
        return services.scenes() if services is not None else []

    # 控制：马上返回，稍后在界面线程生效；结果看 mic / speaker_channel 事件
    def set_mic(self, on: bool) -> None:
        self._control("mic", on=bool(on))

    def set_speaker_channel(self, on: bool) -> None:
        self._control("speaker", on=bool(on))

    def set_tts(self, on: bool) -> None:
        self._control("tts", on=bool(on))

    def switch_scene(self, name: str) -> bool:
        """按名字或 id 切场景；没有这个场景返回 False。"""
        found = next((x for x in self.scenes() if name in (x["id"], x["name"])), None)
        if found is None:
            return False
        self._control("scene", id=found["id"])
        return True

    def _control(self, what: str, **fields: Any) -> None:
        self._need("control")
        if self._host.services is not None and not self._closed:
            self._host.services.control(what, **fields)

    # 全局快捷键，写法如 "ctrl+alt+k"、"f8"；空字符串 = 不注册。没注册上时提示用户，
    # 返回值的 ok 是 False、error 是原因。cancel() 取消；卸载插件时自动取消
    def hotkey(self, spec: str, handler: Callable[[], Any]) -> Hotkey:
        self._need("hotkey")
        key = Hotkey("" if self._closed else spec, lambda: self._worker.post(handler))
        if key.error:
            self.notify(key.error)
        self._hotkeys = [k for k in self._hotkeys if k.ok]
        self._hotkeys.append(key)
        return key

    # 定时器：最短 0.1 秒，返回值 cancel() 取消；卸载插件时自动取消
    def every(self, seconds: float, handler: Callable[[], Any]) -> Timer:
        return self._worker.schedule(seconds, handler, repeat=True)

    def after(self, seconds: float, handler: Callable[[], Any]) -> Timer:
        return self._worker.schedule(seconds, handler)

    # 文字
    def on_text(self, handler: Callable[[str, str], None]) -> None:
        """订阅识别出的每一句原文：handler(text, channel)。

        channel：mic 我说的，speaker 扬声器里听到的，ocr 屏幕上认出来的文字。
        """
        self._text_handlers.append(handler)

    # 状态：插件页上的「连接 / 检测」那几行。fn() 返回 [{"name","state","text"}]，
    # state 是 ok / warn / bad；会在后台线程里调用，可以联网，但别太慢（页面等它几秒）
    def on_status(self, fn: Callable[[], list[dict]]) -> None:
        self._status_fn = fn

    # 插件页上的一张「列表」卡片：每行一段文字、右边一个删除按钮。标题不同就是另一张卡片。
    # items() 返回 [{"id": 字符串, "text": 文字}]；remove(id) 在用户点删除时调用。
    # 两个都在界面线程里调用，要马上返回。
    def on_list(self, title: str, items: Callable[[], list[dict]],
                remove: Callable[[str], None]) -> None:
        self._lists[str(title)] = (items, remove)

    # 插件页上的一张「操作」卡片：每行一段说明文字加一个按钮。标题不同就是另一张卡片。
    # items() 返回 [{"id","label"（按钮字）,"text"（说明）,"confirm"（点之前弹的确认文字，可省）,
    # "choices"（[[值,字]]，有就在确认框里让用户选一个，可省）}]，在界面线程里调用、要马上返回；
    # run(id, choice) 在后台线程里执行（可以慢、可以联网），返回一句结果文字显示给用户。
    def on_actions(self, title: str, items: Callable[[], list[dict]],
                   run: Callable[[str, str], str]) -> None:
        self._actions[str(title)] = (items, run)

    # 旗标：配置项的 show_if 里以 "@" 开头的键读这里。fn() 返回 {名字: 布尔}，
    # 在界面线程里调用、要马上返回（别联网、别起子进程）。
    def on_flags(self, fn: Callable[[], dict]) -> None:
        self._flags = fn

    # 操作进行中给用户看的一句进度文字（如「正在下载… 40%」），插件页每半秒读一次。
    def report(self, text: str) -> None:
        self._progress = str(text)

    # 下载一个文件：只收 https；大小与 sha256 必须钉死，对不上不落盘（落盘前是 .part）。
    # GitHub 的链接自动走本软件的加速线路、直连垫底。dest 必须在插件自己的目录里。
    # progress(已收字节, 总字节) 可省；cancel 是 threading.Event，可省。失败抛异常。
    def download(self, url: str, dest: Path, *, size: int, sha256: str,
                 progress: Callable[[int, int], None] | None = None,
                 cancel: threading.Event | None = None) -> Path:
        from . import downloader
        from .local_models import github_routes

        if not str(url).startswith("https://"):
            raise ValueError("只能从 https 下载")
        dest = Path(dest).resolve()
        if self.data_dir.resolve() not in dest.parents:
            raise ValueError("只能下载到插件自己的目录里")
        return downloader.download_file(github_routes(str(url)), dest, size=int(size),
                                        sha256=str(sha256), progress=progress, cancel=cancel)

    # 看板变量：装了这个插件，看板页的「插入变量」里就多一个「插件 → 组名」子菜单。
    # items 是 [(键, 显示名)]，键只能用小写字母和下划线；provider(context) 返回 {键: 文字}，
    # context 有 song / artist / seconds（正在放的歌与已播秒数，没在放就没有）。
    # provider 在界面线程里每秒调用，必须马上返回：要联网就自己后台取、这里只读缓存。
    def board_variables(self, group: str, items: list[tuple[str, str]],
                        provider: Callable[[dict], dict]) -> None:
        self._board = (group, [(k, n) for k, n in items if re.fullmatch(r"[a-z_]+", k)],
                       provider)

    # 提示
    def notify(self, message: str) -> None:
        self._host.notify(f"[{self.id}] {message}")

    # 插件自己存的东西（记录、缓存）放这里：在插件文件夹外面，更新和删除插件都不会动它。
    # `data_dir` 是插件文件夹本身，更新时除了 config.json 都会换成新的
    @property
    def store_dir(self) -> Path:
        path = self._host.root().parent / STORE_NAME / self.id
        path.mkdir(parents=True, exist_ok=True)
        return path

    # 配置（存在插件目录里的 config.json，与主配置分开；password 类型的项落盘时加密）。
    # 用户在插件页改了配置会有 config 事件
    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    def config(self) -> dict:
        if self._config is None:
            self._config = _read_config(self.config_path)
        return self._config

    def save_config(self) -> None:
        _write_config(self.config_path, self.config(), self._secret)

    # 系统媒体控件：当前的歌（放着或暂停着，没有会话是空字典）与播放控制。会阻塞，别在界面线程里调。
    # 字段：song artist album album_artist player song_state song_seconds song_total song_left …
    # action：play / pause / toggle / next / previous。
    # 默认只认音乐软件，不认浏览器和视频软件；用户在「气泡看板」页可以改成什么都认
    def now_playing(self) -> dict:
        return self._host.now_playing()

    def media_control(self, action: str) -> bool:
        return self._host.media_control(action)

    # 只认这几个播放器（程序名里带的一段字，如 "cloudmusic"），看板里的歌名也跟着；不写 = 恢复默认
    def use_player(self, *names: str) -> None:
        self._players = tuple(str(x).strip().lower() for x in names if str(x).strip())

    # 打开 URI（orpheus://、spotify: 等）。只允许 http(s) 与插件声明过的 scheme
    def open_uri(self, uri: str) -> bool:
        return self._host.open_uri(uri)


@dataclass
class _Loaded:
    manifest: Manifest
    api: PluginApi
    module: Any = None


class PluginHost:
    def __init__(self, notify: Callable[[str], None] | None = None,
                 root: Path | None = None,
                 enabled: Callable[[], set[str]] | None = None,
                 services: Any = None,
                 media_from: Callable[[], str] = lambda: "music") -> None:
        self._notify = notify
        self._media_from = media_from
        self._root = root
        self._enabled = enabled or (lambda: set())
        self._loaded: dict[str, _Loaded] = {}
        self._lock = threading.Lock()
        #: 主程序的功能（见 plugin_services）；没有时输出和控制都不做
        self.services = services
        self.osc_out = OscOut(lambda: self.services.osc_target() if self.services is not None
                              else ("127.0.0.1", 9000))
        #: 最近一次收到的游戏内静音状态；还没收到过是 None
        self.muted: bool | None = None
        self._phases: dict[str, bool] = {}
        self.opened: list[str] = []          # 测试里看开了什么

    # ---------- 目录与发现 ----------
    def root(self) -> Path:
        if self._root is not None:
            return self._root
        from .paths import data_dir

        return data_dir() / "plugins"

    def discover(self) -> list[Manifest]:
        root = self.root()
        out: list[Manifest] = []
        if not root.is_dir():
            return out
        enabled = self._enabled()
        for child in sorted(root.iterdir()):
            if child.is_dir() and (child / "plugin.json").is_file():
                m = read_manifest(child)
                m.enabled = m.id in enabled
                m.loaded = m.id in self._loaded
                out.append(m)
        return out

    def read_config(self, pid: str) -> dict:
        return _read_config(self.root() / pid / "config.json")

    def write_config(self, pid: str, values: dict) -> None:
        """界面改了配置：合并写盘，并让已加载的插件下次读到新值。"""
        merged = self.read_config(pid)
        merged.update(values)
        folder = self.root() / pid
        _write_config(folder / "config.json", merged,
                      _secret_keys(read_manifest(folder).settings))
        item = self._loaded.get(pid)
        if item is not None:
            item.api._config = None
            self._tell(item.api, "config", dict(values))

    # ---------- 加载 ----------
    def load_enabled(self) -> list[str]:
        """加载所有已启用且合格的插件；返回这次新加载成功的 id。已加载的不重复加载。"""
        done: list[str] = []
        enabled = self._enabled()
        for m in self.discover():
            if m.id in self._loaded or m.id not in enabled:
                continue
            if m.error:
                log.warning("插件 %s 不合格：%s", m.id, m.error)
                self.notify(f"插件 {m.id} 没加载：{m.error}")
                continue
            if self.load(m):
                done.append(m.id)
        # 被取消启用的卸掉
        for pid in list(self._loaded):
            if pid not in enabled:
                self.unload(pid)
        return done

    def load(self, m: Manifest) -> bool:
        api = PluginApi(self, m)
        entry = (m.directory / m.entry).resolve()
        try:
            spec = importlib.util.spec_from_file_location(f"lcsay_plugin_{m.id}", entry)
            if spec is None or spec.loader is None:
                raise ImportError("无法建立模块")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            # 入口旁边的模块（同目录 import）
            sys.path.insert(0, str(m.directory))
            try:
                spec.loader.exec_module(module)
            finally:
                try:
                    sys.path.remove(str(m.directory))
                except ValueError:
                    pass
            register = getattr(module, "register", None)
            if not callable(register):
                raise ImportError("入口没有 register(api)")
            register(api)
        except Exception as exc:
            log.warning("插件 %s 加载失败：%s", m.id, exc, exc_info=True)
            self.notify(f"插件 {m.id} 加载失败：{exc}")
            sys.modules.pop(f"lcsay_plugin_{m.id}", None)
            api._close()
            return False
        with self._lock:
            self._loaded[m.id] = _Loaded(m, api, module)
        api._worker.start()
        self.osc_changed(m.id)
        log.info("插件已加载：%s %s", m.id, m.version)
        return True

    def unload(self, pid: str) -> None:
        with self._lock:
            item = self._loaded.pop(pid, None)
        if item is None:
            return
        item.api._worker.stop()                  # unregister 期间还能发 OSC，比如把参数归零
        fn = getattr(item.module, "unregister", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                log.warning("插件 %s 卸载时出错", pid, exc_info=True)
        item.api._close()
        self._advertise()
        if self._listens(item.api) and self.services is not None:
            self.services.osc_changed()
        sys.modules.pop(f"lcsay_plugin_{pid}", None)

    def loaded_ids(self) -> list[str]:
        return sorted(self._loaded)

    @staticmethod
    def board_key(pid: str, key: str) -> str:
        """看板里写的变量名：插件 id + 键，免得不同插件撞名；只含小写字母与下划线。"""
        return re.sub(r"[^a-z_]", "_", pid) + "_" + key

    def board_groups(self) -> list[tuple[str, list[tuple[str, str]]]]:
        """已载入的插件给看板加的变量：[(组名, [(看板里的键, 显示名)])]。"""
        out: list[tuple[str, list[tuple[str, str]]]] = []
        for pid, item in sorted(self._loaded.items()):
            if item.api._board is not None:
                group, items, _fn = item.api._board
                out.append((group, [(self.board_key(pid, k), n) for k, n in items]))
        return out

    def board_values(self, context: dict) -> dict[str, str]:
        """各插件此刻提供的看板变量值。插件出错只丢它自己的，不影响看板。"""
        found: dict[str, str] = {}
        for pid, item in list(self._loaded.items()):
            if item.api._board is None:
                continue
            _group, items, fn = item.api._board
            try:
                got = fn(dict(context)) or {}
            except Exception as exc:  # noqa: BLE001
                log.debug("插件 %s 的看板变量出错：%s", pid, exc)
                got = {}
            for key, _name in items:
                found[self.board_key(pid, key)] = str(got.get(key, "") or "")
        return found

    def action_titles(self, pid: str) -> list[str]:
        item = self._loaded.get(pid)
        return list(item.api._actions) if item is not None else []

    def action_items(self, pid: str, title: str) -> list[dict]:
        item = self._loaded.get(pid)
        card = item.api._actions.get(title) if item is not None else None
        if card is None:
            return []
        try:
            rows = card[0]()
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 的操作列表出错：%s", pid, exc)
            return []
        out = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            choices = [(str(c[0]), str(c[1])) for c in r.get("choices") or []
                       if isinstance(c, (list, tuple)) and len(c) == 2]
            out.append({"id": str(r["id"]), "label": str(r.get("label") or r["id"]),
                        "text": str(r.get("text") or ""), "confirm": str(r.get("confirm") or ""),
                        "choices": choices})
        return out

    def flags(self, pid: str) -> dict:
        item = self._loaded.get(pid)
        if item is None or item.api._flags is None:
            return {}
        try:
            got = item.api._flags()
        except Exception as exc:  # noqa: BLE001
            log.debug("插件 %s 的旗标出错：%s", pid, exc)
            return {}
        return {str(k): bool(v) for k, v in got.items()} if isinstance(got, dict) else {}

    def action_progress(self, pid: str) -> str:
        item = self._loaded.get(pid)
        return item.api._progress if item is not None else ""

    def action_run(self, pid: str, title: str, action_id: str, choice: str = "") -> str:
        item = self._loaded.get(pid)
        card = item.api._actions.get(title) if item is not None else None
        if item is None or card is None:
            return ""
        item.api._progress = ""
        try:
            return str(card[1](action_id, choice) or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 的操作 %s 出错：%s", pid, action_id, exc)
            return f"出错：{exc}"

    def list_titles(self, pid: str) -> list[str]:
        item = self._loaded.get(pid)
        return list(item.api._lists) if item is not None else []

    def list_items(self, pid: str, title: str) -> list[dict]:
        item = self._loaded.get(pid)
        card = item.api._lists.get(title) if item is not None else None
        if card is None:
            return []
        try:
            rows = card[0]()
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 的列表出错：%s", pid, exc)
            return []
        return [{"id": str(r.get("id", "")), "text": str(r.get("text", ""))}
                for r in rows if isinstance(r, dict)]

    def list_remove(self, pid: str, title: str, row_id: str) -> None:
        item = self._loaded.get(pid)
        card = item.api._lists.get(title) if item is not None else None
        if card is None:
            return
        try:
            card[1](row_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 删除列表项出错：%s", pid, exc)

    def has_status(self, pid: str) -> bool:
        item = self._loaded.get(pid)
        return item is not None and item.api._status_fn is not None

    def check_status(self, pid: str) -> list[dict]:
        """让插件自查一次（连得上吗、检测到了吗）。没提供或出错返回空表，不抛异常。"""
        item = self._loaded.get(pid)
        fn = item.api._status_fn if item is not None else None
        if fn is None:
            return []
        try:
            rows = fn()
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 自查出错：%s", pid, exc)
            return [{"name": "自查", "state": "bad", "text": f"出错：{exc}"}]
        out: list[dict] = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                state = str(row.get("state") or "ok")
                out.append({"name": str(row.get("name") or ""),
                            "state": state if state in ("ok", "warn", "bad") else "warn",
                            "text": str(row.get("text") or "")})
        return out

    # ---------- 分发 ----------
    def dispatch(self, name: str, payload: dict) -> None:
        """引擎的每个事件都会来这里（任意线程，很频繁）；只排队，不在这里跑插件代码。"""
        if not self._loaded:
            return
        if name == "asr":
            text = str(payload.get("text") or "").strip()
            if text:
                channel = str(payload.get("channel") or "mic")
                for item in self._targets():
                    for handler in list(item.api._text_handlers):
                        item.api._worker.post(handler, text, channel)
        elif name == "published":
            self._event("translated", {
                "src": str(payload.get("src") or ""), "dst": str(payload.get("dst") or ""),
                "channel": str(payload.get("channel") or "mic"),
                "ts": payload.get("ts") or time.time(), "typed": bool(payload.get("typed"))})
        elif name == "state":
            self._phase("mic", payload.get("phase"))
            self._phase("speaker_channel", (payload.get("speaker") or {}).get("phase"))
        elif name == "speaker_label":
            self._event("speaker", {
                "src": str(payload.get("src") or ""), "name": str(payload.get("name") or ""),
                "number": payload.get("number"),
                "also": [dict(x) for x in payload.get("also") or []]})
        elif name == "vrc_room":
            self._event("room", {"world": payload.get("world") or "",
                                 "players": list(payload.get("players") or [])})
            for ts, kind, who in payload.get("events") or []:
                if ts >= time.time() - 30:       # 刚开始读日志时会把之前的进出也读出来
                    self._event(f"player_{kind}", {"name": who, "ts": ts})

    def _targets(self) -> list[_Loaded]:
        with self._lock:
            return list(self._loaded.values())

    def _tell(self, api: PluginApi, event: str, payload: dict) -> None:
        for handler in list(api._events.get(event, ())):
            api._worker.post(handler, dict(payload))      # 各拿各的一份，改了不影响别人

    def _event(self, event: str, payload: dict) -> None:
        for item in self._targets():
            self._tell(item.api, event, payload)

    def _phase(self, event: str, phase: object) -> None:
        """只在「开始听 / 不听了」变化时报一次。"""
        on = phase == "recording"
        if on != self._phases.get(event, False):
            self._phases[event] = on
            self._event(event, {"on": on})

    # ---------- OSC 接收 ----------
    @staticmethod
    def _listens(api: PluginApi) -> bool:
        return bool(api._osc) or any(api._events.get(e) for e in OSC_EVENTS)

    def wants_osc(self) -> bool:
        return any(self._listens(item.api) for item in self._targets())

    def osc_changed(self, pid: str) -> None:
        """已载入的插件在听 OSC：请主程序把接收端口打开（已经开着就没有动作）。"""
        item = self._loaded.get(pid)
        if item is not None and self.services is not None and self._listens(item.api):
            self._advertise()
            self.services.osc_changed()

    def _advertise(self) -> None:
        """有插件要头和手腕的位姿才向 VRChat 要；最后一个关掉后就不再要。"""
        from . import oscquery

        oscquery.set_vrsystem(any(
            pattern.startswith("/tracking/vrsystem")
            for item in self._targets() for pattern, _handler in item.api._osc))

    def osc_message(self, address: str, args: tuple) -> None:
        """收到一条 OSC（接收线程里调，每秒可能上百条）。"""
        value: Any = args[0] if len(args) == 1 else list(args)
        if address == MUTE_ADDRESS and args:
            muted = bool(args[0])
            if muted != self.muted:
                self.muted = muted
                self._event("mute", {"muted": muted})
        elif address == AVATAR_ADDRESS and args:
            self._event("avatar", {"id": str(args[0])})
        for item in self._targets():
            for number, (pattern, handler) in enumerate(list(item.api._osc)):
                if address == pattern or (pattern.endswith("*")
                                          and address.startswith(pattern[:-1])):
                    # 小数多半是连续变的（速度、口型）：插件来不及处理时只留最新的。
                    # 布尔和整数一条不少，按下又松开不能合成一条
                    latest = (number, address) if isinstance(value, float) else None
                    item.api._worker.post(handler, address, value, latest=latest)

    def close(self) -> None:
        for pid in list(self._loaded):
            self.unload(pid)

    # ---------- 给插件用的 ----------
    def notify(self, message: str) -> None:
        if self._notify:
            try:
                self._notify(message)
            except Exception:  # noqa: BLE001
                pass

    def players(self) -> tuple[str, ...] | None:
        """歌名和播放控制认哪些播放器：插件指定了就只认那几个。None = 什么都认。"""
        from .board_sources import players_for

        return players_for(self._media_from(),
                           tuple(name for item in self._targets() for name in item.api._players))

    def now_playing(self) -> dict:
        from .board_sources import now_playing

        try:
            return dict(now_playing(self.players()))
        except Exception as exc:  # noqa: BLE001
            log.debug("读媒体信息失败：%s", exc)
            return {}

    def media_control(self, action: str) -> bool:
        from .board_sources import media_control

        try:
            return media_control(action, self.players())
        except Exception as exc:  # noqa: BLE001
            log.debug("播放控制 %s 失败：%s", action, exc)
            return False

    _SAFE_SCHEMES = ("http://", "https://", "orpheus://", "spotify:", "spotify://")

    def open_uri(self, uri: str) -> bool:
        if not uri.lower().startswith(self._SAFE_SCHEMES):
            log.warning("插件想打开不允许的地址：%s", uri[:60])
            return False
        self.opened.append(uri)
        if sys.platform == "linux":
            from .linux.desktop import open_target

            return open_target(uri)
        if os.name == "nt":
            try:
                os.startfile(uri)
                return True
            except OSError as exc:
                log.warning("打开 %s 失败：%s", uri[:60], exc)
                return False
        return False
