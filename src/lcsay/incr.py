"""逐句同传：每定稿一句就翻译这一句，只发这一句的译文。

提示词形状（`translator.WINDOW_TEMPLATE` / `PLAIN_TEMPLATE`）：
  有前文 → 两行：「上一句是"X"」+「你的任务是翻译这句话为日语："Y"」
  没前文 → 只要第二行（第一句、或者前文被判掉）
一次请求只要 1 条译文，没有数组分支 —— 没有"翻第几条"的歧义，也就没有白算。

为什么不能做成"上下文写进提示词让模型参考"（实测）：
  * 只让它参考 → 目标句缺主语时它会硬填"我"，主语修复只有 1/5~3/5；
  * 前文当待译内容一起送 → 主语修复 3/5~4/5，但每多输出一句 +0.30 s；
  * 全量整段重发是 O(句数) 成本：讲到 20 句时单次约 7 s，滞后 145 s，不可用。
所以上下文窗口固定为最近 N 句（默认 1），不是"全部前文"。

并发：端点不限制并发（连打 10 次全 200），而坏时段单飞会雪崩
（3.94 s > 3.5 s 句间隔 → 滞后 27.9 s），2 路并发回到 4.0 s，所以默认 2 路。
翻译与发布是两条线程：发布要按 chatbox 的停留节流慢慢来，不能把翻译线程堵住。

守卫（散文形式没有结构可依，全靠这几道）：
  * 回声：命中"上一句/上文"之类元话语，或长度超过目标句 3 倍 → 判掉（translator 内）
  * 跑偏：目标语是 ja/zh 却没有任何中日文字符 → 判掉（translator 内）
  * 撞车：结果与上一句译文相似度 ≥0.55 → 判掉（本模块，需要上一句译文当参照物）
判掉后先退回「不带前文」再试一次，仍失败这句就不发（宁可漏一句）。

顺序只由发布线程保证：chatbox 只显示最新一条，乱序发等于说错话。
"""

from __future__ import annotations

import difflib
import logging
import queue
import threading
import time
from dataclasses import dataclass, field

from .chunking import build_messages, merge_bubble, resolve_separator

log = logging.getLogger("incr")


@dataclass
class _Item:
    seq: int
    src: str
    ctx: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)     # 例如 {"stt_ms": 420}


