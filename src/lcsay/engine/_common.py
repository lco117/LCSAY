"""引擎各部分共用的常量与小工具。"""

from __future__ import annotations

import functools
import logging

from ..asr import SENSEVOICE, on_channel
from ..stream_asr import RollingConfig, RollingStreamASR

log = logging.getLogger("engine")

PHASE_IDLE = "idle"
PHASE_LOADING = "loading"
PHASE_READY = "ready"
PHASE_RECORDING = "recording"
PHASE_FINALIZING = "finalizing"
PHASE_ERROR = "error"

EDIT_JOIN_S = 5.0                 # 上一次修正收尾最多等这么久
TYPING_AGAIN_S = 1.5              # 一直在打字时，「正在输入」最快隔这么久再报一次
NOTE_IDLE_S = 5.0                 # 气泡这么久没人用，才轮到插件写字
LIVE_KEEP_S = 20.0                # 流式识别时，这么新的上一条译文留在气泡上面
PARTIAL_TIMEOUT_S = 5.0           # 半句译文过时得快，别让它挂太久
AUTO_STEP_MS = {"vulkan": 400, "cpu": 900, SENSEVOICE: 900}
#: 实时字幕预览解码的占用上限（定稿不受限）。实测（137 s 回放，Qwen3-ASR vulkan）：
#: 0.2 把识别累计时间从 47.7 s 降到 35.7 s，首字 / 定稿延迟中位数不变、整段错字率不变。
#: CPU 后端定稿本身就重（占空比 ~70%），收得太紧只会让字幕卡顿，留 0.35。
AUTO_DUTY = {"vulkan": 0.2, "cpu": 0.35, SENSEVOICE: 0.35}
#: 录音中这么久一块音频都没有，就当麦克风没了（正常回调间隔 64 ms）
MIC_STALL_S = 4.0
#: 本地翻译模型还在加载时，句子最多等这么久
LOCAL_WAIT_S = 120.0
#: 麦克风翻译失败的提示最多这么久弹一次
MIC_FAIL_NOTICE_S = 30.0
#: 整段自动粘贴最多等发送队列这么久（长句翻页时气泡要排很久）
PASTE_WAIT_S = 120.0
#: 重识别切出段时抢不到会话就隔这么久再试，最多这么多次（永远让位给实时出字）
REDECODE_WAIT_S, REDECODE_TRIES = 0.2, 40


def rolling_config(s, backend: str = "") -> RollingConfig:
    """两条通道「边走边出字」的同一份参数。

    麦克风与扬声器通道**必须一模一样**：步长、单句窗口都取自同一批设置（定稿静音
    例外：扬声器通道在引擎里改用自己的「句界静音」），否则同一句话在两个窗口里出字的节奏会不一样，用户会以为哪一路坏了。
    步长 0 表示按后端自动 —— vulkan 400 ms（3 s 窗口实测 106 ms，占空比约 35%），
    cpu 900 ms（再快也跑不完，只会把队列堆满）。步长只是下限：句子变长、解一次变慢时
    RollingStreamASR 会按 max_duty 自动拉开间隔。`backend` 是实际加载用的后端
    （缺显卡加速库时设置里是 vulkan、实际跑在 cpu 上），不给就按设置。
    """
    name = backend or getattr(s, "asr_backend", "vulkan")
    step = int(getattr(s, "caption_step_ms", 0) or 0) or AUTO_STEP_MS.get(name, 900)
    return RollingConfig(
        step_ms=step,
        # 高级选项「字幕不限频」：1.0 = 只按步长刷，不看识别占了多少时间
        max_duty=1.0 if getattr(s, "caption_unthrottled", False) else AUTO_DUTY.get(name, 0.35),
        max_window_s=float(getattr(s, "caption_window_s", 10.0) or 10.0),
        min_decode_ms=400.0,
        # 定稿阈值（默认 500 ms）：决定「什么时候把当前窗口封成一句投给翻译」。
        min_silence_ms=float(getattr(s, "caption_min_silence_ms", 500) or 500),
    )


class EngineError(RuntimeError):
    pass


def new_stream(asr, config: RollingConfig, vad=None, channel: str = "mic"):
    """实时字幕用的流：自带流式的后端（Edge）走它自己的，其余走滚动窗口重解码。"""
    if getattr(asr, "streaming", False):
        return asr.stream(config, vad=vad, channel=channel)
    return RollingStreamASR(on_channel(asr, channel), config, vad=vad)


def streaming_only(asr) -> bool:
    """这个后端只能边说边推（Edge）：字幕关着也得走流式，只是不显示中间结果。"""
    return bool(getattr(asr, "streaming", False))


def _lifecycle(method):
    """开始 / 停止 / 卸载互斥：热键、界面按钮、看门狗可能同时进来。"""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._life_lock:
            return method(self, *args, **kwargs)

    return wrapper


def _urgent(method):
    """同 `_lifecycle`，用在卸载和退出：别的线程正占着锁等最后一句定稿的话，先让它放手。"""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._hurry()
        with self._life_lock:
            return method(self, *args, **kwargs)

    return wrapper
