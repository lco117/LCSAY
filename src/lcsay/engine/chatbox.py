"""VRChat 气泡：发送、边说边翻、手动修正、「正在输入」。"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from typing import Any

from .. import board, rules
from ..bubble_edit import MIN_GAP_S as EDIT_MIN_GAP_S
from ..bubble_edit import BubbleEdit
from ..chunking import format_pair, format_pending
from ..incr import HELD
from ..outputs import (
    CHATBOX_INPUT,
    LIVE_GAP_S,
    MAX_CHARS,
    ChatboxSender,
    OscConfig,
    live_text,
)
from ..settings import ENGINE_LOCAL, ENGINE_VOLC
from ._base import EngineBase
from ._common import (
    EDIT_JOIN_S,
    LIVE_KEEP_S,
    NOTE_IDLE_S,
    PARTIAL_TIMEOUT_S,
    TYPING_AGAIN_S,
    log,
)


class ChatboxMixin(EngineBase):
    def _send_chatbox(self, text: str, min_interval: float,
                      channel: str = "mic", src: str | None = None,
                      token: object = None, line: int | None = None,
                      page: int = 1, pages: int = 1,
                      sources: tuple[str, ...] = (),
                      late: Callable[[], tuple[str, tuple[str, ...]]] | None = None) -> Any:
        """发一条 chatbox，并把**实际发出去的报文**以 dict 交回去。

        返回的就是 VRChat 侧看到的那一包：地址 `/chatbox/input`，参数
        `[文本, 立即发送, 提示音]`。文本可能已被截到 144 字上限，所以记的是
        发送后的结果，不是调用时想发的内容 —— 界面上「chatbox」那一列要的是
        前者。OSC 关着 / 发送失败时返回 None。

        `late`：等够停留时间、马上要发时再问一次发什么（翻页的最后一页可能又接上了一句）。
        """
        s = self.settings()
        if channel != "mic":
            # 扬声器通道 / 屏幕文字不进 VRChat 气泡：气泡是给别人看的，
            # 把别人的话或界面文字再贴进气泡没有意义，144 字上限也挤不下。
            # 这两条通道的去处是屏幕上的固定窗口。
            # 原句跟着译文走：窗口按它把译文挂到对应的那一行下面
            meta: dict = {"channel": channel}
            if src is not None:
                meta["src"] = src
            if token is not None:
                meta["token"] = token
            if line:
                meta["line"] = line
            roman = self._roman(text, channel)
            if roman:
                meta["roman"] = roman
            source_roman = self._source_roman(src, channel) if src else ""
            if source_roman:
                meta["src_roman"] = source_roman
            if (roman or source_roman) and s.annotate_inline:
                meta["roman_inline"] = True
            self.router.deliver(channel, text, meta)
            return None
        if self.router.has("mic"):
            # 额外的输出端（见 router.OutputSink）：不依赖 OSC 开没开，没人登记就一点开销都没有
            meta = {"channel": "mic"}
            if src is not None:
                meta["src"] = src
            self.router.deliver("mic", text, meta)
        if not self._speech_out(s):
            return None
        sender = self._sender(s)
        self._chat_busy()
        sender.wait_turn(min_interval)
        if self._edit is not None and self._edit.active:
            return HELD
        if late is not None:
            text, sources = late()
        said = text.strip()[:MAX_CHARS]
        sent = sender.send(self._under_board(said))
        self._chat_busy()
        self.stats.record_osc()
        if not sent:
            return None
        if s.send_sound:
            self.chime.play()
        self._screen = (said, time.monotonic())
        # 长句翻页时整句发完才有 published；界面上的气泡要跟着每一页换
        self.emit("chatbox_page", {"text": sent, "page": page, "pages": pages,
                                   "sources": list(sources)})
        return {
            "ts": time.time(),
            "address": CHATBOX_INPUT,
            "args": [sent, True, False],
            "said": said,
        }

    def repeat_last(self) -> bool:
        """把我上一次发进气泡的内容原样再发一遍（气泡会自己消失，对方可能没看到）。

        还有句子在排队、正在手动改气泡、没开气泡输出或还没发过话时不动，返回 False。
        """
        s = self.settings()
        if (not self._speech_out(s) or self._incr.unsent() or self._repeat_lock.locked()
                or (self._edit is not None and self._edit.active)):
            return False
        item = next((x for x in reversed(self.recent)
                     if x.get("channel") == "mic" and x.get("chatbox")), None)
        if item is None:
            return False
        texts = [packet.get("said") or packet["args"][0] for packet in item["chatbox"]]
        sources = (str(item.get("src") or ""),)

        def send(text: str, gap: float) -> object:
            sender = self._sender(s)
            self._chat_busy()
            sender.wait_turn(gap)
            if self._edit is not None and self._edit.active:
                return HELD
            sent = sender.send(self._under_board(text))
            self._chat_busy()
            if sent:
                self.stats.record_osc()
                self._screen = (text, time.monotonic())
                self.emit("chatbox_page", {"text": sent, "page": texts.index(text) + 1,
                                           "pages": len(texts), "sources": list(sources)})
            return sent

        def work() -> None:
            if not self._repeat_lock.acquire(blocking=False):
                return
            try:
                self._incr.replay(texts, send)
            except Exception as exc:  # noqa: BLE001 - 重发失败不能影响别的
                log.warning("重发气泡失败：%s", exc)
            finally:
                self._repeat_lock.release()

        threading.Thread(target=work, name="chatbox-repeat", daemon=True).start()
        return True

    # ---------- 边说边翻 ----------
    def offer_partial(self, channel: str, stable: str, tentative: str) -> None:
        s = self.settings()
        on = s.speaker_partial_translate if channel == "speaker" else s.partial_translate
        if on and channel == "speaker" and self._show_as_is(channel, stable, tentative):
            return
        if s.engine == ENGINE_VOLC and (channel != "mic" or s.translate_enabled):
            self.get_translator(self._incr._variant_for(channel) or s).preconnect()
        if s.engine == ENGINE_LOCAL and not self._local_ready.is_set():
            return                                  # 半句不值得排队等模型
        if on and (channel != "mic" or s.translate_enabled):
            self._partial.offer(channel, stable, tentative)

    def _show_as_is(self, channel: str, stable: str, tentative: str) -> bool:
        """正在说的本来就是我的语言：不用翻，定下来几个字就当译文显示几个字。"""
        said = stable.strip()
        if not said:
            return False
        heard = getattr(self._speaker_rolling, "heard_lang", None)
        lang = heard((stable + tentative).strip()) if heard is not None else ""
        same = self._incr.as_is(channel, said, lang)
        if same is None:
            return False
        self._partial.finish(channel)               # 前几个字听成了外语、已经送去翻的，作废
        self._on_partial_translation(channel, said, same)
        return True

    def finish_partial(self, channel: str) -> None:
        self._partial.finish(channel)
        if channel == "mic":
            self._partial_dst = self._partial_src = ""

    def _translate_partial(self, channel: str, text: str) -> str | None:
        """半句的翻译：单独一个翻译器实例，时限短，不影响定稿那条路。"""
        s = copy.copy(self._incr._variant_for(channel) or self.settings())
        s.timeout_s = min(float(s.timeout_s), PARTIAL_TIMEOUT_S)
        translator = self.get_translator(s, purpose="partial")
        translator.deadline = time.monotonic() + s.timeout_s
        translator.context = self._incr.context_for(channel, s)
        result = translator.translate_window(text)
        return result[1] if result else None

    def _on_partial_translation(self, channel: str, src: str, dst: str) -> None:
        if channel == "mic":
            self._partial_dst = dst
            self.show_live_asr(self._partial_src or src)
        self.emit("partial_translation", {"channel": channel, "src": src, "dst": dst})

    def show_live_asr(self, partial: str) -> None:
        """麦克风还在说：把正在说的话刷进气泡，说一点刷一点（默认开）。

        开了边说边翻且译文已经出来：排成「译文 (正在说的原文)」，两边一起更新；
        译文还没出来、或没开边说边翻：原文先按同样的排法放好（默认「(原文)」），
        说完由整句的译文覆盖。
        """
        s = self.settings()
        self._partial_src = partial
        if partial.strip():
            self._chat_busy()                        # 正在说话：看板让开
        if self._incr.unsent():
            return                                  # 前面的话还在排队：半句不许插到它们前头
        draft = self._partial_dst if s.partial_translate else ""
        raw_on = bool(getattr(s, "live_chatbox", True))
        if getattr(s, "rules_enabled", False) and partial.strip() and (draft or raw_on):
            # 半句也会发进气泡，同样过一遍规则，免得不该发的先露出来
            plan = rules.plan(rules.clean(s.rules), partial)
            partial = plan.src
            if draft:
                draft = plan.finish(draft) or ""
                if not draft:
                    self.emit("chatbox_live", {"text": ""})
                    return
        if not partial.strip() or not (draft or raw_on):
            self.emit("chatbox_live", {"text": ""})       # 气泡里这会儿不放识别内容
            return
        if self._edit is not None and self._edit.active:
            return
        sent, at = self._screen
        age = time.monotonic() - at
        above = sent if sent and age < LIVE_KEEP_S else ""
        if draft:
            pair = format_pair(draft, partial.strip(), bool(s.show_source), "",
                               bool(getattr(s, "source_first", False)))
        elif s.translate_enabled:
            # 译文还没来：照成句的排法先把原文放进它的位置，译文到了原文不用挪窝
            pair = format_pending(partial, bool(s.show_source),
                                  bool(getattr(s, "source_first", False)))
        elif getattr(s, "bubble_template", ""):
            pair = format_pair(partial, partial, bool(s.show_source))
        else:
            pair = partial.strip()
        if not pair:
            self.emit("chatbox_live", {"text": ""})       # 只发译文、译文还没来：不动气泡
            return
        room, _lines = board.room(self.board_above, MAX_CHARS)     # 看板一直留着：先扣掉它的字
        text = live_text(pair, above, limit=room, ellipsis=False)
        if above and not text.startswith(above) and age < float(s.min_interval_s):
            return                          # 放不下上一条译文时，先让它停够时间再盖掉
        text = shown = self._under_board(text[:MAX_CHARS])
        # 首页气泡放的就是发给 VRChat 的这一串字，一个字符都不差（不发气泡时就是「本来会发」的）
        if not self._speech_out(s):
            self.emit("chatbox_live", {"text": shown})
            return
        sender = self._sender(s)
        sender.live_gap = float(getattr(s, "live_chatbox_gap_s", LIVE_GAP_S))
        if sender.live(text):
            self.emit("chatbox_live", {"text": shown})

    def clear_chatbox(self) -> None:
        """清掉 VRChat 头顶的气泡。正在修正的那次按删空收尾，别把原文又发回去。"""
        self.end_bubble_edit("")
        self._chat_busy()
        self._incr.forget_bubble()
        self._partial_dst = self._partial_src = ""
        s = self.settings()
        if s.osc_enabled:
            self._sender(s).clear()
        self._screen = ("", 0.0)

    @staticmethod
    def _speech_out(s) -> bool:
        """我说的话（原文 / 译文）要不要进 VRChat 气泡。看板另有自己的开关。"""
        return bool(s.osc_enabled and getattr(s, "osc_translation", True))

    # ---------- 气泡看板 ----------
    def _chat_busy(self) -> None:
        """聊天框刚被说话这边用过。"""
        self._chat_at = time.monotonic()

    def board_ready(self, resume_s: float) -> bool:
        """说话那边已经空了 `resume_s` 秒，聊天框可以还给看板。"""
        if not getattr(self.settings(), "osc_translation", True):
            return True                             # 说话不进气泡：看板不用让
        if self._edit is not None and self._edit.active:
            return False
        return not self._incr.unsent() and time.monotonic() - self._chat_at >= resume_s

    def show_board(self, text: str) -> bool:
        s = self.settings()
        return bool(getattr(s, "osc_board", True)) and self._put_board(text)

    def _put_board(self, text: str) -> bool:
        s = self.settings()
        if not s.osc_enabled or not self._sender(s).board(text):
            return False
        self._incr.forget_bubble()                  # 下一句译文别接在看板内容后面
        self._screen = ("", 0.0)
        self.emit("chatbox_live", {"text": text})   # 首页气泡跟着换
        return True

    def _under_board(self, said: str) -> str:
        """要发的这句话上面放上看板（没开「看板留着」时原样）。"""
        whole = board.stack(self.board_above, said) if self.board_above else said
        self._stacked = self.board_above if whole != said else ""
        return whole

    def refresh_above(self) -> bool:
        """气泡里还是刚才那句话：只把它上面的看板换成现在的内容（时间、歌名在变）。"""
        s = self.settings()
        said, _at = self._screen
        if (not said or self._partial_src or self._stacked == self.board_above
                or not self._speech_out(s) or self._incr.unsent()
                or (self._edit is not None and self._edit.active)):
            return False
        before = self._stacked
        text = self._under_board(said)
        if not before and not self._stacked:        # 还是放不下：没有变化，不用重发
            return False
        if not self._sender(s).board(text):
            self._stacked = before
            return False
        self.emit("chatbox_live", {"text": text})
        return True

    def show_note(self, text: str) -> bool:
        """插件要放进气泡的字。翻译、打字或修正正占着气泡时返回 False，由调用方过会儿再试。"""
        if self._typing_lit or not self.board_ready(NOTE_IDLE_S) or not self._put_board(text):
            return False
        self._chat_busy()                           # 看板和别的插件等它停一会儿再换
        return True

    def clear_board(self) -> None:
        s = self.settings()
        if s.osc_enabled:
            self._sender(s).clear()
        self.emit("board_cleared", {})

    # ---------- 手动修正气泡 ----------
    def begin_bubble_edit(self, text: str) -> None:
        """开始改屏幕上那条：麦克风道的新结果先扣住，改的内容持续刷到 chatbox。"""
        old = self._edit
        if old is not None:
            old.finish(old.text)
            old.join(EDIT_JOIN_S)
        self._incr.hold()

        def send(content: str) -> None:
            s = self.settings()
            if self._speech_out(s):
                sender = self._sender(s)
                self._chat_busy()
                sender.wait_turn(EDIT_MIN_GAP_S)
                if content.strip():
                    sender.refresh(self._under_board(content))
                else:
                    sender.clear()

        def done(content: str, timed_out: bool) -> None:
            if not content.strip():
                self._partial_dst = self._partial_src = ""
                self._screen = ("", 0.0)
            if self._edit is edit:
                self._incr.release()
            self.emit("bubble_edit_done", {"text": content, "timed_out": timed_out})

        edit = self._edit = BubbleEdit(text, send, done)

    def update_bubble_edit(self, text: str) -> None:
        if self._edit is not None:
            self._edit.update(text)

    def end_bubble_edit(self, text: str | None) -> None:
        if self._edit is not None:
            self._edit.finish(text)

    def _typing(self, active: bool, again: bool = False) -> None:
        """点亮/熄灭 chatbox 的「正在输入」提示。

        提前点亮（ASR 一出字就发）能让玩家先看到一个提示气泡，而不是盯着空白等
        翻译回来。两个开关：osc_enabled（总闸）+ typing_indicator（独立开关）。
        同一个状态重复发是幂等的，但这里还是记了 _typing_lit，避免每句都发一包；
        `again`：亮着的再发一遍，免得过一会儿自己灭了。
        """
        if not active and self._typing_box:     # 说的那句翻完了，可打字框里还在打
            return
        s = self.settings()
        on = self._speech_out(s) and bool(getattr(s, "typing_indicator", True))
        if not on and (active or not self._typing_lit):     # 亮着的那盏关掉开关后也要灭
            return
        now = time.monotonic()
        if bool(active) == self._typing_lit and not (
                again and active and now - self._typing_at >= TYPING_AGAIN_S):
            return
        try:
            self._sender(s).typing(bool(active))
            self._typing_lit, self._typing_at = bool(active), now
        except Exception as exc:                # 提示发不出去不能连累主链路  # noqa: BLE001
            log.debug("typing 指示发送失败：%s", exc)

    def set_typing(self, active: bool) -> None:
        """是不是正在打字：让对方看到「正在输入」。打字期间界面每隔一会儿就叫一次。"""
        self._typing_box = bool(active)
        self._typing(active, again=True)

    def _sender(self, s) -> ChatboxSender:
        key = (s.osc_host, int(s.osc_port))
        if self._osc is None or self._osc_key != key:
            self._osc = ChatboxSender(OscConfig(host=s.osc_host, port=int(s.osc_port)))
            self._osc_key = key
        return self._osc
