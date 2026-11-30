"""音量门限：能量不到阈值的音频不投递识别。

只服务**麦克风**通道。系统声音通道不加门限：那条路的信号本来就有内容
（游戏语音、对白），多一道阈值只会漏句；开着外放时真正需要挡的是
"麦克风把环境声、远处的游戏声一起收进来"，那正是这条门限要解决的问题。

门限作用在**投递**这一步，而不是"喂给语音活动检测"的入口。这个区别很重要：
把静音块直接从检测器输入里剔掉，检测器就永远等不到"连续静音"这个段结束条件，
一句话会被拖成无限长。所以正确顺序是：音频完整经过检测与切分（段边界正确），
切出来的整段再过一次门限，不合格的**整段不投递**。

顺带说明为什么不能只在检测之后做"事后过滤"：检测器被音乐、键盘声、远处人声
触发时会切出一堆碎片，虽然可以逐个丢掉，但那已经是"止损"，句子的语义早就碎了。
所以门限要尽量靠前地影响"投不投递"，只是不能破坏段边界。

判据四要素（默认值来自实测的说话/底噪能量分布）：

1. 进入阈值 `dbfs`：满幅 0 dB，正常说话 -40 ~ -20 dB，安静房间底噪 < -55 dB。
2. 迟滞 `hyst_db`：退出阈值比进入阈值低这么多。没有它，能量在阈值附近抖动
   会让状态每秒切换十几次。
3. 最短持续 `min_ms`：连续超过进入阈值这么久才算"一次起音"，
   挡键盘敲击、鼠标点击、咳嗽这类几十毫秒的脉冲。
4. 段内占比 `ratio`：一段音频里"有效活跃时长"占比低于这个值就整段丢弃，
   挡"一两个瞬间很响、其余全是噪声"的音乐段。

时间基准：块长 64 毫秒（16 kHz 下 1024 点），与采集层一致；所有时长都按块累加，
不读系统时钟 —— 回调线程里读时钟既慢又会让判定随负载漂移。
"""

from __future__ import annotations

import numpy as np

#: 低于这个值一律当静音（-120 dB 已是数字静音的级别，避免 log10(0)）。
MIN_DBFS = -120.0


def rms_db(pcm) -> float:
    """一段音频的均方根能量，换算成 dBFS（满幅 1.0 记作 0 dB）。"""
    arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return MIN_DBFS
    rms = float(np.sqrt(np.mean(arr * arr)))
    if rms <= 1e-9:
        return MIN_DBFS
    return max(MIN_DBFS, 20.0 * float(np.log10(rms)))


def db_to_rms(dbfs: float) -> float:
    """dBFS → 均方根线性值（界面上把滑块值换算成 rms 时用）。"""
    return float(10.0 ** (float(dbfs) / 20.0))


class EnergyGate:
    """按块判定能量，给出"这一块算不算有声音"与"整段要不要投递"。"""

    def __init__(self, dbfs: float = -38.0, hyst_db: float = 6.0,
                 min_ms: int = 200, ratio: float = 0.3,
                 block_ms: float = 64.0) -> None:
        self.enter_db = float(dbfs)
        self.exit_db = float(dbfs) - max(0.0, float(hyst_db))
        self.min_ms = max(0, int(min_ms))
        self.ratio = min(1.0, max(0.0, float(ratio)))
        self.block_ms = float(block_ms)
        self.reset()

    # ---------- 状态 ----------
    def reset(self) -> None:
        self._active = False        # 当前是否处在"有声"状态（带迟滞）
        self._run_ms = 0.0          # 本次连续有声已经持续多久
        self._credited = False      # 本次连续有声是否已经过了起音门槛
        self._active_ms = 0.0       # 累计"够长"的有声时长
        self._total_ms = 0.0        # 累计处理时长
        self.speech_seen = False    # 这段音频里出现过一次有效起音
        self.last_db = MIN_DBFS

    @property
    def active(self) -> bool:
        return self._active

    @property
    def active_ms(self) -> float:
        return self._active_ms

    @property
    def total_ms(self) -> float:
        return self._total_ms

    # ---------- 判定 ----------
    def feed(self, chunk) -> bool:
        """喂一块音频；返回这一块是否计入"有效活跃"。"""
        db = rms_db(chunk)
        self.last_db = db
        self._total_ms += self.block_ms
        if self._active:
            if db < self.exit_db:          # 掉到退出阈值以下：本次连续段结束
                self._active = False
                self._run_ms = 0.0
                self._credited = False
        elif db >= self.enter_db:
            self._active = True
            self._run_ms = 0.0
            self._credited = False
        if not self._active:
            return False

        self._run_ms += self.block_ms
        if self._run_ms < self.min_ms:
            return False
        if not self._credited:
            # 起音达标的那一块，要把这段连续活跃**已累计的全部时长**一次性计入：
            # 只累加达标之后的那几块，会把 250 毫秒的一句话算成 58 毫秒，
            # 于是"整段最低有效时长"这一关永远过不去。
            self._active_ms += self._run_ms
            self._credited = True
        else:
            self._active_ms += self.block_ms
        self.speech_seen = True
        return True

    def accept(self, pcm) -> bool:
        """整段判定：这段音频值不值得送去识别。

        `pcm` 是 16 kHz 单声道 float32；内部按 1024 点切块逐块喂，
        尾块不足也照喂一次（按比例记时长，避免最后半块被当成 64 毫秒）。
        """
        arr = np.asarray(pcm, dtype=np.float32).reshape(-1)
        self.reset()
        if arr.size == 0:
            return False
        size = 1024
        full = arr.size // size
        saved_block = self.block_ms
        for i in range(full):
            self.feed(arr[i * size:(i + 1) * size])
        rest = arr[full * size:]
        if rest.size:
            self.block_ms = saved_block * (rest.size / size)
            self.feed(rest)
            self.block_ms = saved_block
        if not self.speech_seen:
            return False
        if self._active_ms < self.min_ms:
            return False
        if self._total_ms <= 0:
            return False
        return (self._active_ms / self._total_ms) >= self.ratio


def build_gate(settings) -> EnergyGate | None:
    """按设置造一个门限；关掉就返回 None（调用方直接跳过判定）。"""
    if not getattr(settings, "mic_gate_enabled", False):
        return None
    return EnergyGate(
        dbfs=float(getattr(settings, "mic_gate_dbfs", -38.0)),
        hyst_db=float(getattr(settings, "mic_gate_hyst_db", 6.0)),
        min_ms=int(getattr(settings, "mic_gate_min_ms", 200)),
        ratio=float(getattr(settings, "mic_gate_ratio", 0.3)),
    )
