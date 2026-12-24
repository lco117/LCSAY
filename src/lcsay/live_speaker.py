"""边说边认人：句子还没说完，就用已经听到的音频先猜是谁（暂定标签），并盯着中途换人。

和定稿后的认人（`journal.py` / `speakers.py`）的分工：
- 这里只做「猜」：只在已经编号的人里找，从不建新人、不写声纹，猜不准就不标；
- 定稿后的结果照旧会盖过这里的猜测；
- 说着说着换了人（滑动窗口声纹和这一段的平均声纹对不上，连续两个窗口都对不上）时，
  通知字幕切开一句，前半句归前一个人，后半句从新的人开始重新猜。

线程：音频由采集线程 `feed()` 进来（只拷贝），计算在自己的线程里；
声纹模型不是线程安全的，用的时候借 `journal.speaker_lock`，每次一个窗口（约几十毫秒）。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

import numpy as np

from .speakers import score, thresholds
from .vad import BLOCK_SAMPLES
from .voiceprint import RATE, SEG_WINDOW

log = logging.getLogger("live.speaker")

WINDOW_S = 1.5              # 一个窗口的人声时长
HOP_S = 0.5                 # 窗口每次往前滑多少
MIN_FIRST_S = 1.2           # 听到这么多人声就先猜一次
# 窗口和这一段平均声纹的相似度低于「换人线」算像是换人了；换人线、分段模型提议换人后的
# 复核线都跟着声纹模型走，见 speaker_models.EmbedModel（中文版 0.38 / 0.62，在 12 个人的
# 录音上量的：同一人的窗口最低约 0.39，别人的窗口 95% 在 0.25 以下）
SEG_EVERY_S = 1.0           # 每攒够这么多新音频，用分段模型看一次有没有换人
SETTLED_SLOWER = 2          # 已经认出是谁以后，上面两样都慢这么多倍：只剩盯换人，省 CPU
SETTLED_WINDOWS = 4         # 比了这么多个窗口还认不出，多半是没编过号的人：也慢下来
SEG_FRESH_S = 0.8           # 最近这么久里有人声，才值得看有没有换人
SEG_MIN_RUN_S = 0.8         # 前后两个人各至少说了这么久才算
SEG_GAP_S = 1.0             # 两人之间的空档（含抢话重叠）不超过这么久
SEG_MIN_HEAD_S = 1.0        # 换人点前面至少有这么久，免得切出一个碎片
TURN_CONFIRM = 2            # 连续几个窗口都不像才算真换人（挡掉一个字的怪声）
MAX_BUFFER = 30 * RATE // BLOCK_SAMPLES * BLOCK_SAMPLES     # 一句最长缓存约 30 秒，取整块
VOICED = 0.5                # 人声概率阈值（同 `VoiceModels.voiced`）
CANDIDATES_TTL_S = 4.0      # 可比对的人隔多久重新读一次


def speaker_runs(frames: np.ndarray, at: np.ndarray) -> list[tuple[int, int, int]]:
    """逐帧类别 → [(谁, 起, 止)]：只取单人（1～3）；重叠和静音当作两人之间的空档。
    同一个人中间停顿不到 0.6 秒的并成一段。"""
    out: list[list[int]] = []
    for who, pos in zip(frames, at, strict=True):
        if who == 0 or who >= 4:
            continue
        if out and out[-1][0] == int(who) and pos - out[-1][2] <= 0.6 * RATE:
            out[-1][2] = int(pos)
        else:
            out.append([int(who), int(pos), int(pos)])
    return [(w, a, b) for w, a, b in out]


class LiveSpeaker:
    """`emit(名字, 内容)`：发 `speaker_provisional`。
    `cut(point)`：中途换人时调，`point` = 换人点的累计采样点位置（从开始听起算）；没有就不切。
    `total` 给出到现在为止累计喂进来多少，识别那边也按同一种数法，两边对得上。"""

    def __init__(self, journal, emit: Callable[[str, dict], None],
                 cut: Callable[[int], bool] | None = None,
                 split: Callable[[], bool] | None = None) -> None:
        self._journal = journal
        self._emit = emit
        self._cut = cut
        self._split = split or (lambda: True)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._buf = np.zeros(0, dtype=np.float32)
        self._fed = 0
        self._total = 0                     # 累计喂进来的采样点，清缓冲也不归零
        self._snap_total = 0                # 工作线程这一轮看到的缓冲末尾对应的累计位置
        self._skip_until = 0.0
        self._seg_at = 0
        self._reset_state()
        #: 读的是采集线程已经判好的人声概率，不另跑模型
        self._vad = journal.make_vad()
        self._cands: dict[int, list[np.ndarray]] = {}
        self._cands_at = 0.0
        self._thread = threading.Thread(target=self._run, name="live-speaker", daemon=True)
        self._thread.start()

    # ---------- 采集线程 ----------
    def feed(self, chunk: np.ndarray) -> None:
        if chunk is None or not len(chunk):
            return
        with self._lock:
            self._buf = np.concatenate([self._buf, chunk.astype(np.float32, copy=False)])
            if len(self._buf) > MAX_BUFFER:         # 一直不断句：从头算，别越攒越大
                self._buf = self._buf[-MAX_BUFFER:]
                self._dirty = True
            self._fed += len(chunk)
            self._total += len(chunk)
        self._wake.set()

    def finished(self) -> None:
        """一句定稿了。刚才是因为中途换人切的，缓冲里留着的是新说话人的开头，不清。"""
        with self._lock:
            if time.monotonic() < self._skip_until:
                self._skip_until = 0.0
                return
            self._buf = np.zeros(0, dtype=np.float32)
            self._dirty = True
            self._fed = 0
        self._wake.set()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()

    # ---------- 状态 ----------
    def _reset_state(self) -> None:
        self._dirty = False
        self._probs: list[float] = []         # 每个 VAD 块的人声概率
        self._blocks_done = 0
        self._windows: list[tuple[int, np.ndarray]] = []   # (人声坐标起点, 声纹)
        self._seg_first = 0                   # 当前这一段从第几个窗口起
        self._pending = 0
        self._seg_no = 0
        self._shown: tuple[int, int] | None = None   # (第几段, 人) 上次发出去的猜测
        self._last_done = 0
        self._seg_at = 0

    # ---------- 工作线程 ----------
    def _rewind_vad(self) -> None:
        """缓冲从头算时只清 VAD 的记忆：推理会话留着，别每句话重建一次。"""
        self._vad.reset()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(0.5)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self._step()
            except Exception as exc:  # noqa: BLE001 - 猜不出来不能影响出字
                log.info("边说边认人出错：%s", exc)
                with self._lock:
                    self._dirty = True

    def _step(self) -> None:
        with self._lock:
            buf = self._buf
            if self._dirty:
                self._reset_state()
                self._rewind_vad()
            fed = self._fed
            self._snap_total = self._total
        hop = int(HOP_S * RATE) * self._pace()
        if len(buf) < int(MIN_FIRST_S * RATE) or fed - self._last_done < hop * 0.9:
            if not len(buf) and self._shown is not None:
                self._shown = None
            return
        mask = self._mask(buf)
        if not mask.any():
            self._drop_silence(len(buf))
            return
        models = self._journal.models()
        if models is None:
            return
        if mask[-int(SEG_FRESH_S * RATE):].any() and self._seg_turn(models, buf, fed):
            return                                # 分段模型看出换人了：下一轮从新的一段算
        voiced = buf[:len(mask)][mask]
        window = int(WINDOW_S * RATE)
        if len(voiced) < int(MIN_FIRST_S * RATE):
            return
        self._last_done = fed
        where = np.flatnonzero(mask)              # 人声坐标 → 缓冲里的采样位置
        done = self._windows[-1][0] if self._windows else -hop
        starts = list(range(max(0, done + hop), max(1, len(voiced) - window + 1), hop))
        for start in starts:
            piece = voiced[start:start + window]
            if len(piece) < int(MIN_FIRST_S * RATE):
                continue
            with self._journal.speaker_lock:
                vec = models.embed(piece)
            self._windows.append((start, vec))
            if self._watch(len(self._windows) - 1, where, len(buf)):
                return                            # 切开了：下一轮从新的一段重新算
        self._guess()

    def _drop_silence(self, length: int) -> None:
        """一直没人说话：只留最后半秒，别攒着越来越长的安静。"""
        drop = (length - RATE // 2) // BLOCK_SAMPLES * BLOCK_SAMPLES
        with self._lock:
            if not self._dirty:
                self._start_from(drop, self._seg_no)

    def _start_from(self, at: int, seg: int) -> None:
        """（持锁）缓冲从第 `at` 个采样点留起，算到一半的都清掉；`seg` 是接下来第几段。"""
        self._buf = self._buf[at:]
        self._fed = len(self._buf)
        self._reset_state()
        self._seg_no = seg
        self._rewind_vad()

    def _pace(self) -> int:
        """这一段已经认出是谁了、或者看样子认不出来，就慢一点。"""
        settled = self._shown is not None and self._shown[0] == self._seg_no
        tried = len(self._windows) - self._seg_first >= SETTLED_WINDOWS
        return SETTLED_SLOWER if settled or tried else 1

    def _mask(self, buf: np.ndarray) -> np.ndarray:
        """逐采样点：是不是人声。只算新增的块，VAD 的状态接着往下走。"""
        total = len(buf) // BLOCK_SAMPLES
        for index in range(self._blocks_done, total):
            block = buf[index * BLOCK_SAMPLES:(index + 1) * BLOCK_SAMPLES]
            self._probs.append(float(self._vad.probability(block)))
        self._blocks_done = total
        flags = np.array(self._probs[:total]) >= VOICED
        if len(flags) >= 3:                       # 同 voiced()：前后各放宽一块，别咬掉字头字尾
            flags = np.convolve(flags.astype(float), np.ones(3), "same") > 0
        return np.repeat(flags, BLOCK_SAMPLES)

    def _seg_turn(self, models, buf: np.ndarray, fed: int) -> bool:
        """用分段模型（本来就用来切多人句的那个）看最近 10 秒：刚刚是不是换了个人说。

        它直接给出逐帧「谁在说」，不用靠一小段一小段的声纹去比，两个声音相近的人也分得开。
        """
        if fed - self._seg_at < SEG_EVERY_S * RATE * self._pace() or len(buf) < int(2.5 * RATE):
            return False
        self._seg_at = fed
        chunk = buf[-SEG_WINDOW:]
        base = len(buf) - len(chunk)
        with self._journal.speaker_lock:
            frames, at = models.frames(chunk)
        runs = speaker_runs(frames, at)
        if len(runs) < 2:
            return False
        before, now = runs[-2], runs[-1]
        if (now[0] == before[0] or now[2] < len(chunk) - int(0.8 * RATE)
                or now[2] - now[1] < SEG_MIN_RUN_S * RATE
                or before[2] - before[1] < SEG_MIN_RUN_S * RATE
                or now[1] - before[2] > SEG_GAP_S * RATE):
            return False
        cut = max(0, now[1] - int(0.1 * RATE))
        if base + cut < SEG_MIN_HEAD_S * RATE:
            return False
        with self._journal.speaker_lock:
            heads = models.voiced(chunk[before[1]:before[2]])
            tails = models.voiced(chunk[now[1]:now[2]])
            if len(heads) < 0.6 * RATE or len(tails) < 0.6 * RATE:
                return False
            similar = float(models.embed(heads) @ models.embed(tails))
        log.debug("分段模型提议换人：前后声纹相似度 %.2f", similar)
        if similar >= self._journal.embed_profile().verify_sim:
            return False                          # 声纹还像同一个人：不当成换人
        point = base + cut
        log.info("边说边认人：分段模型看出换人（声纹相似度 %.2f，离现在 %.1f 秒）",
                 similar, (len(buf) - point) / RATE)
        self._turn(point, len(buf) - point)
        return True

    def _centroid(self, first: int, last: int) -> np.ndarray | None:
        vecs = [vec for _s, vec in self._windows[first:last + 1]]
        if not vecs:
            return None
        mean = np.mean(vecs, axis=0)
        norm = float(np.linalg.norm(mean))
        return (mean / norm).astype(np.float32) if norm else None

    def _watch(self, index: int, where: np.ndarray, length: int) -> bool:
        """第 `index` 个窗口和当前这一段比一比；确认换人了就切开。返回是否切了。"""
        if index - self._seg_first < 2:           # 这一段还没攒到两个窗口，没什么可比的
            return False
        centroid = self._centroid(self._seg_first, index - 1)
        if centroid is None:
            return False
        if float(self._windows[index][1] @ centroid) >= self._journal.embed_profile().turn_sim:
            self._pending = 0
            return False
        self._pending += 1
        if self._pending < TURN_CONFIRM:
            return False
        first = index - self._pending + 1          # 第一个对不上的窗口
        start_v = self._windows[first][0] + int(WINDOW_S * RATE * 0.3)
        at = int(where[min(start_v, len(where) - 1)])
        back = max(0, length - at)
        log.info("边说边认人：第 %d 段后换人（离现在 %.1f 秒）", self._seg_no + 1, back / RATE)
        self._turn(at, back)
        return True

    def _turn(self, at: int, back: int) -> None:
        cut = self._cut if self._split() else None
        done = bool(cut and cut(self._snap_total - back))
        with self._lock:
            if done:
                # 马上会来一次「定稿」，别把新人的开头清掉
                self._skip_until = time.monotonic() + 1.5
            at -= at % BLOCK_SAMPLES                # 从整块处留起，人声判断不用重算
            self._start_from(at, self._seg_no + 1)
        self._shown = None
        if not done:                              # 切开了就不用撤：那一行仍是前一个人说的
            self._emit("speaker_provisional", {"number": 0, "name": "", "segment": self._seg_no})

    def _candidates(self) -> dict[int, list[np.ndarray]]:
        now = time.monotonic()
        if now - self._cands_at > CANDIDATES_TTL_S:
            self._cands_at = now
            try:
                self._cands = self._journal.book()._candidates(self._journal.session, True)
            except Exception as exc:  # noqa: BLE001
                log.info("读声纹库失败：%s", exc)
                self._cands = {}
        return self._cands

    def _guess(self) -> None:
        """这一段到目前为止像哪个已编号的人；变了才通知。"""
        if not self._windows:
            return
        vec = self._centroid(self._seg_first, len(self._windows) - 1)
        cands = self._candidates()
        if vec is None or not cands:
            return
        ranked = sorted(((score(prints, vec), pid) for pid, prints in cands.items()),
                        reverse=True)
        best, pid = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else -1.0
        join, margin = thresholds()
        if best < join or best - second < margin:
            return                                # 没把握就不标，免得标错
        if self._shown == (self._seg_no, pid):
            return
        if time.monotonic() < self._skip_until:   # 前一句还没定稿：现在报会标到前一个人那行
            self._last_done = 0                   # 下一块声音来了就再试
            return
        person = self._journal.store.person(pid)
        if not person or not person["number"]:
            return
        self._shown = (self._seg_no, pid)
        self._emit("speaker_provisional", {
            "number": person["number"], "name": person["name"], "vrc": person["vrc"],
            "person": pid, "segment": self._seg_no})
