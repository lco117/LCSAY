"""插件宿主：发现、校验、加载官方/第三方插件，并把"识别出的文字"分发给它们。

插件是一个目录，里面 `plugin.json` 声明身份和接口版本，
**读 manifest 不执行插件代码**；只有用户在设置里启用了的插件才会被导入。

目录：`<数据目录>/plugins/<id>/`
    plugin.json   {"id","name","version","api":1,"entry":"main.py"}
    main.py       def register(api): ...      （可选 def unregister(): ...）

插件拿到的 `PluginApi` 只有很窄的几样：订阅文字、提示、读写自己的配置、打开 URI、日志。
插件跑在本进程里，所以只加载用户明确启用的；回调放在独立线程，慢请求不会卡住识别。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import queue
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("plugins")

API_VERSION = 1
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")
_QUEUE_MAX = 200


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    entry: str
    directory: Path
    description: str = ""
    settings: list = field(default_factory=list)   # 界面表单：[{key,label,type,choices}]
    error: str = ""
    enabled: bool = False
    loaded: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "version": self.version,
                "description": self.description, "error": self.error,
                "enabled": self.enabled, "loaded": self.loaded,
                "path": str(self.directory)}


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
    m = Manifest(pid or fallback, name, version, entry, directory, description=desc,
                 settings=[x for x in schema if isinstance(x, dict) and x.get("key")]
                 if isinstance(schema, list) else [])
    if not _ID_RE.match(pid):
        m.error = "id 只能是小写字母、数字、-、_，且以字母开头"
    elif pid != directory.name:
        m.error = "id 必须和目录名一致"
    elif raw.get("api") != API_VERSION:
        m.error = f"接口版本 {raw.get('api')!r} 不兼容（本程序是 {API_VERSION}）"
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
        self.data_dir = manifest.directory
        self.log = logging.getLogger(f"plugin.{manifest.id}")
        self._text_handlers: list[Callable[[str, str], None]] = []
        self._status_fn: Callable[[], list[dict]] | None = None
        self._list: tuple[str, Callable[[], list[dict]], Callable[[str], None]] | None = None
        self._progress = ""
        self._flags: Callable[[], dict] | None = None
        self._actions: tuple[str, Callable[[], list[dict]], Callable[[str, str], str]] | None = None
        self._board: tuple[str, list[tuple[str, str]], Callable[[dict], dict]] | None = None
        self._config: dict | None = None

    # 文字
    def on_text(self, handler: Callable[[str, str], None]) -> None:
        """订阅识别出的每一句原文：handler(text, channel)，channel 是 mic / speaker。"""
        self._text_handlers.append(handler)

    # 状态：插件页上的「连接 / 检测」那几行。fn() 返回 [{"name","state","text"}]，
    # state 是 ok / warn / bad；会在后台线程里调用，可以联网，但别太慢（页面等它几秒）
    def on_status(self, fn: Callable[[], list[dict]]) -> None:
        self._status_fn = fn

    # 插件页上的一张「列表」卡片：每行一段文字、右边一个删除按钮。
    # items() 返回 [{"id": 字符串, "text": 文字}]；remove(id) 在用户点删除时调用。
    # 两个都在界面线程里调用，要马上返回。
    def on_list(self, title: str, items: Callable[[], list[dict]],
                remove: Callable[[str], None]) -> None:
        self._list = (title, items, remove)

    # 插件页上的一张「操作」卡片：每行一段说明文字加一个按钮。
    # items() 返回 [{"id","label"（按钮字）,"text"（说明）,"confirm"（点之前弹的确认文字，可省）,
    # "choices"（[[值,字]]，有就在确认框里让用户选一个，可省）}]，在界面线程里调用、要马上返回；
    # run(id, choice) 在后台线程里执行（可以慢、可以联网），返回一句结果文字显示给用户。
    def on_actions(self, title: str, items: Callable[[], list[dict]],
                   run: Callable[[str, str], str]) -> None:
        self._actions = (title, items, run)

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

    # 配置（存在插件目录里的 config.json，与主配置分开）
    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    def config(self) -> dict:
        if self._config is None:
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
                self._config = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._config = {}
        return self._config

    def save_config(self) -> None:
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.config(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

    # 系统媒体控件：正在放的歌（没在放是空字典）与播放控制。会阻塞，别在界面线程里调。
    # 字段：song artist album album_artist player song_seconds song_total song_left …
    # action：play / pause / toggle / next / previous；按设置里「只认某个播放器」来选会话
    def now_playing(self) -> dict:
        return self._host.now_playing()

    def media_control(self, action: str) -> bool:
        return self._host.media_control(action)

    # 打开 URI（orpheus://、spotify: 等）。只允许 http(s) 与插件声明过的 scheme
    def open_uri(self, uri: str) -> bool:
        return self._host.open_uri(uri)


@dataclass
class _Loaded:
    manifest: Manifest
    api: PluginApi
    module: Any = None
    handlers: list = field(default_factory=list)


class PluginHost:
    def __init__(self, notify: Callable[[str], None] | None = None,
                 root: Path | None = None,
                 enabled: Callable[[], set[str]] | None = None,
                 player: Callable[[], str] | None = None) -> None:
        self._notify = notify
        self._player = player or (lambda: "")
        self._root = root
        self._enabled = enabled or (lambda: set())
        self._loaded: dict[str, _Loaded] = {}
        self._lock = threading.Lock()
        self._queue: queue.Queue = queue.Queue(maxsize=_QUEUE_MAX)
        self._worker: threading.Thread | None = None
        self._closed = False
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
        try:
            data = json.loads((self.root() / pid / "config.json").read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_config(self, pid: str, values: dict) -> None:
        """界面改了配置：合并写盘，并让已加载的插件下次读到新值。"""
        merged = self.read_config(pid)
        merged.update(values)
        path = self.root() / pid / "config.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        item = self._loaded.get(pid)
        if item is not None:
            item.api._config = None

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
            return False
        with self._lock:
            self._loaded[m.id] = _Loaded(m, api, module)
        self._ensure_worker()
        log.info("插件已加载：%s %s", m.id, m.version)
        return True

    def unload(self, pid: str) -> None:
        with self._lock:
            item = self._loaded.pop(pid, None)
        if item is None:
            return
        fn = getattr(item.module, "unregister", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                log.warning("插件 %s 卸载时出错", pid, exc_info=True)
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

    def action_title(self, pid: str) -> str:
        item = self._loaded.get(pid)
        return item.api._actions[0] if item is not None and item.api._actions else ""

    def action_items(self, pid: str) -> list[dict]:
        item = self._loaded.get(pid)
        if item is None or item.api._actions is None:
            return []
        try:
            rows = item.api._actions[1]()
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

    def action_run(self, pid: str, action_id: str, choice: str = "") -> str:
        item = self._loaded.get(pid)
        if item is None or item.api._actions is None:
            return ""
        item.api._progress = ""
        try:
            return str(item.api._actions[2](action_id, choice) or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 的操作 %s 出错：%s", pid, action_id, exc)
            return f"出错：{exc}"

    def list_title(self, pid: str) -> str:
        item = self._loaded.get(pid)
        return item.api._list[0] if item is not None and item.api._list else ""

    def list_items(self, pid: str) -> list[dict]:
        item = self._loaded.get(pid)
        if item is None or item.api._list is None:
            return []
        try:
            rows = item.api._list[1]()
        except Exception as exc:  # noqa: BLE001
            log.warning("插件 %s 的列表出错：%s", pid, exc)
            return []
        return [{"id": str(r.get("id", "")), "text": str(r.get("text", ""))}
                for r in rows if isinstance(r, dict)]

    def list_remove(self, pid: str, row_id: str) -> None:
        item = self._loaded.get(pid)
        if item is None or item.api._list is None:
            return
        try:
            item.api._list[2](row_id)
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
        """引擎的每个事件都会来这里；目前只有识别出的文字交给插件。"""
        if name != "asr" or not self._loaded:
            return
        text = str(payload.get("text") or "").strip()
        if not text:
            return
        try:
            self._queue.put_nowait((text, str(payload.get("channel") or "mic")))
        except queue.Full:
            pass                              # 插件处理不过来就丢，别拖住识别

    def _ensure_worker(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._run, name="plugin-dispatch", daemon=True)
        self._worker.start()

    def _run(self) -> None:
        while not self._closed:
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                return
            text, channel = item
            self.deliver(text, channel)

    def deliver(self, text: str, channel: str) -> None:
        with self._lock:
            targets = list(self._loaded.values())
        for loaded in targets:
            for handler in list(loaded.api._text_handlers):
                try:
                    handler(text, channel)
                except Exception:
                    loaded.api.log.warning("处理文字时出错", exc_info=True)

    def close(self) -> None:
        self._closed = True
        for pid in list(self._loaded):
            self.unload(pid)
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass

    # ---------- 给插件用的 ----------
    def notify(self, message: str) -> None:
        if self._notify:
            try:
                self._notify(message)
            except Exception:  # noqa: BLE001
                pass

    def now_playing(self) -> dict:
        from .board_sources import now_playing

        try:
            return dict(now_playing(self._player()))
        except Exception as exc:  # noqa: BLE001
            log.debug("读媒体信息失败：%s", exc)
            return {}

    def media_control(self, action: str) -> bool:
        from .board_sources import media_control

        try:
            return media_control(action, self._player())
        except Exception as exc:  # noqa: BLE001
            log.debug("播放控制 %s 失败：%s", action, exc)
            return False

    _SAFE_SCHEMES = ("http://", "https://", "orpheus://", "spotify:", "spotify://")

    def open_uri(self, uri: str) -> bool:
        if not uri.lower().startswith(self._SAFE_SCHEMES):
            log.warning("插件想打开不允许的地址：%s", uri[:60])
            return False
        self.opened.append(uri)
        if os.name == "nt":
            try:
                os.startfile(uri)
                return True
            except OSError as exc:
                log.warning("打开 %s 失败：%s", uri[:60], exc)
                return False
        return False
