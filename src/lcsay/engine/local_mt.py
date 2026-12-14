"""本地翻译模型（llama-server 子进程）。"""

from __future__ import annotations

import threading
import time

from ..settings import ENGINE_LOCAL
from ._base import EngineBase
from ._common import LOCAL_WAIT_S, log


class LocalModelMixin(EngineBase):
    # ---------- 本地翻译模型 ----------
    def local_status(self) -> dict:
        try:
            from ..local_models import model_status, runtime_status

            settings = self.settings()
            info = model_status(settings.mt_local_quant)
            runtime = runtime_status()
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}
        engine = self._local_engine
        return {
            "model": info,
            "runtime": runtime,
            "service": (engine.status() if engine is not None else {"running": False}),
            "quant": settings.mt_local_quant,
            "port": settings.mt_local_port,
        }

    def ensure_local_model(self) -> None:
        """选的是本地翻译模型、服务又没起：后台拉起来。说话照常录，译文等它就绪。"""
        if self.settings().engine != ENGINE_LOCAL:
            return
        running = self._local_engine
        if running is not None and running.running:
            return
        with self._load_lock:
            if self._local_thread is not None and self._local_thread.is_alive():
                return
            self._local_ready.clear()
            self._local_thread = threading.Thread(target=self._auto_load_local,
                                                  name="local-mt-load", daemon=True)
            self._local_thread.start()

    def _auto_load_local(self) -> None:
        from ..local_engine import LocalEngine

        try:
            port = int(self.settings().mt_local_port)
            if LocalEngine("", "", port=port)._probe():     # 外面已经开着一个
                return
            self.emit("local_model", {"state": "loading"})
            began = time.time()
            try:
                result = self.load_local_model()
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc)}
            if result.get("ok"):
                self.emit("local_model", {"state": "ready",
                                          "seconds": round(time.time() - began, 1)})
            else:
                log.warning("自动加载本地翻译模型失败：%s", result.get("error"))
                self.emit("local_model", {"state": "failed",
                                          "error": str(result.get("error") or "")})
        finally:
            self._local_ready.set()

    def _ready_translator(self, settings=None):
        """逐句同传要翻译器时：本地模型正在加载就先等它。"""
        if (settings or self.settings()).engine == ENGINE_LOCAL:
            self._local_ready.wait(LOCAL_WAIT_S)
        return self.get_translator(settings)

    def load_local_model(self) -> dict:
        """启动本地推理服务。模型或运行时没下载就明确说缺什么，不自动下 1.3 GB。"""
        with self._local_load_lock:
            return self._load_local_model()

    def _load_local_model(self) -> dict:
        settings = self.settings()
        try:
            from ..local_models import model_path, model_status, runtime_exe
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        info = model_status(settings.mt_local_quant)
        if not info["installed"]:
            return {"ok": False, "error": "本地翻译模型还没下载（翻译服务页 → 下载模型）"}
        exe = runtime_exe()
        if exe is None:
            return {"ok": False, "error": "推理运行时还没下载（翻译服务页 → 下载模型）"}
        if self._local_engine is not None and self._local_engine.running:
            return {"ok": True, "already": True, **self._local_engine.status()}
        from ..local_engine import LocalEngine

        engine = LocalEngine(exe, model_path(settings.mt_local_quant),
                             port=int(settings.mt_local_port),
                             ctx=int(settings.mt_local_ctx),
                             ngl=int(settings.mt_local_ngl))
        generation = self._local_generation
        self._local_pending = engine
        try:
            result = engine.start()
            if not result.get("ok"):
                return result
            warm = engine.warmup()
        finally:
            self._local_pending = None
        if generation != self._local_generation:
            engine.stop()
            return {"ok": False, "error": "已取消"}
        self._local_engine = engine
        return {**result, "base_url": engine.base_url(), "warmup_s": warm}

    def unload_local_model(self) -> dict:
        self._local_generation += 1
        pending = self._local_pending
        if pending is not None:
            pending.stop()
        engine, self._local_engine = self._local_engine, None
        if engine is None:
            return {"ok": True, "was_running": False}
        return engine.stop()
