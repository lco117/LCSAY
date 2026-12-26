"""模型文件：定位、多路并发断点续传下载。

ASR 模型不随程序分发（Q8_0 约 811 MiB），首次运行时下载到
`数据目录/models/Qwen3-ASR-0.6B-Q8_0.gguf`。VAD 的 ONNX 只有 1.7 MiB，
直接内置在包里（`assets/silero_vad_v4.onnx`），所以离线也能先跑起来。

下载策略（实测数据见 docs/RELEASE.md「国内下载速度」）：

- 多个镜像按顺序试：自建 ModelScope 仓（配了才用）→ hf-mirror → Hugging Face。
  hf-mirror 现在把文件 302 到 Xet CAS（`cas-bridge.xethub.hf.co`），国内单连接
  只有 100~250 KB/s，**但限速是按连接算的**：实测 24 路并发稳定 3~5 MB/s，
  所以默认 24 路 Range 分片并发，整体提速 10 倍以上。
- 每片都重新过 302 会慢一半（每次 TLS + 签名跳转），所以先把 302 解析一次，
  再让所有分片直连最终的 CDN 地址（Xet CAS）。
- 断点续传：单个 `.part` 按 4 MiB 预分配，`.part.json` 记录已完成分片，中断后只补缺片。
- 校验：官方 sha256（钉值优先，其次镜像 ETag / X-Linked-Etag），不符就删掉重来。
- 进度回调给 UI，下载在后台线程里跑，可取消。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .i18n import tr
from .paths import human_mb, model_home, models_dir, require_model_home
from .settings import ONLINE_ASR

log = logging.getLogger("models")

QWEN3_REPO = "handy-computer/Qwen3-ASR-0.6B-gguf"
QWEN3_FILE = "Qwen3-ASR-0.6B-Q8_0.gguf"
QWEN3_SIZE = 850_423_456          # 字节数，用作完整性校验
QWEN3_MIN_VALID = 800_000_000     # 小于这个数一定不完整
# 官方 sha256（HuggingFace LFS oid，来自 /api/models 的 lfs.oid）。
# 体积对得上、内容被换掉的 gguf 会被加载成任意模型，所以这层必须有。
QWEN3_SHA256 = "f081b2d5e23bd669d92cc331d722a8a0681943b8e6f34b48996fd5c319b5acd8"
SKIP_HASH_ENV = "LCSAY_SKIP_MODEL_HASH"


@dataclass(frozen=True)
class Qwen3Model:
    """一个可选的本地 GGUF 识别模型。"""

    key: str
    repo: str
    file: str
    size: int
    min_valid: int
    sha256: str
    modelscope: str = ""


#: 设置里的 `asr_model`；第一个是默认
QWEN3_KEYS = ("0.6b", "1.7b")
NEMOTRON = Qwen3Model(
    "nemotron", "handy-computer/nemotron-3.5-asr-streaming-0.6b-gguf",
    "nemotron-3.5-asr-streaming-0.6b-Q8_0.gguf", 751_094_240, 751_094_240,
    "b94545b313b3223fda7b2857a52681da813935c2127643d1e9ff0c23d988089c")
# 英文版沿用 NVIDIA 的 nemotron-speech-streaming-en 文件名。两个版本不能互换。
NEMOTRON_EN = Qwen3Model(
    "nemotron-en", "handy-computer/nemotron-speech-streaming-en-0.6b-gguf",
    "nemotron-speech-streaming-en-0.6b-Q8_0.gguf", 729_650_176, 729_650_176,
    "90d8c89714cd31efc88be62a40c6b2bea57e0cc2063af1ffe2c28f1a228ca110")
NEMOTRON_NAMES = {NEMOTRON.key: "Nemotron 3.5", NEMOTRON_EN.key: "Nemotron 3"}
LOCAL_ASR_KEYS = (*QWEN3_KEYS, *NEMOTRON_NAMES)
QWEN3_LARGE = Qwen3Model(
    "1.7b", "handy-computer/Qwen3-ASR-1.7B-gguf", "Qwen3-ASR-1.7B-Q5_K_M.gguf",
    1_517_290_464, 1_450_000_000,
    "034c557fe92ff8fcd9a9c041cbdaad347be0a86a58d3a348f63cf3f0180879d0",
    modelscope="aawdawd/Qwen3-ASR-1.7B-gguf")


def qwen3_model(key: str = "0.6b") -> Qwen3Model:
    if key == NEMOTRON.key:
        return NEMOTRON
    if key == NEMOTRON_EN.key:
        return NEMOTRON_EN
    if key == QWEN3_LARGE.key:
        return QWEN3_LARGE
    return Qwen3Model("0.6b", QWEN3_REPO, QWEN3_FILE, QWEN3_SIZE, QWEN3_MIN_VALID,
                      QWEN3_SHA256, MODELSCOPE_REPO)

# --- 加速相关 -----------------------------------------------------------
CONNECTIONS_ENV = "LCSAY_MODEL_CONNECTIONS"        # 分片并发数，默认 24
MIRROR_URL_ENV = "LCSAY_MODEL_MIRROR_URL"          # 临时换源：完整文件 URL
MODELSCOPE_REPO_ENV = "LCSAY_MODELSCOPE_REPO"      # 临时换源：魔搭仓库名

# 已镜像到魔搭（字节完全一致 → sha256 不变，校验值不用改）：
#   https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf
# 内地 CDN 实测单连接 20 MB/s、多路 25 MB/s，811 MiB 约 40 秒。填了它就是首选源。
# 换仓库（比如挪到组织名下）改这里即可，上传流程见 docs/RELEASE.md「模型分发」。
MODELSCOPE_REPO = "aawdawd/Qwen3-ASR-0.6B-gguf"

MAX_CONNECTIONS = 24               # 默认并发分片数（实测 24 路最划算，上限 48）
CHUNK_SIZE = 2 * 1024 * 1024       # 每片 2 MiB -> 811 MiB 约 406 片（取消时最多丢 2 MiB/连接）
CHUNK_RETRIES = 3


def _mirror_common(model: str = "0.6b") -> tuple[dict, ...]:
    """固定镜像：hf-mirror 国内直连，huggingface 走系统代理。"""
    spec = qwen3_model(model)
    return (
        {
            "name": "hf-mirror",
            "label": "HF 镜像（国内直连）",
            "url": f"https://hf-mirror.com/{spec.repo}/resolve/main/{spec.file}",
            "use_proxy": False,
        },
        {
            "name": "huggingface",
            "label": "Hugging Face（走系统代理）",
            "url": f"https://huggingface.co/{spec.repo}/resolve/main/{spec.file}",
            "use_proxy": True,
        },
    )


def modelscope_url(model: str = "0.6b") -> str:
    """魔搭仓库的文件下载直链；没配仓库名就返回空串。换源的环境变量只管默认模型。"""
    spec = qwen3_model(model)
    swap = os.environ.get(MODELSCOPE_REPO_ENV) if spec.key == QWEN3_KEYS[0] else ""
    repo = (swap or spec.modelscope or "").strip().strip("/")
    if not repo or "/" not in repo:
        return ""
    return (
        f"https://modelscope.cn/api/v1/models/{repo}/repo"
        f"?Revision=master&FilePath={spec.file}"
    )


def build_mirrors(model: str = "0.6b") -> tuple[dict, ...]:
    """首选自定义 -> 魔搭 -> hf-mirror -> huggingface。环境变量可临时加源。"""
    items: list[dict] = []
    custom = (os.environ.get(MIRROR_URL_ENV) or "").strip()
    # 自定义地址指着某一个文件：不是这个模型的就不用，免得白下一遍再报校验不符
    if custom and (model == QWEN3_KEYS[0] or qwen3_model(model).file in custom):
        items.append({
            "name": "custom",
            "label": "自定义镜像（LCSAY_MODEL_MIRROR_URL）",
            "url": custom,
            "use_proxy": False,
        })
    ms = modelscope_url(model)
    if ms:
        items.append({
            "name": "modelscope",
            "label": "ModelScope 魔搭（国内 CDN，最快）",
            "url": ms,
            "use_proxy": False,
        })
    items.extend(_mirror_common(model))
    return tuple(items)


MIRRORS: tuple[dict, ...] = build_mirrors()


def mirrors_for(model: str = "0.6b") -> tuple[dict, ...]:
    return MIRRORS if model == QWEN3_KEYS[0] else build_mirrors(model)


def max_connections() -> int:
    """并发分片数：默认 16，`LCSAY_MODEL_CONNECTIONS` 可调，1 表示退回单连接。"""
    raw = (os.environ.get(CONNECTIONS_ENV) or "").strip()
    try:
        value = int(raw) if raw else MAX_CONNECTIONS
    except ValueError:
        value = MAX_CONNECTIONS
    return max(1, min(48, value))


_HEX64 = re.compile(r"(?:sha256:)?([0-9a-fA-F]{64})")


def ua_headers() -> dict:
    return {"User-Agent": f"LCSAY/{__version__} (+https://github.com/lco117/LCSAY)"}


def sha256_from_headers(headers) -> str:
    """从响应头里取 sha256：HF 与 hf-mirror 用 X-Linked-Etag / ETag 带 LFS 哈希。"""
    for name in ("X-Linked-Etag", "ETag", "x-linked-etag", "etag"):
        raw = (headers.get(name) or "").strip().strip('"').strip("W/").strip('"')
        match = _HEX64.fullmatch(raw or "")
        if match:
            return match.group(1).lower()
    return ""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def hash_check_disabled() -> bool:
    """`LCSAY_SKIP_MODEL_HASH=1` 才允许在拿不到官方哈希时继续（应急开关）。"""
    return (os.environ.get(SKIP_HASH_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


def expected_sha256(mirror: dict, opener, model: str = "0.6b") -> str:
    """官方哈希：优先用钉死的常量，其次问镜像要 ETag。拿不到返回空串。"""
    pinned = qwen3_model(model).sha256
    if pinned:
        return pinned.lower()
    try:
        request = urllib.request.Request(mirror["url"], method="HEAD", headers=ua_headers())
        with opener.open(request, timeout=20) as resp:
            return sha256_from_headers(resp.headers)
    except Exception as exc:                    # noqa: BLE001 - 拿不到就走“拒绝安装”
        log.info("取 %s 的校验和失败：%s", mirror["name"], exc)
        return ""


def _hf_hub_dirs() -> list[Path]:
    """HuggingFace 缓存可能在的几个地方：环境变量指定的、用户目录下默认的（两种取法都试）。"""
    out: list[Path] = []
    for raw in (os.environ.get("HUGGINGFACE_HUB_CACHE"),
                os.path.join(os.environ["HF_HOME"], "hub") if os.environ.get("HF_HOME") else "",
                os.path.join(os.environ["XDG_CACHE_HOME"], "huggingface", "hub")
                if os.environ.get("XDG_CACHE_HOME") else ""):
        if raw:
            out.append(Path(raw))
    homes = [Path.home()]
    if os.environ.get("USERPROFILE"):
        homes.append(Path(os.environ["USERPROFILE"]))
    for home in homes:
        out.append(home / ".cache" / "huggingface" / "hub")
    unique: list[Path] = []
    for path in out:
        if str(path).lower() not in {str(p).lower() for p in unique}:
            unique.append(path)
    return unique


def qwen3_path(model: str = "0.6b") -> Path | None:
    """找现成的 GGUF：数据目录 -> 项目 models/ -> HuggingFace 缓存。"""
    import glob

    spec = qwen3_model(model)
    target = qwen3_target(model)
    if target.is_file() and target.stat().st_size >= spec.min_valid:
        return target
    cached = "models--" + spec.repo.replace("/", "--")
    candidates = [
        Path.cwd() / "models" / spec.file,
        Path(__file__).resolve().parents[2] / "models" / spec.file,
        *(root / cached / "snapshots" / "*" / spec.file for root in _hf_hub_dirs()),
    ]
    for item in candidates:
        hits = (sorted(glob.glob(str(item))) if "*" in str(item)
                else ([str(item)] if item.is_file() else []))
        for hit in hits:
            path = Path(hit)
            try:
                if path.stat().st_size >= spec.min_valid:
                    return path
            except OSError:
                continue
    return None


def qwen3_target(model: str = "0.6b") -> Path:
    return model_home("asr", models_dir()) / qwen3_model(model).file


def model_status(backend: str | None = None, model: str = "0.6b") -> dict:
    """识别模型的状态。`backend="sensevoice"` 时看 SenseVoice，字段和 Qwen3-ASR 的一样。
    `model`：Qwen3-ASR 选的是哪个大小。"""
    if backend == "sensevoice":
        return _sensevoice_status()
    if backend in ONLINE_ASR:
        # 在线识别：没有要下载的东西，永远「在」
        return {"filename": backend, "path": backend, "present": True, "size": 0,
                "size_label": "—", "partial_bytes": 0, "mirrors": [], "connections": 0}
    spec = qwen3_model(model)
    found = qwen3_path(model)
    target = qwen3_target(model)
    part = target.with_suffix(target.suffix + ".part")
    return {
        "filename": spec.file,
        "path": str(found or target),
        "present": found is not None,
        "size": int(found.stat().st_size) if found else 0,
        "size_label": human_mb(found.stat().st_size) if found else human_mb(spec.size),
        "partial_bytes": int(part.stat().st_size) if part.is_file() else 0,
        "mirrors": [{"name": m["name"], "label": m["label"]} for m in mirrors_for(model)],
        "connections": max_connections(),
    }


def _sensevoice_status() -> dict:
    from . import sensevoice_models as svm

    st = svm.status()
    total = svm.TOTAL_BYTES
    part = svm.model_dir() / "model_quant.onnx.part"
    return {
        "filename": "SenseVoiceSmall-onnx",
        "path": st["dir"],
        "present": bool(st["installed"]),
        "size": total if st["installed"] else 0,
        "size_label": human_mb(total),
        "partial_bytes": int(part.stat().st_size) if part.is_file() else 0,
        "mirrors": [{"name": "modelscope", "label": "ModelScope 魔搭（国内 CDN，最快）"}],
        "connections": 1,
    }


@dataclass
class DownloadTask:
    """一次后台下载的状态。UI 直接读这些字段画进度条。"""

    mirror: str = ""
    model: str = "0.6b"           # 下的是哪个 Qwen3-ASR
    # idle | connecting | downloading | verifying | done | error | canceled
    phase: str = "idle"
    done_bytes: int = 0
    total_bytes: int = QWEN3_SIZE
    speed_bps: float = 0.0
    message: str = ""
    path: str = ""
    error: str = ""
    connections: int = 1
    started_at: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    # 同一次下载里排在模型前面的显卡加速库：进度要算进总量
    extra_done: int = 0
    extra_total: int = 0
    warning: str = ""

    @property
    def percent(self) -> float:
        total = self.total_bytes + self.extra_total
        if total <= 0:
            return 0.0
        return max(0.0, min(100.0, (self.done_bytes + self.extra_done) * 100.0 / total))

    def to_dict(self) -> dict:
        return {
            "mirror": self.mirror,
            "phase": self.phase,
            "percent": round(self.percent, 2),
            "done_bytes": self.done_bytes + self.extra_done,
            "total_bytes": self.total_bytes + self.extra_total,
            "done_label": human_mb(self.done_bytes + self.extra_done),
            "total_label": human_mb(self.total_bytes + self.extra_total),
            "warning": self.warning,
            "speed_bps": round(self.speed_bps),
            "speed_label": f"{self.speed_bps / 1024 / 1024:.2f} MB/s" if self.speed_bps else "",
            "message": self.message,
            "path": self.path,
            "error": self.error,
            "connections": self.connections,
        }


class DownloadCanceled(RuntimeError):
    """用户按了「中断」。三个下载器（ASR / 图像识别 / 本地翻译模型）共用这一个。

    刻意不是 OSError / URLError：本地翻译那条下载会按线路表重试，
    `except (URLError, OSError)` 会把「用户不要了」当成「这条线路坏了」，
    换条线路接着下 —— 按了中断就得真的停。
    """


#: 老名字：本模块内部一直在用它，保持内部调用点不动
_Canceled = DownloadCanceled


class _NoRange(RuntimeError):
    """镜像不认 Range（拿不到 206），只能退回单连接顺序下载。"""


def chunk_ranges(total: int | None = None, size: int | None = None) -> list[tuple[int, int]]:
    """把 [0, total) 切成闭区间分片列表。默认值运行时读常量，便于测试替换。"""
    total = QWEN3_SIZE if total is None else int(total)
    size = CHUNK_SIZE if size is None else int(size)
    if total <= 0 or size <= 0:
        return []
    count = (total + size - 1) // size
    return [(i * size, min((i + 1) * size, total) - 1) for i in range(count)]


class ModelDownloader:
    """可取消、可分镜像重试、可分片并发的下载器（单实例，UI 持有一个）。"""

    def __init__(self, on_progress=None) -> None:
        self.task = DownloadTask()
        self._on_progress = on_progress
        # RLock：`start()` 持锁时会调用 `running`，普通 Lock 会在这里自锁死
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()      # 断点记录一次只让一路写，不然几路写花了

    # ---------- 对外 ----------
    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self.task.thread and self.task.thread.is_alive())

    def snapshot(self) -> dict:
        return self.task.to_dict()

    def cancel(self) -> None:
        self.task.cancel.set()
        self.task.message = "正在取消…"

    def start(self, mirror: str | None = None, backend: str | None = None,
              model: str = "0.6b") -> dict:
        """后台开始下载缺的东西；已在跑就直接返回当前状态。

        `backend="vulkan"` 且显卡加速库还没有时先下它（走自己固定的镜像顺序），
        再下模型；模型已经在了就只补库。
        """
        with self._lock:
            if self.running:
                return self.task.to_dict()
            sensevoice = backend == "sensevoice"
            if sensevoice:
                from .sensevoice_models import TOTAL_BYTES as total
            else:
                total = qwen3_model(model).size
            task = DownloadTask(mirror=mirror or "", model=model, started_at=time.time(),
                                total_bytes=total,
                                connections=1 if sensevoice else max_connections())
            self.task = task
            task.thread = threading.Thread(
                target=self._run, args=(task, mirror, backend), name="model-download",
                daemon=True,
            )
            task.thread.start()
        return self.task.to_dict()

    # ---------- 内部 ----------
    def _emit(self) -> None:
        if self._on_progress is not None:
            try:
                self._on_progress(self.task.to_dict())
            except Exception:  # noqa: BLE001
                pass

    def _fetch_gpu_library(self, task: DownloadTask) -> None:
        from . import gpulib

        task.mirror = "pypi"
        task.phase = "connecting"
        task.message = tr("下载显卡加速库…")
        task.extra_total, task.total_bytes = gpulib.WHEEL_SIZE, task.total_bytes
        self._emit()
        last = {"at": 0.0, "bytes": 0}

        def progress(done: int, _total: int) -> None:
            now = time.time()
            task.phase = "downloading"
            task.extra_done = done
            elapsed = max(1e-3, now - (task.started_at or now))
            task.speed_bps = done / elapsed
            if now - last["at"] >= 0.2 or done >= gpulib.WHEEL_SIZE:
                last["at"] = now
                self._emit()

        gpulib.download(progress=progress, cancel=task.cancel)
        task.extra_done = task.extra_total

    def _run_sensevoice(self, task: DownloadTask) -> None:
        """SenseVoice：三个小文件按顺序下（魔搭官方仓优先），进度写进同一个任务对象。"""
        from . import sensevoice_models as svm

        task.mirror = "modelscope"
        task.phase = "connecting"
        task.message = tr("连接 ModelScope…")
        self._emit()
        last = {"at": 0.0}

        def progress(done: int, _total: int) -> None:
            now = time.time()
            task.phase = "downloading"
            task.done_bytes = done
            task.speed_bps = done / max(1e-3, now - (task.started_at or now))
            if now - last["at"] >= 0.2 or done >= task.total_bytes:
                last["at"] = now
                self._emit()

        try:
            svm.download(progress=progress, cancel=task.cancel)
        except _Canceled:
            task.phase = "canceled"
            task.message = "已取消（下次会从断点继续）"
        except Exception as exc:  # noqa: BLE001
            log.warning("SenseVoice 模型下载失败：%s", exc)
            task.phase = "error"
            task.error = str(exc)
            task.message = "下载失败"
        else:
            task.phase = "done"
            task.done_bytes = task.total_bytes
            task.path = str(svm.model_dir())
            task.message = tr("已下载 {size}", size=human_mb(task.total_bytes))
        self._emit()

    def _run(self, task: DownloadTask, mirror: str | None, backend: str | None = None) -> None:
        if backend == "sensevoice":
            self._run_sensevoice(task)
            return
        if backend:
            from . import gpulib

            if gpulib.needed(backend):
                model_missing = qwen3_path(task.model) is None
                if not model_missing:
                    task.total_bytes = 0
                try:
                    self._fetch_gpu_library(task)
                except _Canceled:
                    task.phase = "canceled"
                    task.message = "已取消（下次会从断点继续）"
                    self._emit()
                    return
                except Exception as exc:  # noqa: BLE001
                    log.warning("显卡加速库下载失败：%s", exc)
                    task.extra_total = task.extra_done = 0
                    task.warning = tr("显卡加速库下载失败：{err}", err=exc)
                    if not model_missing:
                        task.phase = "error"
                        task.error = task.warning
                        task.message = "下载失败"
                        self._emit()
                        return
                else:
                    if not model_missing:
                        task.phase = "done"
                        task.message = tr("已下载 {size}", size=human_mb(task.extra_total))
                        self._emit()
                        return
        mirrors = list(mirrors_for(task.model)) or list(_mirror_common(task.model))
        order = [m for m in mirrors if not mirror or m["name"] == mirror] or mirrors
        if mirror:
            order += [m for m in mirrors if m["name"] != mirror]
        try:
            require_model_home("asr")
        except OSError as exc:
            task.phase, task.error, task.message = "error", str(exc), "下载失败"
            self._emit()
            return
        target = qwen3_target(task.model)
        part = target.with_suffix(target.suffix + ".part")
        errors: list[str] = []
        for item in order:
            if task.cancel.is_set():
                break
            try:
                self._fetch(item, part, target, task)
                task.phase = "done"
                task.path = str(target)
                task.message = tr("已下载 {size}", size=human_mb(target.stat().st_size))
                self._emit()
                return
            except _Canceled:
                task.phase = "canceled"
                task.message = "已取消（下次会从断点继续）"
                self._emit()
                return
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{item['name']}: {exc}")
                log.warning("镜像 %s 下载失败：%s", item["name"], exc)
                task.message = tr("{source} 失败，换下一个源", source=tr(item["label"]))
                task.speed_bps = 0.0
                self._emit()
        task.phase = "error"
        task.error = "；".join(errors) or "所有镜像都不可用"
        task.message = "下载失败"
        self._emit()

    # ---------- 分片断点记录 ----------
    @staticmethod
    def _sidecar(part: Path) -> Path:
        return part.with_name(part.name + ".json")

    def _reset_part(self, part: Path) -> None:
        for path in (part, self._sidecar(part)):
            try:
                path.unlink()
            except OSError:
                pass

    def _load_done(self, side: Path, total: int, count: int) -> set[int]:
        try:
            data = json.loads(side.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            return set()
        if int(data.get("total") or 0) != int(total) or int(data.get("chunk") or 0) != CHUNK_SIZE:
            return set()
        done = {int(i) for i in (data.get("done") or []) if isinstance(i, (int, float))}
        return {i for i in done if 0 <= i < count}

    def _save_done(self, side: Path, total: int, count: int, done) -> None:
        tmp = side.with_name(side.name + ".tmp")
        try:
            tmp.write_text(json.dumps({
                "total": total, "chunk": CHUNK_SIZE, "chunks": count, "done": sorted(done),
            }), "utf-8")
            os.replace(tmp, side)
        except OSError as exc:
            log.debug("写断点记录失败：%s", exc)

    # ---------- 下载 ----------
    # ---------- 地址解析 ----------
    def _resolve_url(self, mirror: dict, opener) -> str:
        """跟随一次 302，返回最终文件地址；失败就用原地址。"""
        headers = ua_headers()
        headers["Range"] = "bytes=0-0"
        try:
            request = urllib.request.Request(mirror["url"], headers=headers)
            with opener.open(request, timeout=25) as resp:
                final = (resp.geturl() or "").strip()
                try:
                    resp.read(1)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:            # noqa: BLE001 - 解析不到就用原地址
            log.info("解析 %s 的最终地址失败：%s", mirror["name"], exc)
            return mirror["url"]
        if final and final != mirror["url"]:
            log.info("%s 最终地址：%s", mirror["name"], final.split("?")[0])
            return final
        return mirror["url"]

    def _fetch(self, mirror: dict, part: Path, target: Path, task: DownloadTask) -> None:
        """一个镜像的完整下载：并发分片优先，不支持 Range 就退回单连接。"""
        task.mirror = mirror["name"]
        task.phase = "connecting"
        task.message = tr("连接 {source}（解析下载地址）…", source=tr(mirror["label"]))
        task.speed_bps = 0.0
        self._emit()

        target.parent.mkdir(parents=True, exist_ok=True)
        opener = urllib.request.build_opener()
        if not mirror.get("use_proxy", True):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        # 先定标准：官方 sha256（钉值优先，其次镜像 ETag）。拿不到就不装。
        spec = qwen3_model(task.model)
        expected = expected_sha256(mirror, opener, task.model)
        if not expected and not hash_check_disabled():
            raise RuntimeError(
                f"拿不到 {mirror['label']} 的官方校验和，拒绝安装未校验的模型"
                f"（应急可设 {SKIP_HASH_ENV}=1 跳过）")

        conns = max_connections()
        task.connections = conns
        # 先把 302 解析一次：hf-mirror 会跳到 Xet CAS / CDN，每片都跳一次要多花
        # 一次 TLS + 签名往返，实测吞吐掉一半（1.6 MB/s vs 3.0 MB/s）。
        direct = mirror
        if conns > 1:
            final_url = self._resolve_url(mirror, opener)
            if final_url != mirror["url"]:
                direct = {**mirror, "url": final_url}
        if conns > 1:
            try:
                self._fetch_parallel(direct, opener, part, task, conns)
            except _NoRange:
                log.info("镜像 %s 不支持 Range，退回单连接下载", mirror["name"])
                self._reset_part(part)
                task.message = tr("{source} 不支持分片，改用单连接…", source=tr(mirror["label"]))
                self._emit()
                self._fetch_stream(direct, opener, part, task)
        else:
            self._fetch_stream(direct, opener, part, task)

        size = part.stat().st_size if part.is_file() else 0
        if size < spec.min_valid:
            raise RuntimeError(f"下载不完整（{human_mb(size)} / {human_mb(spec.size)}）")

        if expected:
            task.phase = "verifying"
            task.message = "校验模型文件…"
            self._emit()
            actual = sha256_of(part)
            if actual != expected:
                self._reset_part(part)
                raise RuntimeError(
                    f"模型校验和不匹配（期望 {expected[:12]}…，实际 {actual[:12]}…），已删除")
            log.info("模型校验通过：%s", actual[:16])
        else:
            log.warning("按 %s=1 跳过了模型哈希校验", SKIP_HASH_ENV)

        os.replace(part, target)
        try:
            self._sidecar(part).unlink()
        except OSError:
            pass
        log.info("模型已就绪：%s（%s）", target, human_mb(size))

    def _fetch_stream(self, mirror: dict, opener, part: Path, task: DownloadTask) -> None:
        """单连接顺序下载：兜底路径，也用于续传不支持 Range 的源。"""
        have = part.stat().st_size if part.is_file() else 0
        headers = ua_headers()
        if have:
            headers["Range"] = f"bytes={have}-"
            task.message = tr("从 {size} 处续传…", size=human_mb(have))
            self._emit()

        request = urllib.request.Request(mirror["url"], headers=headers)
        started = time.time()
        base_done = have
        size = qwen3_model(task.model).size
        task.phase = "downloading"
        task.total_bytes = max(size, have)
        task.done_bytes = have
        self._emit()
        try:
            with opener.open(request, timeout=30) as resp:
                status = getattr(resp, "status", 200)
                length = int(resp.headers.get("Content-Length") or 0)
                if have and status != 206:
                    have = 0
                    base_done = 0
                total = (length + have) if length else size
                task.total_bytes = max(total, have)
                task.done_bytes = have
                self._emit()
                mode = "ab" if have else "wb"
                with open(part, mode) as fh:
                    while True:
                        if task.cancel.is_set():
                            raise _Canceled()
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        fh.write(chunk)
                        have += len(chunk)
                        task.done_bytes = have
                        elapsed = max(1e-3, time.time() - started)
                        task.speed_bps = (have - base_done) / elapsed
                        self._emit()
        except urllib.error.HTTPError as exc:
            if exc.code in (416,):        # 断点已经超过文件长度：删掉重来
                self._reset_part(part)
            raise

    def _fetch_parallel(self, mirror: dict, opener, part: Path, task: DownloadTask,
                        conns: int) -> None:
        """按 CHUNK_SIZE 分片、conns 路并发下载到同一个 `.part` 文件。"""
        total = qwen3_model(task.model).size
        ranges = chunk_ranges(total)
        count = len(ranges)
        side = self._sidecar(part)

        task.phase = "downloading"
        task.total_bytes = total
        task.message = tr("准备 {n} 个分片（{size}）…", n=count, size=human_mb(total))
        task.speed_bps = 0.0
        self._emit()

        # 建个空文件就够，**不预分配** 811 MiB：Windows 上 `truncate` 是同步零填充
        # （Defender 还要把整份扫一遍），实测能卡十几秒到一分钟 —— 这段时间既没有
        # 字节进来也没有事件，界面上就是「一直没进度」。分片本来就按 offset 写，
        # 文件随下载长起来，续传靠 .part.json 里的分片记录，不看文件长度。
        done = self._load_done(side, total, count) if part.is_file() else set()
        if not part.is_file():
            part.parent.mkdir(parents=True, exist_ok=True)
            part.touch()

        pending = [i for i in range(count) if i not in done]
        task.done_bytes = sum(ranges[i][1] - ranges[i][0] + 1 for i in done)
        if done:
            task.message = tr("续传：已完成 {done}/{n} 片，剩 {left} 片", done=len(done), n=count,
                              left=len(pending))
        else:
            task.message = tr("{n} 路并发下载（每片 {size} MiB）", n=conns,
                              size=CHUNK_SIZE // 1024 // 1024)
        self._emit()
        if not pending:
            return

        lock = threading.Lock()
        written: dict[int, int] = {i: ranges[i][1] - ranges[i][0] + 1 for i in done}
        base = task.done_bytes
        started = time.time()
        cursor = {"next": 0}
        fatal: list[BaseException] = []

        def worker() -> None:
            while True:
                if task.cancel.is_set():
                    return
                with lock:
                    if cursor["next"] >= len(pending):
                        return
                    idx = pending[cursor["next"]]
                    cursor["next"] += 1
                start, end = ranges[idx]
                try:
                    self._fetch_chunk(mirror, opener, part, side, idx, start, end,
                                      total, count, task, written, done, lock, base, started)
                except (_Canceled, _NoRange) as exc:
                    if isinstance(exc, _NoRange):
                        with lock:
                            fatal.append(exc)
                    return
                except Exception as exc:      # noqa: BLE001 - 汇总后统一报
                    with lock:
                        fatal.append(exc)
                    return

        threads = [
            threading.Thread(target=worker, name=f"model-chunk-{i}", daemon=True)
            for i in range(min(conns, len(pending)))
        ]
        for item in threads:
            item.start()
        for item in threads:
            while item.is_alive():
                item.join(0.2)

        if task.cancel.is_set():
            self._save_done(side, total, count, done)
            raise _Canceled()
        if fatal:
            self._save_done(side, total, count, done)
            raise fatal[0]
        if len(done) < count:
            self._save_done(side, total, count, done)
            raise RuntimeError(f"分片没下全（{len(done)}/{count}）")

    def _fetch_chunk(self, mirror: dict, opener, part: Path, side: Path, idx: int,
                     start: int, end: int, total: int, count: int, task: DownloadTask,
                     written: dict, done: set, lock: threading.Lock,
                     base: int, started: float) -> None:
        """下一片：Range 闭区间，失败重试；写成功才在断点记录里标记完成。"""
        want = end - start + 1
        headers = ua_headers()
        headers["Range"] = f"bytes={start}-{end}"
        last_error: Exception | None = None
        for attempt in range(CHUNK_RETRIES):
            if task.cancel.is_set():
                raise _Canceled()
            got = 0
            try:
                request = urllib.request.Request(mirror["url"], headers=headers)
                with opener.open(request, timeout=30) as resp:
                    status = getattr(resp, "status", 200)
                    if status != 206:
                        raise _NoRange(f"Range 请求返回 {status}")
                    with open(part, "r+b") as fh:
                        fh.seek(start)
                        while got < want:
                            if task.cancel.is_set():
                                raise _Canceled()
                            block = resp.read(min(1 << 20, want - got))
                            if not block:
                                break
                            fh.write(block)
                            got += len(block)
                            with lock:
                                written[idx] = got
                                task.done_bytes = sum(written.values())
                                elapsed = max(1e-3, time.time() - started)
                                task.speed_bps = max(0.0, task.done_bytes - base) / elapsed
                            self._emit()
            except (_Canceled, _NoRange):
                raise
            except Exception as exc:          # noqa: BLE001 - 分片重试
                last_error = exc
                with lock:
                    written[idx] = 0
                if attempt + 1 < CHUNK_RETRIES:
                    time.sleep(0.5 * (attempt + 1))
                continue
            if got == want:
                with lock:
                    written[idx] = want
                    done.add(idx)
                    task.done_bytes = sum(written.values())
                with self._save_lock:
                    with lock:
                        snapshot = set(done)
                    self._save_done(side, total, count, snapshot)
                return
            last_error = RuntimeError(f"只收到 {got}/{want} 字节")
            time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"分片 {idx} 失败：{last_error}")
