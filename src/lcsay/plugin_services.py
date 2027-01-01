"""插件能用到的主程序功能：`PluginHost` 只认这里的方法，不直接碰引擎。

要动界面或引擎状态的（说一句、开关麦、切场景）一律发成事件，由界面线程处理，
和热键、本机接口走同一条路。
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from .pair_translator import PairTranslator

if TYPE_CHECKING:
    from .engine import Engine


class PluginServices:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._translator = PairTranslator(engine.settings)
        self._translating = threading.BoundedSemaphore(2)

    # ---------- OSC ----------
    def osc_target(self) -> tuple[str, int]:
        s = self._engine.settings()
        return str(s.osc_host), int(s.osc_port)

    def osc_changed(self) -> None:
        """有插件开始 / 不再听 OSC 了：让界面那边开关接收端口。"""
        self._engine.emit("plugin_osc", {})

    # ---------- 输出 ----------
    def say(self, text: str) -> None:
        self._engine.emit("api_say", {"text": text})

    def bubble_on(self) -> bool:
        return bool(self._engine.settings().osc_enabled)

    def try_bubble(self, text: str) -> bool:
        return self._engine.show_note(text)

    def note(self, who: str, text: str) -> None:
        self._engine.emit("plugin_note", {"who": who, "text": text})

    def speak(self, text: str) -> bool:
        if not self._engine.tts.enabled:
            return False
        self._engine.tts.say(text)
        return True

    def translate(self, text: str, source: str, target: str) -> str:
        with self._translating:
            return self._translator(text, source, target)

    # ---------- 状态与控制 ----------
    def control(self, what: str, **fields: Any) -> None:
        self._engine.emit("plugin_control", {"what": what, **fields})

    def state(self) -> dict:
        from .engine import PHASE_RECORDING

        s = self._engine.settings()
        scene = next((x["name"] for x in self.scenes() if x["current"]), "")
        return {"mic": self._engine.phase == PHASE_RECORDING,
                "speaker": self._engine._speaker_phase == PHASE_RECORDING,
                "tts": bool(s.tts_enabled), "source_lang": str(s.source_lang),
                "target_lang": str(s.target_lang), "scene": scene}

    def scenes(self) -> list[dict]:
        s = self._engine.settings()
        return [{"id": str(x["id"]), "name": str(x["name"]), "current": x["id"] == s.scene_current}
                for x in s.scenes]

    def room(self) -> dict:
        """没开「读取 VRChat 房间名单」或不在房间里时是空字典。"""
        room = self._engine.journal.roster.room()
        if not room.world or not room.arrived_at:
            return {}
        return {"world": room.world, "players": list(room.players)}
