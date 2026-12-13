"""模型状态联动：翻译器此刻在干什么 → 一个整数，经 OSC 发给 VRChat 模型。

参数名 `LCSAY_State`，数值见下面的常量；做模型的人照着接动画就行。
这里只管算状态，不碰 Qt 和网络，时间由外面给。
"""

from __future__ import annotations

PARAMETER = "/avatar/parameters/LCSAY_State"

IDLE = 0
LISTENING = 1       # 在听你说话
TRANSLATING = 2     # 说完了，译文还没出来
SENT = 3            # 译文发出去了
SPEAKING = 4        # 正在朗读译文
HEARD = 5           # 听到对方说话
FAILED = 6          # 翻译失败或出错

#: 手动点的动作 / 表情：发 ACT_BASE + 序号。顺序就是数值，做模型的人照着接，只能往后加。
#: (名字, 界面上的叫法)；名字和模型工程里的动画 `Yiyi_<名字>` 一致。
ACT_BASE = 100
ACTS: tuple[tuple[str, str], ...] = (
    ("Idle", "待机"), ("Hi", "你好呀"), ("Ok", "收到"), ("Huh", "啥？"),
    ("Translating", "翻译中"), ("Again", "再说一遍"), ("Love", "比心"), ("Cry", "哭哭"),
    ("Angry", "生气"), ("Shock", "吓一跳"),
    ("Awesome", "太棒了"), ("Sleep", "睡觉"), ("Wink", "眨眼"), ("Recording", "录音中"),
    ("Talk", "说话"), ("Peek", "偷看"), ("Wave", "挥手"), ("Cheer", "欢呼"), ("Clap", "鼓掌"),
    ("Dance", "跳舞"), ("Spin", "转圈"), ("Dizzy", "晕了"), ("Shy", "害羞"), ("Sad", "难过"),
    ("Smug", "得意"), ("Listening", "听着呢"), ("Loading", "加载中"), ("Jump", "跳一下"),
    ("LookAround", "东张西望"), ("Translated", "翻好了"),
)
ACT_S = 6.0         # 点一下做多久

#: 每种瞬时状态亮多久（秒）
HOLD = {LISTENING: 1.2, TRANSLATING: 8.0, SENT: 2.5, HEARD: 2.5, FAILED: 3.0}


class AvatarState:
    def __init__(self) -> None:
        self._until: dict[int, float] = {}
        self._recording = False         # 按键类触发：录着音就算在听
        self._speaking = False
        self._act = (0, 0.0)            # (点的动作数值, 到什么时候)

    def play(self, index: int, now: float) -> None:
        """做一个手动点的动作，盖过翻译状态。"""
        self._act = (ACT_BASE + index, now + ACT_S)

    def _hold(self, state: int, now: float) -> None:
        self._until[state] = now + HOLD[state]

    def _drop(self, *states: int) -> None:
        for state in states:
            self._until.pop(state, None)

    def reset(self) -> None:
        self._until.clear()
        self._recording = self._speaking = False
        self._act = (0, 0.0)

    def phase(self, phase: str, mode: str, now: float) -> None:
        """引擎的定时快照。自动断句（vad）一直在录，只能靠识别出来的字判断在不在听。"""
        recording = phase == "recording" and mode != "vad"
        if self._recording and not recording and phase == "finalizing":
            self._hold(TRANSLATING, now)
        self._recording = recording

    def speaking(self, active: bool) -> None:
        self._speaking = bool(active)

    def event(self, name: str, data: dict, now: float) -> None:
        if name == "caption":
            text = f"{data.get('stable') or ''}{data.get('tentative') or ''}".strip()
            if not text:
                return
            if data.get("final"):
                self._drop(LISTENING)
                self._hold(TRANSLATING, now)
                self._drop(SENT, FAILED)
            else:
                self._hold(LISTENING, now)
                self._drop(SENT, FAILED)
        elif name == "speaker_caption":
            if f"{data.get('stable') or ''}{data.get('tentative') or ''}".strip():
                self._hold(HEARD, now)
        elif name == "published":
            if str(data.get("channel") or "mic") == "mic":
                self._drop(LISTENING, TRANSLATING, FAILED)
                self._hold(SENT, now)
            else:
                self._hold(HEARD, now)
        elif name in ("untranslated", "error"):
            self._drop(LISTENING, TRANSLATING, SENT)
            self._hold(FAILED, now)

    def current(self, now: float) -> int:
        if now < self._act[1]:
            return self._act[0]
        live = {state for state, until in self._until.items() if now < until}
        if FAILED in live:
            return FAILED
        if self._speaking:
            return SPEAKING
        if LISTENING in live:               # 又开口了：盖过上一句的「发出去啦」
            return LISTENING
        if SENT in live:
            return SENT
        if TRANSLATING in live:
            return TRANSLATING
        if self._recording:
            return LISTENING
        if HEARD in live:
            return HEARD
        return IDLE
