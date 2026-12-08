"""LCSAY —— 实时语音翻译核心。

链路：麦克风 → Silero VAD 切句 → Qwen3-ASR 识别 → Index-Translate 逐句翻译
      → VRChat chatbox(OSC) / 剪贴板 / 悬浮字幕。

只有三件东西会被长期维护：识别（qwen3asr）、翻译（biliapi / 任意 OpenAI 兼容端点）、
输出（OSC + 剪贴板 + 悬浮条，朗读可选）。桌宠、对话、WebUI 都不在这里。
"""

from __future__ import annotations

__version__ = "1.4.5"
APP_NAME = "LCSAY"
APP_TITLE = "LCSAY · 实时语音翻译"

__all__ = ["APP_NAME", "APP_TITLE", "__version__"]
