"""屏幕文字（OCR）这一路。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ..i18n import tr
from ._base import EngineBase
from ._common import log

if TYPE_CHECKING:
    from ..ocr import OcrEngine


class ScreenTextMixin(EngineBase):
    # ---------- 第三路：屏幕文字 ----------
    def ocr_status(self) -> dict:
        try:
            from ..ocr_models import status as ocr_status
            models = ocr_status()
        except Exception as exc:  # noqa: BLE001
            models = {"installed": False, "missing": [str(exc)]}
        try:
            from ..ocr_models import packs_status

            packs = packs_status()
        except Exception:  # noqa: BLE001
            packs = {"installed": [], "missing": [], "total": 0, "complete": False,
                     "total_bytes": 0, "present_bytes": 0}
        watcher = self._ocr_watcher
        return {
            "phase": self._ocr_phase,
            "models": models,
            "packs": packs,
            "loaded": self._ocr_engine is not None,   # 两个 ONNX 会话建好了没有
            "last_ms": round(float(getattr(self, "_ocr_ms", 0.0))),
            "running": bool(watcher is not None and watcher.is_alive()),
            "snapshot": (watcher.snapshot() if watcher is not None else {}),
        }

    def unload_ocr_models(self) -> None:
        """放掉图像识别会话（删模型文件前），认名牌的那一份也放掉，要用时再加载。"""
        if self._ocr_watcher is not None:
            self.stop_ocr()
        self._ocr_engine = self._name_ocr = None
        self._ocr_phase = "idle"

    def load_ocr_models(self) -> dict:
        """把检测 + 识别两个 ONNX 会话建起来（首次一两秒）。已经建过就直接返回。"""
        if self._ocr_engine is not None:
            self.sync_ocr_packs()               # 加载之后才下的语言包，这里补上
            return {"ok": True, "already": True}
        from ..ocr_models import det_path, extract_charset, installed_packs, rec_path
        from ..ocr_models import status as ocr_status

        models = ocr_status()
        if not models.get("installed"):
            missing = "、".join(models.get("missing") or [])
            self._ocr_phase = "error"
            return {"ok": False, "error": self._missing_ocr(missing)}
        charset = extract_charset()
        if not charset:
            self._ocr_phase = "error"
            return {"ok": False, "error": "字符表为空：识别模型的 inference.yml 不完整"}
        try:
            from ..ocr import OcrEngine

            self._ocr_engine = OcrEngine(det_path(), rec_path(), charset, packs=installed_packs())
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"加载图像识别模型失败：{exc}"
            log.warning("%s", self.last_error)
            return {"ok": False, "error": self.last_error}
        self._ocr_phase = "loaded"
        log.info("图像识别模型已加载：%d 个字符", len(charset))
        return {"ok": True, "charset": len(charset)}

    def small_ocr(self, threads: int, det_limit: int) -> OcrEngine:
        """另开一份只用几个线程、只看小图的识别（认名牌用）。模型没下载就报错。"""
        from ..ocr import OcrEngine
        from ..ocr_models import det_path, extract_charset, installed_packs, rec_path
        from ..ocr_models import status as ocr_status

        models = ocr_status()
        if not models.get("installed"):
            raise RuntimeError(self._missing_ocr("、".join(models.get("missing") or [])))
        return OcrEngine(det_path(), rec_path(), extract_charset(), det_limit=det_limit,
                         threads=threads, packs=installed_packs())

    def sync_ocr_packs(self) -> None:
        """把本机现有的语言包告诉识别引擎（下载完不用重新加载）。"""
        self._name_failed = False           # 模型刚下好：认名牌那边之前报过缺模型的，让它再试
        engines = [one for one in (self._ocr_engine, self._name_ocr) if one is not None]
        if not engines:
            return
        try:
            from ..ocr_models import installed_packs

            packs = installed_packs()
            for engine in engines:              # 屏幕翻译一份，认名牌一份
                engine.set_packs(packs)
        except Exception as exc:  # noqa: BLE001
            log.info("读取语言包失败：%s", exc)

    @staticmethod
    def _missing_ocr(missing: str) -> str:
        return tr("缺少图像识别模型（{missing}），请先在「屏幕翻译」页下载",
                  missing=missing)

    def ocr_once(self, region=None, frame=None) -> dict:
        """识别一次，用完即止 —— 不做轮询，也不记住区域。

        `frame` 是框选时定格下来的像素；给了就认它，不给才按 `region` 现抓。

        返回 {"ok": True, "text", "ms", "lines", "blocks"} 或 {"ok": False, "error"}；
        `blocks` 是拼好的每一段和它在 `frame` 里的外框 {text, x, y, w, h}；
        斜着的文字另带 `quad`：四个角（左上、右上、右下、左下）。
        """
        loaded = self.load_ocr_models()
        if not loaded.get("ok"):
            return {"ok": False, "error": loaded.get("error") or "图像识别模型不可用"}
        try:
            if frame is None:
                from ..screen import grab

                frame = grab(tuple(region) if region else None)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"抓屏失败：{exc}"}
        if frame is None:
            return {"ok": False, "error": "抓屏失败：没有拿到画面"}
        engine = self._ocr_engine
        assert engine is not None                 # load_ocr_models 刚建好
        began = time.time()
        try:
            result = engine.recognize(frame)
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"识别失败：{exc}"
            log.warning("%s", self.last_error)
            return {"ok": False, "error": self.last_error}
        self._ocr_ms = (time.time() - began) * 1000.0
        self._ocr_phase = "idle"
        text = (result.text or "").strip()
        blocks: list[dict] = []
        for b, t in getattr(result, "blocks", None) or []:
            if not t.strip():
                continue
            item = {"text": t, "x": b.left, "y": b.top, "w": b.width, "h": b.height}
            quad = getattr(b, "quad", None)
            if quad:
                item["quad"] = [list(point) for point in quad]
            blocks.append(item)
        return {"ok": True, "text": text, "ms": round(self._ocr_ms),
                "lines": len(text.splitlines()), "blocks": blocks}

    def start_ocr(self) -> dict:
        """开始识别屏幕文字。模型没装就明确说缺什么，不去偷偷下载 30 MB。"""
        settings = self.settings()
        if self._ocr_watcher is not None:
            return {"ok": True, "already": True}
        from ..ocr_models import det_path, extract_charset, installed_packs, rec_path
        from ..ocr_models import status as ocr_status

        models = ocr_status()
        if not models.get("installed"):
            missing = "、".join(models.get("missing") or [])
            return {"ok": False, "error": self._missing_ocr(missing)}
        charset = extract_charset()
        if not charset:
            return {"ok": False, "error": "字符表为空：识别模型的 inference.yml 不完整"}
        try:
            from ..ocr import OcrEngine, OcrWatcher

            if self._ocr_engine is None:
                self._ocr_engine = OcrEngine(det_path(), rec_path(), charset,
                                             packs=installed_packs())
            self.sync_ocr_packs()
            watcher = OcrWatcher(
                self._ocr_engine, self._on_ocr_text,
                region=settings.ocr_box,
                interval_ms=int(getattr(settings, "ocr_interval_ms", 250) or 250),
                change_ratio=float(getattr(settings, "ocr_change_ratio", 0.012) or 0.012),
                stable_frames=int(getattr(settings, "ocr_stable_frames", 2) or 2))
            watcher.start()
        except Exception as exc:  # noqa: BLE001
            self._ocr_phase = "error"
            self.last_error = f"启动图像识别失败：{exc}"
            return {"ok": False, "error": self.last_error}
        self._ocr_watcher = watcher
        self._ocr_phase = "running"
        self.emit("state", self.state())
        log.info("图像识别开始：区域 %s，%d 个字符", settings.ocr_box, len(charset))
        return {"ok": True, "charset": len(charset), "region": settings.ocr_box}

    def stop_ocr(self) -> dict:
        watcher, self._ocr_watcher = self._ocr_watcher, None
        if watcher is not None:
            try:
                watcher.stop()
            except Exception:  # noqa: BLE001
                pass
        self._ocr_phase = "idle"
        self.emit("state", self.state())
        return {"ok": True}

    def _on_ocr_text(self, text: str, meta: dict | None = None) -> None:
        """识别出一段屏幕文字：要翻译就进翻译队列，不翻译就直接送出口。"""
        payload = self._recognized((text or "").strip(), "ocr")
        if not payload:
            return
        self.emit("asr", {"text": payload, "channel": "ocr",
                          "audio_s": 0.0, "infer_ms": int((meta or {}).get("ms", 0))})
        settings = self.settings()
        if not bool(getattr(settings, "ocr_translate", True)):
            self.record_channel_display("ocr", payload)
            self.router.deliver("ocr", payload, {"channel": "ocr"})
            return
        # 整屏文字通常有好几行：按行拆开逐行翻，别指望一句里塞下整屏菜单
        for line in (payload.splitlines() or [payload]):
            self.feed_sentence(line, None, channel="ocr")
