"""本地推理服务（llama-server）的托管。

为什么是子进程而不是进程内推理：
`llama-cpp-python` 在 Python 3.13 上没有预编译包，安装要现场 MSVC 编译（实测超时），
而对普通用户来说"装不上"就等于"这个功能不存在"。llama.cpp 官方的 Windows 发布包是
现成的 exe，我们只负责下载、启动、探活、清理，翻译客户端本身不用改一行 ——
`translator.py` 本来就是 OpenAI 兼容客户端，把 base_url 指向 127.0.0.1 即可。

启动参数的关键取舍：
- `-ngl 99`：把能放的层全放显卡。放不下时 llama.cpp 自己会退，不会崩。
- `-c 2048`：逐句翻译的输入只有一句待译句，再长纯属浪费显存。
- `-b 512 -ub 512`：批大小固定，避免长句触发重分配。
- `--no-webui`：不启前端页面，省内存也少一个端口暴露面。
- **不加 `-fa`**：flash attention 在部分旧驱动上会崩，而 2B 模型的收益很小。
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .i18n import tr

log = logging.getLogger("local_engine")

READY_TIMEOUT = 90.0            # 首次加载 1.3 GB 模型 + 编译着色器，给足时间
POLL_INTERVAL = 0.35


class LocalEngine:
    """一个 llama-server 子进程。同一个进程里只该有一个实例。"""

    def __init__(self, exe: Path | str, gguf: Path | str, port: int = 8123,
                 ctx: int = 2048, ngl: int = 99, threads: int | None = None) -> None:
        self.exe = str(exe)
        self.gguf = str(gguf)
        self.port = int(port)
        self.ctx = int(ctx)
        self.ngl = int(ngl)
        self.threads = int(threads or max(4, (os.cpu_count() or 8) - 2))
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.last_error = ""
        self.started_at = 0.0
        self.ready_seconds = 0.0

    # ---------- 状态 ----------
    @property
    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def status(self) -> dict:
        proc = self._proc
        return {
            "running": self.running,
            "port": self.port,
            "gguf": Path(self.gguf).name,
            "exe": self.exe,
            "ready_s": round(self.ready_seconds, 1),
            "pid": (proc.pid if proc is not None and proc.poll() is None else 0),
            "error": self.last_error,
        }

    # ---------- 生命周期 ----------
    def start(self, timeout: float = READY_TIMEOUT) -> dict:
        with self._lock:
            self._cancel.clear()
            if self.running:
                return {"ok": True, "already": True, **self.status()}
            if not Path(self.exe).is_file():
                return {"ok": False, "error": "推理运行时不存在（请先下载运行时）"}
            if not Path(self.gguf).is_file():
                return {"ok": False, "error": "模型文件不存在（请先下载模型）"}
            if self._probe():
                # 端口上已经有服务（上一次没退干净，或用户自己开着一个）。
                # 再起一个只会撞端口，直接复用更安全。
                log.info("端口 %d 上已有推理服务，直接复用", self.port)
                return {"ok": True, "external": True, "port": self.port,
                        "base_url": self.base_url()}
            command = [
                self.exe, "-m", self.gguf,
                "--host", "127.0.0.1", "--port", str(self.port),
                "-ngl", str(self.ngl), "-c", str(self.ctx),
                "-b", "512", "-ub", "512",
                "--threads", str(self.threads),
                "--no-webui",
                # 提示词缓存默认可占到 8 GB 内存，而翻译每句的提示词都不同，缓存复用不上，
                # 只会越攒越大（有人反馈内存从 1G 涨到 8G）。关掉。
                "--cache-ram", "0",
            ]
            creation = 0
            if os.name == "nt":
                creation = subprocess.CREATE_NO_WINDOW
            began = time.time()
            try:
                self._proc = subprocess.Popen(
                    command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=creation)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"启动失败：{exc}"
                return {"ok": False, "error": self.last_error}
            deadline = began + max(5.0, timeout)
            while time.time() < deadline:
                if self._proc.poll() is not None:
                    self.last_error = "推理服务启动后立刻退出（可能是显存不足或运行时不匹配）"
                    return {"ok": False, "error": self.last_error}
                if self._probe():
                    self.ready_seconds = time.time() - began
                    self.started_at = began
                    self.last_error = ""
                    log.info("本地翻译服务就绪：端口 %d，%.1f 秒", self.port, self.ready_seconds)
                    return {"ok": True, **self.status()}
                if self._cancel.wait(POLL_INTERVAL):
                    break
            self.last_error = ("已取消" if self._cancel.is_set()
                               else tr("等待就绪超时（{s} 秒）", s=f"{timeout:.0f}"))
            proc, self._proc = self._proc, None
            self._kill(proc, 3.0)
            return {"ok": False, "error": self.last_error}

    def stop(self, wait: float = 3.0) -> dict:
        self._cancel.set()                      # 还在等就绪的话让它马上放手
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is None:
                return {"ok": True, "was_running": False}
            self._kill(proc, wait)
            return {"ok": True, "was_running": True}

    @staticmethod
    def _kill(proc: subprocess.Popen, wait: float) -> None:
        try:
            proc.terminate()
            proc.wait(timeout=max(1.0, wait))
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def warmup(self, timeout: float = 180.0) -> float:
        """发一次极短请求，把着色器编译与首 token 的开销提前付掉。

        实测（RTX 3060 Laptop / Q4_K_M）：加载后**第一句要 9.9 秒**，之后 0.2 秒。
        不预热的话，用户第一次说话会盯着屏幕等十秒，以为坏了。
        """
        import json
        import urllib.request

        payload = json.dumps({
            "model": "index-translate-2b",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 4, "temperature": 0.0,
        }).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions", data=payload,
            headers={"Content-Type": "application/json"})
        began = time.time()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
        except Exception as exc:                # 预热失败不算启动失败  # noqa: BLE001
            log.info("本地服务预热失败：%s", exc)
            return -1.0
        return round(time.time() - began, 2)

    def _probe(self) -> bool:
        """探活：能拿到模型列表就说明服务起来了。"""
        url = f"http://127.0.0.1:{self.port}/v1/models"
        try:
            with urllib.request.urlopen(url, timeout=2.0) as response:
                return response.status == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def __enter__(self) -> LocalEngine:
        result = self.start()
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "本地推理服务启动失败")
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
