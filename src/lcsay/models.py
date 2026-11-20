"""模型文件：定位、断点续传下载。

ASR 模型不随程序分发（Q8_0 约 811 MiB），首次运行时下载到
`数据目录/models/Qwen3-ASR-0.6B-Q8_0.gguf`。VAD 的 ONNX 只有 1.7 MiB，
直接内置在包里（`assets/silero_vad_v4.onnx`），所以离线也能先跑起来。

下载策略：
- 多个镜像按顺序试（hf-mirror 国内直连，huggingface 走系统代理）。
- 支持 Range 断点续传：先写 `.part`，校验字节数后再原子改名。
- 进度回调给 UI，下载在后台线程里跑，可取消。
"""

from __future__ import annotations

import hashlib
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
from .paths import human_mb, models_dir

log = logging.getLogger("models")

QWEN3_REPO = "handy-computer/Qwen3-ASR-0.6B-gguf"
QWEN3_FILE = "Qwen3-ASR-0.6B-Q8_0.gguf"
QWEN3_SIZE = 850_423_456          # 字节数，用作完整性校验
QWEN3_MIN_VALID = 800_000_000     # 小于这个数一定不完整
# 官方 sha256（HuggingFace LFS oid，来自 /api/models 的 lfs.oid）。
# 体积对得上、内容被换掉的 gguf 会被加载成任意模型，所以这层必须有。
QWEN3_SHA256 = "f081b2d5e23bd669d92cc331d722a8a0681943b8e6f34b48996fd5c319b5acd8"
SKIP_HASH_ENV = "LCSAY_SKIP_MODEL_HASH"

MIRRORS: tuple[dict, ...] = (
    {
        "name": "hf-mirror",
        "label": "HF 镜像（国内直连）",
        "url": f"https://hf-mirror.com/{QWEN3_REPO}/resolve/main/{QWEN3_FILE}",
        "use_proxy": False,
    },
    {
        "name": "huggingface",
        "label": "Hugging Face（走系统代理）",
        "url": f"https://huggingface.co/{QWEN3_REPO}/resolve/main/{QWEN3_FILE}",
        "use_proxy": True,
    },
)


_HEX64 = re.compile(r"(?:sha256:)?([0-9a-fA-F]{64})")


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


def expected_sha256(mirror: dict, opener) -> str:
    """官方哈希：优先用钉死的常量，其次问镜像要 ETag。拿不到返回空串。"""
    if QWEN3_SHA256:
        return QWEN3_SHA256.lower()
    headers = {"User-Agent": f"LCSAY/{__version__} (+https://github.com/lco117/LCSAY)"}
    try:
        request = urllib.request.Request(mirror["url"], method="HEAD", headers=headers)
        with opener.open(request, timeout=20) as resp:
            return sha256_from_headers(resp.headers)
    except Exception as exc:                    # noqa: BLE001 - 拿不到就走“拒绝安装”
        log.info("取 %s 的校验和失败：%s", mirror["name"], exc)
        return ""


def qwen3_path() -> Path | None:
    """找现成的 GGUF：数据目录 → 项目 models/ → HuggingFace 缓存。"""
    import glob

    target = models_dir() / QWEN3_FILE
    if target.is_file() and target.stat().st_size >= QWEN3_MIN_VALID:
        return target
    candidates = [
        Path.cwd() / "models" / QWEN3_FILE,
        Path(__file__).resolve().parents[2] / "models" / QWEN3_FILE,
        Path.home() / ".cache" / "huggingface" / "hub"
        / "models--handy-computer--Qwen3-ASR-0.6B-gguf" / "snapshots" / "*" / QWEN3_FILE,
    ]
    for item in candidates:
        hits = sorted(glob.glob(str(item))) if "*" in str(item) else ([str(item)] if item.is_file() else [])
        for hit in hits:
            path = Path(hit)
            try:
                if path.stat().st_size >= QWEN3_MIN_VALID:
                    return path
            except OSError:
                continue
    return None


def qwen3_target() -> Path:
    return models_dir() / QWEN3_FILE


def model_status() -> dict:
    found = qwen3_path()
    target = qwen3_target()
    part = target.with_suffix(target.suffix + ".part")
    return {
        "filename": QWEN3_FILE,
        "path": str(found or target),
        "present": found is not None,
        "size": int(found.stat().st_size) if found else 0,
        "size_label": human_mb(found.stat().st_size) if found else human_mb(QWEN3_SIZE),
        "partial_bytes": int(part.stat().st_size) if part.is_file() else 0,
        "mirrors": [{"name": m["name"], "label": m["label"]} for m in MIRRORS],
    }


@dataclass
class DownloadTask:
    """一次后台下载的状态。UI 直接读这些字段画进度条。"""

    mirror: str = ""
    phase: str = "idle"          # idle | connecting | downloading | verifying | done | error | canceled
    done_bytes: int = 0
    total_bytes: int = QWEN3_SIZE
    speed_bps: float = 0.0
    message: str = ""
    path: str = ""
    error: str = ""
    started_at: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    @property
    def percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return max(0.0, min(100.0, self.done_bytes * 100.0 / self.total_bytes))

    def to_dict(self) -> dict:
        return {
            "mirror": self.mirror,
            "phase": self.phase,
            "percent": round(self.percent, 2),
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "done_label": human_mb(self.done_bytes),
            "total_label": human_mb(self.total_bytes),
            "speed_bps": round(self.speed_bps),
            "speed_label": f"{self.speed_bps / 1024 / 1024:.2f} MB/s" if self.speed_bps else "",
            "message": self.message,
            "path": self.path,
            "error": self.error,
        }


