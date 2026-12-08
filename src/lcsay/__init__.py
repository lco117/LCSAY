"""LCSAY —— 实时语音翻译核心。

链路：麦克风 → Silero VAD 切句 → Qwen3-ASR 识别 → Index-Translate 逐句翻译
      → VRChat chatbox(OSC) / 剪贴板 / 悬浮字幕。

只有三件东西会被长期维护：识别（qwen3asr）、翻译（biliapi / 任意 OpenAI 兼容端点）、
输出（OSC + 剪贴板 + 悬浮条，朗读可选）。桌宠、对话、WebUI 都不在这里。
"""

from __future__ import annotations

import os

# 导入 numpy 之前设好：OpenBLAS 默认按 CPU 核数给每个线程预留缓冲区，多核机器上光 `import numpy`
# 就占掉三百多 MB。这里的矩阵运算只有梅尔滤波和向量点积，一个线程足够。用户自己设过的优先。
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "1.4.5"
APP_NAME = "LCSAY"
APP_TITLE = "LCSAY · 实时语音翻译"

__all__ = ["APP_NAME", "APP_TITLE", "__version__"]
