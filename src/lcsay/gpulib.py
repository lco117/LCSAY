"""显卡加速库（ggml-vulkan.dll）：按需下载，不随发行包带。

这个 DLL 解开 43 MB，只有选 vulkan 后端时用得到。它就在 PyPI 的
`transcribe-cpp-native` 轮子里，所以直接从 PyPI 镜像取那一个文件，轮子与 DLL
都钉死大小和 sha256。

加载方式：`transcribe_cpp` 在**首次 import 时**从原生库所在目录一次性注册后端。
所以在数据目录拼一个完整的运行目录（内置原生库 + 下载的 vulkan 库），import 之前
用 `TRANSCRIBE_LIBRARY` 指过去。不写安装目录，安装版、zip 版、单文件版都一样。
本次运行已经 import 过的话，由 `activate()` 就地重新注册一次后端，不用重启。

源码运行（pip 装的轮子自带 vulkan 库）时这里什么都不做。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import sys
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

from .downloader import download_file
from .models import DownloadCanceled, sha256_of
from .paths import data_dir, exe_dir, is_frozen

log = logging.getLogger("gpulib")

#: 必须与依赖锁里的 transcribe-cpp-native 版本一致（有测试守着）
TRANSCRIBE_VERSION = "0.6.0"
WHEEL = f"transcribe_cpp_native-{TRANSCRIBE_VERSION}-py3-none-win_amd64.whl"
WHEEL_PATH = ("packages/c1/f5/ec28c26e2b922bf108620beff7526b222820f6ed9608ab3216de38f7cb8f/"
              + WHEEL)
WHEEL_SIZE = 18_283_895
WHEEL_SHA256 = "962831b15077339d2b2fbf3a70d8ade163e67941577f5ffbee3797e5a7d20d4f"
DLL = "ggml-vulkan.dll"
DLL_MEMBER = f"transcribe_cpp_native/_native/{DLL}"
DLL_SIZE = 43_355_648
DLL_SHA256 = "fa8b8b13655cca70476c1792ad749aee3e2a60d2b376dea1c9979b2beeeefca2"

#: 按这个顺序试，前一个失败才试下一个；官方源**永远排最后**
MIRRORS: tuple[str, ...] = (
    "https://pypi.tuna.tsinghua.edu.cn",
    "https://mirrors.aliyun.com/pypi",
    "https://mirrors.cloud.tencent.com/pypi",
    "https://mirrors.ustc.edu.cn/pypi/web",
    "https://files.pythonhosted.org",
)

ENV_LIBRARY = "TRANSCRIBE_LIBRARY"
#: 记下「这个 TRANSCRIBE_LIBRARY 是本程序设的」：重启 / 更新出来的子进程会继承环境变量，
#: 旧版本的运行目录不能被新版本沿用
ENV_OURS = "LCSAY_TRANSCRIBE_RUNTIME"

#: 1.1.x 装过、本版不再带的文件（相对 `_internal`）。旧更新器只覆盖不删除
OBSOLETE = (
    "onnxruntime/capi/onnxruntime.dll",
    "lcsay/assets/fonts",
    "openai", "pydantic", "pydantic_core", "jiter", "pygments",
)

_hash_cache: dict[tuple[str, int, int], bool] = {}
_lock = threading.Lock()


def urls() -> list[str]:
    return [f"{base}/{WHEEL_PATH}" for base in MIRRORS]


def runtime_dir() -> Path:
    return data_dir() / "runtime" / f"transcribe-{TRANSCRIBE_VERSION}"


def bundled_dir() -> Path | None:
    """程序自带的原生库目录（不 import 任何原生代码）。"""
    try:
        spec = importlib.util.find_spec("transcribe_cpp_native")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent / "_native"


def _verified(path: Path) -> bool:
    """文件是不是钉死的那一份。同一份文件只算一次哈希。"""
    try:
        stat = path.stat()
    except OSError:
        return False
    if stat.st_size != DLL_SIZE:
        return False
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _hash_cache:
        try:
            _hash_cache[key] = sha256_of(path) == DLL_SHA256
        except OSError:
            return False
    return _hash_cache[key]


def _user_override() -> bool:
    """用户自己指定了原生库：不插手。"""
    value = os.environ.get(ENV_LIBRARY) or ""
    return bool(value) and value != os.environ.get(ENV_OURS)


def _bundled_has_dll() -> bool:
    src = bundled_dir()
    return src is not None and (src / DLL).is_file()


def installed() -> bool:
    """显卡加速库在不在手上（不代表本进程已经能用，见 `restart_required`）。"""
    return _user_override() or _bundled_has_dll() or _verified(runtime_dir() / DLL)


def needed(backend: str) -> bool:
    return backend == "vulkan" and not installed()


def restart_required() -> bool:
    """库已经下好了，但本进程早先是在没有它的情况下加载的原生运行时。"""
    if "transcribe_cpp" not in sys.modules or _user_override() or _bundled_has_dll():
        return False
    return installed() and not os.environ.get(ENV_OURS)


def effective_backend(requested: str) -> tuple[str, str]:
    """(本次实际能用的后端, 原因)。原因：'' / 'missing' / 'restart'。"""
    if requested != "vulkan":
        return requested, ""
    if not installed():
        return "cpu", "missing"
    if restart_required():
        return "cpu", "restart"
    return requested, ""


def prepare() -> None:
    """在首次 `import transcribe_cpp` **之前**调用。"""
    with _lock:
        if "transcribe_cpp" in sys.modules or _user_override():
            return
        os.environ.pop(ENV_OURS, None)
        os.environ.pop(ENV_LIBRARY, None)
        src = bundled_dir()
        if src is None or _bundled_has_dll() or not _verified(runtime_dir() / DLL):
            return
        try:
            library = _mirror_native(src, runtime_dir())
        except OSError as exc:
            log.warning("拼不出显卡运行目录，本次只用内置原生库：%s", exc)
            return
        os.environ[ENV_LIBRARY] = os.environ[ENV_OURS] = str(library)
        log.info("原生运行时：%s", library.parent)


def activate() -> bool:
    """显卡加速库刚下好：让当前进程立刻用上 vulkan，不用重启。

    `transcribe_cpp` 只在首次 import 那一刻按原生库目录注册一次后端；这里把内置原生库和
    刚下好的显卡库凑成运行目录，再调一次它的注册入口。返回 True = 本进程现在能用 vulkan。
    注册要几秒（读 DLL、枚举显卡），放在工作线程里调，别卡界面。
    """
    with _lock:
        if _user_override() or _bundled_has_dll():
            return True
        if not _verified(runtime_dir() / DLL):
            return False
        src = bundled_dir()
        if src is None:
            return False
        try:
            library = _mirror_native(src, runtime_dir())
        except OSError as exc:
            log.warning("拼不出显卡运行目录，本次只用内置原生库：%s", exc)
            return False
        mod = sys.modules.get("transcribe_cpp")
        if mod is not None:
            try:
                status = mod._lib.transcribe_init_backends(os.fspath(runtime_dir()).encode("utf-8"))
                if status != 0 or not mod.backend_available("vulkan"):
                    log.warning("显卡加速库就地注册没成功（status=%s）", status)
                    return False
            except Exception as exc:  # noqa: BLE001
                log.warning("显卡加速库就地注册失败：%s", exc)
                return False
        os.environ[ENV_LIBRARY] = os.environ[ENV_OURS] = str(library)
        return True


def _mirror_native(src: Path, dst: Path) -> Path:
    """把内置原生库补齐到运行目录（变了才复制），返回主库路径。"""
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if not item.is_file():
            continue
        target = dst / item.name
        have = target.stat() if target.is_file() else None
        want = item.stat()
        if have is None or (have.st_size, int(have.st_mtime)) != (want.st_size, int(want.st_mtime)):
            shutil.copy2(item, target)
    return dst / "transcribe.dll"


def download(progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None, timeout: float = 30.0) -> Path:
    """下载轮子、取出 DLL、两层都验哈希。失败抛异常，不留半成品。"""
    target = runtime_dir() / DLL
    if _verified(target):
        return target
    wheel = data_dir() / "runtime" / "download" / WHEEL
    wheel.parent.mkdir(parents=True, exist_ok=True)
    download_file(urls(), wheel, size=WHEEL_SIZE, sha256=WHEEL_SHA256,
                  progress=progress, cancel=cancel, timeout=timeout)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(wheel) as archive:
            if archive.getinfo(DLL_MEMBER).file_size != DLL_SIZE:
                raise OSError(f"轮子里的 {DLL} 大小不对")
            with archive.open(DLL_MEMBER) as source, open(part, "wb") as handle:
                while block := source.read(1 << 20):
                    if cancel is not None and cancel.is_set():
                        raise DownloadCanceled(f"已中断：{DLL}")
                    handle.write(block)
        if sha256_of(part) != DLL_SHA256:
            raise OSError(f"{DLL} 的 sha256 不符")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    wheel.unlink(missing_ok=True)
    return target


def cleanup_install() -> None:
    """覆盖升级后清掉旧版本留在安装目录里的文件；旧的 vulkan 库能用就搬去运行目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if not is_frozen() or not meipass:
        return
    internal = Path(meipass)
    if internal.resolve() != (exe_dir() / "_internal").resolve():
        return                              # 单文件版：临时解压目录，没有残留可言
    old = internal / "transcribe_cpp_native" / "_native" / DLL
    if old.is_file():
        try:
            keep = runtime_dir() / DLL
            if _verified(old) and not _verified(keep):
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(old, keep)
            old.unlink()
        except OSError as exc:
            log.info("旧的显卡库没清掉：%s", exc)
    leftovers = [internal / name for name in OBSOLETE]
    for pattern in ("openai-*.dist-info", "pydantic*.dist-info", "jiter-*.dist-info"):
        leftovers.extend(internal.glob(pattern))
    # transcribe-cpp 从 0.4.2 升到 0.6.0 时，覆盖升级没删旧版的 dist-info；两份并着放，
    # importlib.metadata 先读到旧的 0.4.2，和新的原生库对不上，加载模型直接报版本不符
    for name in ("transcribe_cpp", "transcribe_cpp_native"):
        current = f"{name}-{TRANSCRIBE_VERSION}.dist-info"
        leftovers.extend(p for p in internal.glob(f"{name}-*.dist-info") if p.name != current)
    for path in leftovers:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.is_file():
                path.unlink()
        except OSError as exc:
            log.info("旧文件没清掉 %s：%s", path, exc)