class ModelDownloader:
    """可取消、可分镜像重试的下载器（单实例，UI 持有一个）。"""

    def __init__(self, on_progress=None) -> None:
        self.task = DownloadTask()
        self._on_progress = on_progress
        # RLock：`start()` 持锁时会调用 `running`，普通 Lock 会在这里自锁死
        self._lock = threading.RLock()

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

    def start(self, mirror: str | None = None) -> dict:
        """后台开始下载；已在跑就直接返回当前状态。"""
        with self._lock:
            if self.running:
                return self.task.to_dict()
            task = DownloadTask(mirror=mirror or "", started_at=time.time(),
                                total_bytes=QWEN3_SIZE)
            self.task = task
            task.thread = threading.Thread(
                target=self._run, args=(task, mirror), name="model-download", daemon=True
            )
            task.thread.start()
        return self.task.to_dict()

    # ---------- 内部 ----------
    def _emit(self) -> None:
        if self._on_progress is not None:
            try:
                self._on_progress(self.task.to_dict())
            except Exception:
                pass

    def _run(self, task: DownloadTask, mirror: str | None) -> None:
        order = [m for m in MIRRORS if not mirror or m["name"] == mirror] or list(MIRRORS)
        if mirror:
            order += [m for m in MIRRORS if m["name"] != mirror]
        target = qwen3_target()
        part = target.with_suffix(target.suffix + ".part")
        errors: list[str] = []
        for item in order:
            if task.cancel.is_set():
                break
            try:
                self._fetch(item, part, target, task)
                task.phase = "done"
                task.path = str(target)
                task.message = f"已下载 {human_mb(target.stat().st_size)}"
                self._emit()
                return
            except _Canceled:
                task.phase = "canceled"
                task.message = "已取消（下次会从断点继续）"
                self._emit()
                return
            except Exception as exc:
                errors.append(f"{item['name']}: {exc}")
                log.warning("镜像 %s 下载失败：%s", item["name"], exc)
                task.message = f"{item['label']} 失败，换下一个源"
                self._emit()
        task.phase = "error"
        task.error = "；".join(errors) or "所有镜像都不可用"
        task.message = "下载失败"
        self._emit()

    def _fetch(self, mirror: dict, part: Path, target: Path, task: DownloadTask) -> None:
        task.mirror = mirror["name"]
        task.phase = "connecting"
        task.message = f"连接 {mirror['label']}…"
        self._emit()

        target.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.is_file() else 0
        headers = {"User-Agent": f"LCSAY/{__version__} (+https://github.com/lco117/LCSAY)"}
        if have:
            headers["Range"] = f"bytes={have}-"
            task.message = f"从 {human_mb(have)} 处续传…"
            self._emit()

        request = urllib.request.Request(mirror["url"], headers=headers)
        opener = urllib.request.build_opener()
        if not mirror.get("use_proxy", True):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        # 先定标准：官方 sha256（钉值优先，其次镜像 ETag）。拿不到就不装。
        expected = expected_sha256(mirror, opener)
        if not expected and not hash_check_disabled():
            raise RuntimeError(
                f"拿不到 {mirror['label']} 的官方校验和，拒绝安装未校验的模型"
                f"（应急可设 {SKIP_HASH_ENV}=1 跳过）")

        started = time.time()
        base_done = have
        try:
            with opener.open(request, timeout=30) as resp:
                status = getattr(resp, "status", 200)
                length = int(resp.headers.get("Content-Length") or 0)
                if have and status != 206:
                    # 服务端不认 Range：从头写
                    have = 0
                    base_done = 0
                total = (length + have) if length else QWEN3_SIZE
                task.total_bytes = max(total, have)
                task.done_bytes = have
                task.phase = "downloading"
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
                try:
                    part.unlink()
                except OSError:
                    pass
            raise

        size = part.stat().st_size if part.is_file() else 0
        if size < QWEN3_MIN_VALID:
            raise RuntimeError(f"下载不完整（{human_mb(size)} / {human_mb(QWEN3_SIZE)}）")

        if expected:
            task.phase = "verifying"
            task.message = "校验模型文件…"
            self._emit()
            actual = sha256_of(part)
            if actual != expected:
                try:
                    part.unlink()
                except OSError:
                    pass
                raise RuntimeError(
                    f"模型校验和不匹配（期望 {expected[:12]}…，实际 {actual[:12]}…），已删除")
            log.info("模型校验通过：%s", actual[:16])
        else:
            log.warning("按 %s=1 跳过了模型哈希校验", SKIP_HASH_ENV)

        os.replace(part, target)
        log.info("模型已就绪：%s（%s）", target, human_mb(size))


class _Canceled(RuntimeError):
    pass