class IncrementalTranslator:
    """生命周期：begin → feed* → end。发布出去的内容不再改写（chatbox 撤不回）。"""

    COLLISION_RATIO = 0.55

    def __init__(self, translator_factory, config_provider, on_published=None, send=None) -> None:
        self._translator_factory = translator_factory
        self._cfg = config_provider
        self.on_published = on_published      # callback(dst, src)，发布顺序调用
        self.send = send                      # callback(text, min_interval_s)，None = 只翻译不发

        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._send_lock = threading.Lock()    # chatbox 节流是有状态的，发送必须串行
        self._q: queue.Queue = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._publisher: threading.Thread | None = None
        self._stop = threading.Event()

        self.active = False
        self.published: list[tuple[str, str]] = []   # (译文, 原文)
        self.failed: list[str] = []
        self.stats: dict = {}
        self._seq = 0
        self._next_pub = 0
        self._results: dict[int, tuple[str, str] | None] = {}
        self._ctx: list[str] = []
        self._dst_by_src: dict[str, str] = {}
        self._inflight = 0
        # 屏幕上「当前这一条」的句子（**故意不随 begin() 清空**）：
        # 短句多的时候不换条，而是把下一句接在同一条后面再发一遍，
        # 屏幕上看到的是同一条气泡往下长。
        self._bubble: list[tuple[str, str]] = []
        self._bubble_text = ""
        self._bubble_at = 0.0

    # ---------- 配置 ----------
    def _settings(self):
        try:
            return self._cfg()
        except Exception:
            return None

    # ---------- 生命周期 ----------
    def begin(self) -> dict:
        cfg = self._settings()
        concurrency = max(1, min(4, int(getattr(cfg, "concurrency", 2) or 1)))
        with self._lock:
            if self.active:
                self._shutdown_locked()
            self._stop.clear()
            self.published, self.failed = [], []
            self._seq = self._next_pub = 0
            self._results = {}
            self._ctx = []
            self._dst_by_src = {}
            self._inflight = 0
            self.stats = {"sentences": 0, "published": 0, "failed": 0, "retries": 0,
                          "req_ms": [], "started_at": time.time()}
            self.active = True
            for i in range(concurrency):
                t = threading.Thread(target=self._worker, name=f"incr-tr-{i}", daemon=True)
                t.start()
                self._workers.append(t)
            self._publisher = threading.Thread(target=self._publish_loop, name="incr-pub", daemon=True)
            self._publisher.start()
        # 提前握手：别让第一句吃冷启动 —— 实测冷启动 11.4 s、热连接 0.28 s
        threading.Thread(target=self._warmup, name="incr-warmup", daemon=True).start()
        log.info("逐句同传启动：%d 路并发", concurrency)
        return {"ok": True, "concurrency": concurrency}

    def _warmup(self) -> None:
        try:
            translator = self._translator_factory()
        except Exception as exc:
            log.info("预热：拿不到翻译器（%s）", exc)
            return
        warmup = getattr(translator, "warmup", None)
        if callable(warmup):
            try:
                seconds = warmup()
                if isinstance(seconds, (int, float)) and seconds >= 0:
                    log.info("翻译端点预热完成，%.0f ms", seconds * 1000)
            except Exception:
                pass

    def feed(self, sentence: str, meta: dict | None = None) -> None:
        """一句定稿就投进来。前文只是"候选"，真正用哪几句在派发时现挑。

        meta 会原样带到 `on_published`（界面上用它显示 STT 耗时）。
        """
        sentence = (sentence or "").strip()
        if not sentence or not self.active:
            return
        cfg = self._settings()
        n = max(0, min(3, int(getattr(cfg, "context_sentences", 1) or 0)))
        with self._lock:
            item = _Item(seq=self._seq, src=sentence, ctx=list(self._ctx[-n:]) if n else [],
                         meta=dict(meta or {}))
            self._seq += 1
            self._ctx = (self._ctx + [sentence])[-8:]
            self._inflight += 1
            self.stats["sentences"] = self._seq
        self._q.put(item)

    def end(self, wait_s: float = 2.0) -> dict:
        """收尾：最多等 wait_s 秒，剩下的继续在后台发（chatbox 节流很慢）。"""
        with self._lock:
            if not self.active:
                return {"ok": True, "was_active": False, "snapshot": self.snapshot()}
        deadline = time.time() + max(0.0, wait_s)
        with self._cv:
            while self._inflight > 0 and time.time() < deadline:
                self._cv.wait(timeout=min(0.2, max(0.01, deadline - time.time())))
            pending = self._inflight
        snap = self.snapshot()
        log.info("逐句同传收尾：已发 %d 句，失败 %d 句，仍在后台 %d 句",
                 snap["published"], snap["failed"], pending)
        if pending == 0:
            with self._lock:
                self._shutdown_locked()
        else:
            threading.Thread(target=self._drain_and_stop, name="incr-drain", daemon=True).start()
        return {"ok": True, "was_active": True, "pending": pending,
                "published": list(self.published), "snapshot": snap}

    def reset(self) -> None:
        with self._lock:
            self.published, self.failed = [], []
            self._ctx = []
            self._bubble, self._bubble_text, self._bubble_at = [], "", 0.0

    # ---------- 内部 ----------
    def _drain_and_stop(self) -> None:
        with self._cv:
            while self._inflight > 0:
                self._cv.wait(timeout=0.5)
        with self._lock:
            self._shutdown_locked()

    def _shutdown_locked(self) -> None:
        self.active = False
        self._stop.set()
        for _ in self._workers:
            self._q.put(None)
        self._workers = []
        self._publisher = None

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                pair = self._translate(item)
            except Exception as exc:
                log.info("逐句同传失败（%s）：%s", (item.src or "")[:24], exc)
                pair = None
            with self._cv:
                if pair is None:
                    self.failed.append(item.src)
                    self.stats["failed"] = len(self.failed)
                    self._results[item.seq] = None   # 占位，避免发布线程卡在它身上
                else:
                    self._results[item.seq] = pair
                self._cv.notify_all()

    def _translate(self, item: _Item):
        cfg = self._settings()
        translator = self._translator_factory()
        t0 = time.time()
        translate_window = getattr(translator, "translate_window", None)
        if translate_window is None:
            log.info("翻译器没有 translate_window，跳过这一句")
            return None

        ctx_dst = self._ctx_dst(item.ctx) if item.ctx else ""
        plans: list[tuple[list[str], str]] = [(list(item.ctx), ctx_dst)]
        if item.ctx:
            plans.append(([], ""))          # 带前文那次被判掉 → 只剩「这一句」直译

        for index, (plan_ctx, ref) in enumerate(plans):
            try:
                translator.last_window_reason = ""
            except Exception:
                pass
            got = translate_window(plan_ctx, item.src)
            if got is None:
                reason = str(getattr(translator, "last_window_reason", "") or "bad")
                with self._lock:
                    key = "window_echo" if reason == "echo" else "window_rejected"
                    self.stats[key] = int(self.stats.get(key, 0)) + 1
                self._note_retry(f"散文路被判掉（{reason}）")
                continue
            if ref:
                ratio = difflib.SequenceMatcher(None, got[1], ref).ratio()
                if ratio >= self.COLLISION_RATIO:
                    with self._lock:
                        self.stats["window_rejected"] = int(
                            self.stats.get("window_rejected", 0)) + 1
                    self._note_retry(f"翻成了上文的译文（相似度 {ratio:.2f}）")
                    continue
            ms = (time.time() - t0) * 1000
            # translate_window 返回 (原文, 译文)，本模块内部统一 (译文, 原文)
            dst, src = got[1], got[0]
            self._track(src, dst)
            with self._lock:
                self.stats.setdefault("req_ms", []).append(round(ms))
                self.stats["window_1out"] = int(self.stats.get("window_1out", 0)) + 1
                if index:
                    self.stats["retried_standalone"] = int(
                        self.stats.get("retried_standalone", 0)) + 1
            metrics = dict(item.meta or {})
            metrics["translate_ms"] = round(ms)
            return (dst, src, metrics)
        return None

    def _ctx_dst(self, ctx: list[str]) -> str:
        """上文最后一句的译文（可能还没发布，但一定已经译过）。"""
        if not ctx:
            return ""
        with self._lock:
            return (self._dst_by_src.get((ctx[-1] or "").strip()) or "").strip()

    def _track(self, src: str, dst: str) -> None:
        with self._lock:
            if src and dst:
                self._dst_by_src[src.strip()] = dst.strip()

    def _note_retry(self, why: str) -> None:
        with self._lock:
            self.stats["retries"] = int(self.stats.get("retries", 0)) + 1
        log.info("逐句同传重试：%s", why)

    # ---------- 发布 ----------
    def _publish_loop(self) -> None:
        cfg = self._settings()
        max_n = max(1, int(getattr(cfg, "batch_sentences", 3) or 1))
        hold = 0.4

        def take_ready(limit: int) -> list[tuple[str, str, dict]]:
            """取已就绪的结果，最多 limit 条（并条上限要按累计条数算）。"""
            out: list[tuple[str, str, dict]] = []
            while self._next_pub in self._results and len(out) < max(0, limit):
                item = self._results.pop(self._next_pub)
                self._next_pub += 1
                if item and item[0]:
                    out.append(item)
                else:                     # 翻译失败的那句：不发，只记账
                    self._inflight = max(0, self._inflight - 1)
                    self._cv.notify_all()
            return out

        while not self._stop.is_set():
            with self._cv:
                while self._next_pub not in self._results and not self._stop.is_set():
                    self._cv.wait(timeout=0.2)
                batch = take_ready(max_n)
                # 再等一小会儿，把紧随其后的短句凑进同一条消息（1 句一条时不等）
                while max_n > 1 and len(batch) < max_n and not self._stop.is_set():
                    if self._next_pub in self._results:
                        batch += take_ready(max_n - len(batch))
                        continue
                    if not self._cv.wait(timeout=hold):
                        break
                    batch += take_ready(max_n - len(batch))
            if not batch:
                continue
            try:
                self._emit_pairs(batch)
            except Exception as exc:
                log.info("同传发送失败：%s", exc)
            for dst, src, metrics in batch:
                with self._cv:
                    self.published.append((dst, src))
                    self.stats["published"] = len(self.published)
                    self._inflight = max(0, self._inflight - 1)
                    self._cv.notify_all()
                if self.on_published is not None:
                    try:
                        self.on_published(dst, src, metrics)
                    except Exception:
                        pass
            log.info("逐句同传 已发 %s", " / ".join(item[0] for item in batch))

    def _emit_pairs(self, pairs: list[tuple[str, str, dict]]) -> int:
        """把若干句一起装箱发出去；上一条太短就把它们接在同一条后面。

        结束返回接上了前面几句（0 = 这是一条新气泡）。

        为什么要"接"：VRChat 的 chatbox 只显示最新一条，一句"对。"换掉整屏很快。
        所以短条不换条 —— 下一次发送把上一条原样带在前面再发一遍，屏幕上看到的
        是同一条气泡在往下长。攒到 90 字（`merge_below_chars`）、3 句
        （`batch_sentences`）或 140 字上限，就另起一条。
        """
        if not pairs:
            return 0
        pairs = [(dst, src) for dst, src, _m in pairs]
        cfg = self._settings()
        limit = int(getattr(cfg, "chunk_limit", 140) or 140)
        show_source = bool(getattr(cfg, "show_source", True))
        max_n = max(1, int(getattr(cfg, "batch_sentences", 3) or 1))
        sep = resolve_separator(getattr(cfg, "separator", "nl"))

        prefix = self._bubble_prefix(cfg, pairs, max_n)
        display, grew = merge_bubble(prefix, pairs, limit=limit, show_source=show_source,
                                     separator=sep, max_pairs=max_n)
        messages = build_messages(display, limit=limit, show_source=show_source, separator=sep)
        if self.send is None:
            for msg in messages:
                log.info("不发送（已关闭 OSC）[%d 字符] %s", len(msg.text), msg.text)
            self._note_bubble(messages, display)
            return len(prefix) if grew else 0

        floor = float(getattr(cfg, "min_interval_s", 3.5) or 0.0)
        with self._send_lock:
            for msg in messages:
                self.send(msg.text, self._interval_for(msg.text, floor))
        self._note_bubble(messages, display)
        return len(prefix) if grew else 0

    def _bubble_prefix(self, cfg, pairs: list[tuple[str, str]], max_n: int):
        """这一批该不该接在上一条后面；要接就返回上一条的句子，否则返回空。

        三道闸：上一条字数够长了不再接、隔太久不再接（怕粘不相干的话）、
        句数超上限不再接（`batch_sentences` 就是「同时显示几句」）。
        """
        below = int(getattr(cfg, "merge_below_chars", 50) or 0)
        if below <= 0:
            return []
        max_age = 20.0
        with self._lock:
            bubble = list(self._bubble)
            text = self._bubble_text
            at = self._bubble_at
        if not bubble or not text:
            return []
        if len(text) >= below:
            return []
        if max_age > 0 and (time.time() - at) > max_age:
            return []
        if len(bubble) + len(pairs) > max_n:
            return []
        return bubble

    def _note_bubble(self, messages, display: list[tuple[str, str]]) -> None:
        """记下屏幕上现在这条是什么，下一次才知道能不能往上接。"""
        with self._lock:
            if len(messages) == 1:
                self._bubble = list(display)
                self._bubble_text = messages[0].text
            else:
                # 拆成多条（超过 140 字）：屏幕上那条是半截，别拿它当底子
                self._bubble, self._bubble_text = [], ""
            self._bubble_at = time.time()

    @staticmethod
    def _interval_for(text: str, floor: float) -> float:
        """这一条要在 chatbox 上停多久：长度算出的 3~5 s 与配置下限取大值。"""
        ratio = min(1.0, len(text) / 120.0)
        base = 3.0 + 2.0 * ratio
        return max(base, floor) if floor > 0 else base

    # ---------- 观测 ----------
    def snapshot(self) -> dict:
        with self._lock:
            ms = list(self.stats.get("req_ms") or [])
            return {
                "active": bool(self.active),
                "published": len(self.published),
                "failed": len(self.failed),
                "sentences": int(self.stats.get("sentences", 0)),
                "inflight": int(self._inflight),
                "retries": int(self.stats.get("retries", 0)),
                "window_echo": int(self.stats.get("window_echo", 0)),
                "window_rejected": int(self.stats.get("window_rejected", 0)),
                "retried_standalone": int(self.stats.get("retried_standalone", 0)),
                "avg_ms": round(sum(ms) / len(ms)) if ms else 0,
                "bubble_chars": len(self._bubble_text),
                "bubble_pairs": len(self._bubble),
                "last": (self.published[-1] if self.published else None),
            }
