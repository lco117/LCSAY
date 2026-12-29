"""认人：声纹比对、分人、声纹库，以及手动标记。

规则（在实录上定下来的）：
- 每人存多条声纹，不压成平均值（喊叫、换语言都是同一个人的不同样子）；得分取最像的两条的均值。
- 够像且明显胜过第二名才认；很不像才当新人；中间地带什么都不标。
- 同一个声音出现第二次才给编号、在界面上显示。
- 多人句里切出来的单人段只拿去匹配已经编号的人，从不自动写进声纹。
- 回填只补原来没标的，从不改已有的标记。
- 名牌上看到的名字和声纹记成同一个人：同一个声音最近几句多半都对上同一个名字（至少两句），
  这个声音就归他。
- 亮着好几块名牌、两边又对不上时听声纹的，声纹也说不准就不标：说话的人离得近，自己的名牌常在
  画面外，亮着的是他身后开着麦的人。聊得久了总会零星撞上几次，所以只看最近几句，不一直累加。
- 从头到尾只亮着一块名牌时听名牌的，除非这个声音早就一再证实是另一个人。
- 房间里只有我和另一个人时，听到的就算他说的（`only`）。世界里的视频、NPC 也会出声，所以只标名字，
  不当证据也不收样本；他的声音熟了以后，完全不像他的会撤掉。
- 声纹样本要名牌和声音都对得上才自动收：头一条要有两句是同一个声音、又都对上他的名牌（只看到
  一次不算，牌子亮着的未必就是说话的人）；只凭声音认出来的句子，这个声音没被名牌一再证实过就
  不收。有别人插话的、太短的句子从不收。
- 收错的样本会挑出来扔掉（和他别的样本不像、名牌也证实不了），因为它认出来的句子重新认。
- 名牌上看到的、用户指认的句子是证据，存在历史里。当初认错了也不要紧：哪条声纹、哪一句，证据
  多半说是另一个人的，就改归那个人（`settle`）。用户指认的从不自动改。
"""

from __future__ import annotations

import base64
import logging
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .history_store import RATE, HistoryStore, pack_vec, unpack_vec
from .voiceprint import (
    MIN_PIECE_S,
    OTHER_MAX,
    OVERLAP_MAX,
    STATUS_MULTI,
    STATUS_SHORT,
    Analysis,
    Span,
    VoiceModels,
    is_aside,
)

log = logging.getLogger("speakers")

# 够像（JOIN）且领先第二名够多（MARGIN）才自动归到已有的人；中间地带（NEW_BELOW～JOIN）
# 一律当存疑：不标人、不上色。宁可漏标，不要标错。
# 在 855 句自动标的录音上量过：得分 0.50～0.55 的有 24% 其实和别的人一样像，
# 0.55～0.60 有 10%，0.60 以上只剩 3% 以下
NEW_BELOW = 0.35
#: 两档：safe（宁可漏标）要够像且领先够多；more（多标一点）是旧版的宽松线
TIERS = {"safe": (0.60, 0.10), "more": (0.50, 0.05)}
NEW_AFTER_MAX = 10
PILE_MAX = 12                          # 一场里同时攒着的「候选新人」最多几堆
PILE_KEEP = 8                          # 每堆最多留几句（够建人就用不着更多）
_tier: dict[str, Any] = {"mode": "safe", "new_after": 3, "scale": 1.0, "named_only": False}


def configure(mode: object, new_after: object, scale: float = 1.0,
              named_only: bool = False) -> None:
    """说话人识别设置变了就调一次：认人松紧、新声音要攒几句才编号、声纹模型的得分偏移、
    是不是只要有名字的声音（没名字的不建、也不比）。"""
    _tier["named_only"] = bool(named_only)
    _tier["scale"] = float(scale)
    _tier["mode"] = mode if mode in TIERS else "safe"
    try:
        _tier["new_after"] = max(1, min(NEW_AFTER_MAX, int(new_after)))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        _tier["new_after"] = 3


#: 房间里现在有谁（名字集合）；None = 没读房间名单，不做这层限制


def _nobody_known() -> set[str] | None:
    return None


_presence: Callable[[], set[str] | None] = _nobody_known


def set_presence(provider: Callable[[], set[str] | None]) -> None:
    global _presence
    _presence = provider


def thresholds() -> tuple[float, float]:
    """(够像的下限, 领先第二名的最小差距)。"""
    join, margin = TIERS[str(_tier["mode"])]
    return join * float(_tier["scale"]), margin


def new_below() -> float:
    """低于这个分数才算「谁都不像」，可以当新的人。"""
    return NEW_BELOW * float(_tier["scale"])


def same_voice() -> float:
    """两句的声纹至少这么像，才当是同一个声音。"""
    return SAME * float(_tier["scale"])


AUTO_PRINTS, MANUAL_PRINTS = 8, 24
REPLACE_ABOVE = 0.8                     # 自动声纹满了：只替换掉和新的几乎一样的那条
LIB_SECONDS, LIB_LINES = 15.0, 3        # 说得够多的声音自动进声纹库
CLIP_MAX_S = 8.0
SHOW_LINES = 2
STATUS_UNSURE = "unsure"
HOW_TAG = "tag"                         # 这句是看名牌认出来的
HOW_ROOM = "room"                       # 房间里没有别人，这句才算他的
ROOM_LEARN_S = 4.0                      # 这样标上的，说满这么多秒的长句子才收成他的样本
TAG_VOTES = 2                           # 一个声音和同一个名字对上几次，才算是他的声音
WRONG_VOTES = 3                         # 已经认得的声音，和另一个名字对上几次，才算当初认错了
VOTE_LINES = 10                         # 只看这个声音最近几句，而且多半都得对上
#: 声纹和名牌合着看：像到 `LEAN` 就能和名牌互相印证（单凭声音还不够）；连 `UNLIKE` 都没有，就不是
#: 名牌上那个人的声音。实录里同一个人的句子都在 0.41 以上，不同的人 95% 在 0.27 以下
LEAN, UNLIKE = 0.42, 0.25
#: 拿证据对声纹时用：实录里不同的人 99% 在这以下，同一个人多半在这以上
SAME = 0.50
MANUAL_VOTES = 3                        # 用户指认一句，抵名牌上看到几句
#: 单凭声音认出来的句子，要像到这么多、领先第二名这么多，才收成样本
LEARN, LEARN_LEAD = 0.65, 0.15
#: 两句至少这么像，才拿来互相证明是同一个声音。实录里不同的人 99.9% 在这以下，同一个人九成在这以上
SURE = 0.59
#: 一条样本和他其余样本的相似度，中位数在这以下就是收错了（至少有这么多条其余的才判断）
ODD, ODD_REST = 0.53, 2
SOLID_PRINTS = 3                        # 样本有这么多条，才敢说「这不是他的声音」
PROOF_LINES = 800                       # 对证据时看最近这么多句
ROOM_LINES = 60                         # 两个人的房间里，往回看这么多句找同一个声音
#: 两个人的房间里，声音和他的样本连这么像都没有，就是视频、NPC 在说。实录里别人的声音 97% 在这以下，
#: 他自己的只有 3%；一条样本就够比，所以他的牌子亮过两句以后就分得开
ROOM_UNLIKE = 0.33
NEW_PERSON = -1                         # assign() 里表示「新建一个人」

#: 按编号轮着用的人物颜色（深浅两套主题上都看得清）。
#: 蓝色留给「我」，别人从绿色起
COLORS = ("#2fb67f", "#e8953a", "#c466a8", "#e0605f", "#8d7ce8", "#d9c04a", "#e583a6", "#9aa83a")


def color_for(number: int) -> str:
    return COLORS[(max(1, int(number)) - 1) % len(COLORS)]


def encode_vec(vec: np.ndarray | None) -> str:
    data = pack_vec(vec)
    return "" if data is None else base64.b64encode(data).decode("ascii")


def decode_vec(text: str) -> np.ndarray | None:
    return unpack_vec(base64.b64decode(text)) if text else None


def make_part(span: Span) -> dict:
    return {"s": span.start, "e": span.stop, "kind": span.kind,
            "seconds": round(span.seconds, 2), "person": None, "how": "", "text": "",
            "vec": encode_vec(span.vec)}


def talkers(parts: list[dict]) -> list[int]:
    """切开的各段里认出了谁，按先后；别人说着、只在旁边应了一两声的不算。"""
    said: dict[int, float] = {}
    for part in parts:
        if part.get("person"):
            said[part["person"]] = said.get(part["person"], 0.0) + float(part.get("seconds") or 0.0)
    most = max(said.values(), default=0.0)
    return [pid for pid, seconds in said.items() if not is_aside(most, seconds)]


def score(prints: list[np.ndarray], vec: np.ndarray) -> float:
    best = sorted((float(p @ vec) for p in prints), reverse=True)[:2]
    return sum(best) / len(best) if best else -1.0


def _rank(voices: dict[int, list[np.ndarray]],
          vec: np.ndarray) -> tuple[int | None, float, float]:
    ranked = sorted(((score(prints, vec), pid) for pid, prints in voices.items()), reverse=True)
    if not ranked:
        return None, -1.0, -1.0
    return ranked[0][1], ranked[0][0], ranked[1][0] if len(ranked) > 1 else -1.0


def _unlike(prints: list[np.ndarray], vec: np.ndarray) -> bool:
    """这个人的样本够多了，这句却一点都不像他。"""
    return len(prints) >= SOLID_PRINTS and score(prints, vec) < UNLIKE * float(_tier["scale"])


def _stranger(prints: list[np.ndarray], row: dict) -> bool:
    """两个人的房间里：这句是不是视频、NPC 说的（他的声音已经知道了，听着却不是）。"""
    vec = unpack_vec(row["vec"])
    if vec is None or not prints:
        return False
    if row["status"] == STATUS_SHORT:           # 太短的声纹不准，照一般的标准
        return _unlike(prints, vec)
    return score(prints, vec) < ROOM_UNLIKE * float(_tier["scale"])


@dataclass
class AssignResult:
    person: int | None
    enriched: bool = False
    why: str = ""                       # 没能记住声音的原因：multi | short | noaudio | nomodel
    backfilled: int = 0
    # 以下是撤销要用的：改的是哪句哪段、原来标的是谁
    line: int = 0
    part: int | None = None
    before: int | None = None
    before_how: str = ""
    created: bool = False               # 这个人是这次标记时新建的
    was_library: bool = False
    dropped: int = 0                    # 原来那个人因此撤掉的声纹条数
    moves: Moves = field(default_factory=lambda: Moves())   # 因此改归别人的声纹和句子


@dataclass
class Moves:
    """改归了别人的：原来是谁的、现在是谁的，撤销时照着放回去。"""

    #: (句号, 原来的人, 现在的人（None = 不标了）, 原来怎么认出来的, 原来的得分)
    lines: list[tuple[int, int, int | None, str, float | None]] = field(default_factory=list)
    #: (声纹编号, 原来的人, 现在的人)
    prints: list[tuple[int, int, int]] = field(default_factory=list)


class _Proofs:
    """确定是谁说的那些声音：名牌上看到的算一票，用户指认的算 `MANUAL_VOTES` 票。"""

    def __init__(self, items: list[tuple[int, int, int, np.ndarray]]) -> None:
        """每条：(句号, 人, 几票, 声纹)。"""
        self._lines = np.array([item[0] for item in items], dtype=np.int64)
        self._people = np.array([item[1] for item in items], dtype=np.int64)
        self._votes = [item[2] for item in items]
        self._vecs = np.stack([item[3] for item in items]) if items else None

    def near(self, vec: np.ndarray, least: float | None = None) -> Counter[int]:
        """听着和 `vec` 是同一个声音的，各人有几票。`least`：至少多像。"""
        out: Counter[int] = Counter()
        line = same_voice() if least is None else least
        if self._vecs is not None:
            for at in np.flatnonzero(self._vecs @ vec >= line):
                out[int(self._people[at])] += self._votes[at]
        return out

    def backs(self, pid: int, vec: np.ndarray, votes: int = TAG_VOTES) -> bool:
        """这个声音一再和 `pid` 对上过（至少 `votes` 票），而且很少对上别人。"""
        got = self.near(vec, SURE * float(_tier["scale"]))
        mine = got.pop(pid, 0)
        return mine >= votes and mine >= 2 * max(got.values(), default=0)

    def likeness(self, pid: int, vec: np.ndarray, besides: int = 0) -> float:
        """和 `pid` 的证据平均有多像；`besides` 那一句不算。"""
        if self._vecs is None:
            return -1.0
        his = (self._people == pid) & (self._lines != besides)
        return float((self._vecs[his] @ vec).mean()) if his.any() else -1.0

    def owner(self, pid: int, line: int, vec: np.ndarray, least: int = TAG_VOTES) -> int | None:
        """第 `line` 句的声音记在 `pid` 名下，其实是谁的。没有更站得住的人就是 None。"""
        votes = self.near(vec)
        mine = votes.pop(pid, 0)
        if not votes:
            return None
        other, got = votes.most_common(1)[0]
        if got < least or got < 2 * mine:
            return None
        # 同一个声音两边都有几句时，像的程度差不多：不要求比原来那个人更像
        like, before = self.likeness(other, vec), self.likeness(pid, vec, line)
        return other if like >= same_voice() and like > before - 0.05 else None


class _Pile:
    """一堆还没编号的声音：互相够像的几句，攒够了才算一个新的人。"""

    def __init__(self) -> None:
        self.lines: list[int] = []
        self.vecs: list[np.ndarray] = []
        self.clips: list[np.ndarray] = []
        self.seconds: list[float] = []

    def add(self, line: int, vec: np.ndarray, clip: np.ndarray, seconds: float) -> None:
        self.lines.append(line)
        self.vecs.append(vec)
        self.clips.append(clip)
        self.seconds.append(seconds)
        if len(self.lines) > PILE_KEEP:
            for part in (self.lines, self.vecs, self.clips, self.seconds):
                part.pop(0)

    def drop(self, line: int) -> None:
        if line in self.lines:
            at = self.lines.index(line)
            for part in (self.lines, self.vecs, self.clips, self.seconds):
                part.pop(at)

    def centroid(self) -> np.ndarray:
        mean = np.mean(self.vecs, axis=0)
        return mean / max(1e-9, float(np.linalg.norm(mean)))


#: 本场的候选堆：只放内存，不落盘；换会话（键不同）就用不上了
_PILES: dict[str, list[_Pile]] = {}
#: 每个声音的哪几句和谁的名牌对上了（人 → 句号 → 名字），只放内存
_VOTES: dict[int, dict[int, str]] = {}


def forget_piles() -> None:
    """换了声纹模型：攒着的候选堆是旧模型的向量，全部作废。"""
    _PILES.clear()
    _VOTES.clear()


class SpeakerBook:
    def __init__(self, store: HistoryStore) -> None:
        self.store = store

    # ---------- 比对 ----------
    def _candidates(self, session: str, shown_only: bool,
                    anyone: bool = False) -> dict[int, list[np.ndarray]]:
        """可比对的人：声纹库里的，加上本场出现过的。`anyone`：不管现在在不在房间里。"""
        here = None if anyone else _presence()
        # 绑了 VRChat 名字的人：房间里没有他，就不可能是他（哪怕音色一样）
        people = {p["id"]: p for p in self.store.people()
                  if (p["library"] or p["session"] == session)
                  and (p["name"] or p["vrc"] or not _tier["named_only"])
                  and not (here is not None and p.get("vrc") and p["vrc"] not in here)}
        out: dict[int, list[np.ndarray]] = {}
        for row in self.store.prints():
            person = people.get(row["person"])
            if person is None or (shown_only and not person["number"]):
                continue
            vec = unpack_vec(row["vec"])
            if vec is not None:
                out.setdefault(person["id"], []).append(vec)
        return out

    def rank(self, session: str, vec: np.ndarray,
             shown_only: bool = False) -> tuple[int | None, float, float]:
        """(最像的人, 他的得分, 第二名得分)。"""
        return _rank(self._candidates(session, shown_only), vec)

    def match(self, session: str, vec: np.ndarray) -> tuple[int | None, float]:
        """只匹配：在已经编号的人里找，够把握才返回。"""
        pid, best, second = self.rank(session, vec, shown_only=True)
        join, margin = thresholds()
        ok = best >= join and best - second >= margin
        return (pid if ok else None), best

    # ---------- 声纹 ----------
    def add_print(self, pid: int, vec: np.ndarray, audio: np.ndarray, *, source: str,
                  session: str, line: int, start: int = 0, stop: int = 0,
                  seconds: float = 0.0) -> bool:
        mine = [r for r in self.store.prints(pid) if r["source"] == source]
        cap = AUTO_PRINTS if source == "auto" else MANUAL_PRINTS
        if len(mine) >= cap:
            sims = [float(v @ vec) if (v := unpack_vec(r["vec"])) is not None else -1.0
                    for r in mine]
            nearest = int(np.argmax(sims))
            if source == "auto" and sims[nearest] <= REPLACE_ABOVE:
                return False                  # 差异大的老样本更有价值
            self.store.delete_print(mine[nearest]["id"])
        self.store.add_print(pid, vec, source=source, session=session, line=line, start=start,
                             stop=stop, seconds=seconds, clip=audio[:int(CLIP_MAX_S * RATE)])
        return True

    def _promote(self, pid: int) -> None:
        person = self.store.person(pid)
        if person is None or person["library"] or not person["number"]:
            return
        lines, seconds = self.store.person_totals(pid)
        if lines >= LIB_LINES and seconds >= LIB_SECONDS:
            self.store.set_library(pid)

    # ---------- 自动分人 ----------
    def observe(self, line: int, analysis: Analysis, audio: np.ndarray) -> list[int]:
        """一句定稿的扬声器音频。返回界面上需要（重新）打标签的句号。"""
        row = self.store.line(line)
        if row is None:
            return []
        if (analysis.status == STATUS_SHORT or analysis.aside) and analysis.vec is not None:
            # 短句的、旁边有人应声的，声纹不可靠：只对已经编号的人，不建新人、不写声纹
            pid, best = self.match(row["session"], analysis.vec)
            if pid is not None:
                # 留着声纹：以后发现认错了，才改得过来。状态也留着，这种句子不拿来证明声音
                self.store.update_line(line, person=pid, how="auto", status=STATUS_SHORT,
                                       score=best, vec=pack_vec(analysis.vec))
                return [line]
        if analysis.status or analysis.vec is None:
            self.store.update_line(line, status=analysis.status, vec=pack_vec(analysis.vec))
            return []
        session, vec = row["session"], analysis.vec
        pid, best, second = self.rank(session, vec)
        join, margin = thresholds()
        if pid is not None and best >= join and best - second >= margin:
            pass
        else:
            # 没把握认成谁：先不标、不上色；和谁都不像的、彼此又相近的攒到几句才建新人
            self.store.update_line(line, status=STATUS_UNSURE, score=best, vec=pack_vec(vec))
            if best >= new_below() or _tier["named_only"] or not analysis.clean:
                return []       # 有点像某个人又拿不准、或者混着别人的声音：不标，也不当新人攒
            return self._pile(row, vec, audio, analysis.seconds, join)
        assert pid is not None
        self.store.update_line(line, person=pid, how="auto", status="", score=best,
                               vec=pack_vec(vec))
        if analysis.clean and self._may_learn(pid, vec, best, second):
            self.add_print(pid, vec, audio, source="auto", session=session, line=line,
                           seconds=analysis.seconds)
        person = self.store.person(pid) or {}
        changed: list[int] = []
        if person.get("number"):
            changed = [line]
        elif self.store.person_totals(pid)[0] >= SHOW_LINES:
            self.store.show_person(pid)
            changed = [r["id"] for r in self.store.lines(session) if r["person"] == pid]
        self._promote(pid)
        return changed

    def _may_learn(self, pid: int, vec: np.ndarray, best: float, second: float) -> bool:
        """单凭声音认出来的一句，能不能再收成他的样本。认错一次就收，之后只会越认越错。"""
        if best < LEARN * float(_tier["scale"]) or best - second < LEARN_LEAD:
            return False
        person = self.store.person(pid) or {}
        # 没绑名牌的声音只有声音可比；绑了的，这个声音得一再对上过他的名牌（或者用户指认过）
        return not person.get("vrc") or self._proofs().backs(pid, vec)

    def _pile(self, row: dict, vec: np.ndarray, audio: np.ndarray, seconds: float,
              join: float) -> list[int]:
        """没认出来的一句：和本场攒着的候选堆比，够像就并进去，攒够了就建新人并回头补标。"""
        piles = _PILES.setdefault(row["session"], [])
        mine = None
        for pile in piles:
            if float(pile.centroid() @ vec) >= join:
                mine = pile
                break
        if mine is None:
            if len(piles) >= PILE_MAX:
                piles.pop(0)                      # 最旧的那堆没等到同伴，放弃
            mine = _Pile()
            piles.append(mine)
        mine.add(row["id"], vec, audio[:int(CLIP_MAX_S * RATE)], seconds)
        if len(mine.lines) < int(_tier["new_after"]):
            return []
        piles.remove(mine)
        session = row["session"]
        told = {line: got["person"] for line in mine.lines
                if (got := self.store.line(line)) and got["person"]
                and got["how"] in ("manual", HOW_TAG)}
        # 这堆里有几句已经知道是谁了：这个声音就是他，不另建一个「声音 N」
        pid = self._whose(told, mine.centroid()) or self.store.new_person(session)
        for line, member, clip, secs in zip(mine.lines, mine.vecs, mine.clips, mine.seconds,
                                            strict=True):
            if told.get(line, pid) != pid:
                continue                        # 这一句说好了是别人
            if line not in told and (self.store.line(line) or {}).get("how") != HOW_ROOM:
                self.store.update_line(line, person=pid, how="auto", status="",
                                       score=float(mine.centroid() @ member),
                                       vec=pack_vec(member))
            self.add_print(pid, member, clip, source="auto", session=session, line=line,
                           seconds=secs)
        self.store.show_person(pid)
        self._promote(pid)
        return list(mine.lines)

    def _whose(self, told: dict[int, int], voice: np.ndarray) -> int | None:
        """攒起来的这个声音里有几句（句号 → 人）知道是谁：就算他的。只有一句名牌这么说、
        又和他已有的声音不像时不算，那句可能是标错了。"""
        if not told:
            return None
        pid, count = Counter(told.values()).most_common(1)[0]
        prints = [v for r in self.store.prints(pid) if (v := unpack_vec(r["vec"])) is not None]
        manual = any((self.store.line(line) or {}).get("how") == "manual" for line in told)
        sure = (count >= TAG_VOTES or manual
                or (bool(prints) and score(prints, voice) >= SURE * float(_tier["scale"])))
        return pid if sure else None

    # ---------- 名牌 ----------
    def judge(self, line: int, name: str, lit: Collection[str], vec: np.ndarray | None,
              alone: bool = False) -> str:
        """名牌说这句是 `name`（空的 = 名牌也拿不准），合着声纹看到底是谁；拿不准返回空的。
        `lit`：方向对得上、牌子亮着的人；`vec`：这句的声纹。`alone`：从头到尾只亮着他一块牌子，这时
        听名牌的；只有他的声音早就熟了、这句又完全不像，才不算他说的。"""
        row = self.store.line(line)
        if row is None or vec is None:
            return name
        names = {p["id"]: p["vrc"] for p in self.store.people() if p["vrc"]}
        scale, margin = float(_tier["scale"]), thresholds()[1]
        like = {names[pid]: score(prints, vec)
                for pid, prints in self._candidates(row["session"], False).items() if pid in names}
        mine = like.pop(name, None)
        unlike = mine is not None and mine < UNLIKE * scale
        if alone:
            return "" if self._not_his(name, vec) and not row["person"] else name
        if row["person"]:                       # 单凭声音就认出来了，听谁的由 `tag` 定
            return "" if unlike else name
        ranked = sorted(((value, who) for who, value in like.items()), reverse=True)
        best, other = ranked[0] if ranked else (-1.0, "")
        rest = max(ranked[1][0] if len(ranked) > 1 else -1.0, mine if mine is not None else -1.0)
        if best >= LEAN * scale and best - rest >= margin:
            return other if other in lit else ""    # 听着像他：他的牌子也亮着才算
        return "" if unlike else name

    def _voices(self, pid: int) -> list[np.ndarray]:
        """他的全部样本。"""
        return [v for r in self.store.prints(pid) if (v := unpack_vec(r["vec"])) is not None]

    def _not_his(self, name: str, vec: np.ndarray | None) -> bool:
        """`name` 的样本已经够多，这句却一点都不像他：亮着的是他的牌子，说话的是别人。"""
        owner = self.store.person_by_vrc(name) if vec is not None else None
        return owner is not None and vec is not None and _unlike(self._voices(owner["id"]), vec)

    def _owner(self, name: str) -> dict | None:
        """这个 VRChat 名字是谁。用户自己起过同样名字、还没绑的，顺手绑上。"""
        owner = self.store.person_by_vrc(name)
        if owner is not None and not owner["vrc"]:
            self.store.set_vrc(owner["id"], name)
        return owner

    def only(self, line: int, name: str, audio: np.ndarray | None = None) -> list[int]:
        """说这句时房间里除了我只有 `name`：声音没认出是谁，就算他说的。返回要重新打标签的句号。

        世界里的视频、NPC 也会出声，所以不当名牌那样的证据；知道他的声音以后（说话时他的牌子
        亮着，对上过两句），听着不像他的就不标。`audio`：开着说话人识别时给，说得够长的句子收成他的样本。"""
        row = self.store.line(line)
        if row is None or row["channel"] != "speaker" or row["how"] in ("manual", HOW_TAG):
            return []
        voice = self.store.person(row["person"]) if row["person"] else None
        if voice is not None and (voice["name"] or voice["vrc"]):
            if voice["vrc"] == name:            # 声音、房间都说是他
                self._learn_alone(voice["id"], row, audio)
            return []
        owner = self._owner(name)
        if owner is not None and _stranger(self._voices(owner["id"]), row):
            return []
        pid = owner["id"] if owner else self.store.new_tagged_person(name, row["session"])
        self.store.update_line(line, person=pid, how=HOW_ROOM, score=None,
                               status="" if row["status"] == STATUS_UNSURE else row["status"])
        self._learn_alone(pid, row, audio)
        return [line]

    def _learn_alone(self, pid: int, row: dict, audio: np.ndarray | None) -> None:
        """两个人的房间里的一句长句子：收成他的样本。

        头一条要这个声音说话时他的牌子亮过：视频、NPC 说得再多，牌子也不会亮。没开看名牌的
        就只标名字、不收。以后的只收和已有样本是同一个声音的。短的、几个人一起说的、声音没认准的都不收。"""
        vec = unpack_vec(row["vec"])
        if (audio is None or vec is None or float(row["seconds"] or 0) < ROOM_LEARN_S
                or row["status"] not in ("", STATUS_UNSURE)
                or any(r["line"] == row["id"] for r in self.store.prints(pid))):
            return
        prints = self._voices(pid)
        like = max((float(v @ vec) for v in prints), default=-1.0)
        if prints:
            alike = like >= same_voice()
        else:
            alike = any(
                (v := unpack_vec(r["vec"])) is not None and float(v @ vec) >= same_voice()
                for r in self.store.heard_lines(ROOM_LINES)
                if r["person"] == pid and r["how"] == HOW_TAG and r["id"] != row["id"])
        if alike:
            self.add_print(pid, vec, audio, source="auto", session=row["session"],
                           line=row["id"], seconds=float(row["seconds"]))

    def tag(self, line: int, name: str, seen: bool, audio: np.ndarray | None = None,
            lit: Collection[str] = (), alone: bool = False) -> list[int]:
        """名牌说这句是 `name` 说的：记进历史，和声纹认出的人合成一个。返回要重新打标签的句号。

        用户指认过的不动；声音已经认出是谁的，听声纹的。`seen`：能拿来证明这个声音是他（凭声音
        猜的、一直亮着的牌子都不能）。`audio`：开着说话人识别时给，这句可以当他的声纹。
        `alone`：从头到尾只有他一块牌子亮着，这时听名牌的（声音完全不像他的除外）。
        """
        row = self.store.line(line)
        if (row is None or row["channel"] != "speaker" or row["how"] == "manual"
                or row["status"] == STATUS_MULTI):      # 几个人一起说的，不算在一个人头上
            return []
        # 只因为房间里没有别人标上的，不是声音认出来的
        voice = (self.store.person(row["person"])
                 if row["person"] and row["how"] != HOW_ROOM else None)
        vec, mistaken = unpack_vec(row["vec"]), False
        owner = self._owner(name)
        if voice is not None:
            known = bool(voice["vrc"] or voice["name"])
            same = owner is not None and voice["id"] == owner["id"]
            if same or voice["vrc"] in lit:
                if not seen and same:               # 没看画面、凭声音猜的不算
                    return []
                if row["how"] != HOW_TAG:
                    self.store.update_line(line, how=HOW_TAG)       # 两边都说是他：留着当证据
                    # 名牌认的是别人、他的牌子只是也亮着，不收成样本
                    if (same and audio is not None and vec is not None
                            and row["status"] != STATUS_SHORT
                            and not any(r["line"] == line for r in self.store.prints(voice["id"]))):
                        self.add_print(voice["id"], vec, audio, source="auto", line=line,
                                       session=row["session"], seconds=float(row["seconds"]))
                return [moved[0] for moved in self.settle().lines]
            # 只亮着一块牌子、不是他的：除非这个声音早就一再证实是他，不然算声音认错了
            mistaken = alone and bool(voice["vrc"]) and not self._not_his(name, vec) and (
                vec is None or self._proofs().near(vec)[voice["id"]] < WRONG_VOTES)
            if not seen or (known and not mistaken and self._confirmed(voice)):
                return []
            votes = self._vote(voice["id"], line, row["session"], name, known, vec)
            if votes:
                pid = owner["id"] if owner else self.store.new_tagged_person(name, row["session"])
                return self._hand_over(voice["id"], pid, row["session"], known, votes)
            if known and not mistaken:
                return []
        pid = owner["id"] if owner else self.store.new_tagged_person(name, row["session"])
        status = "" if row["status"] == STATUS_UNSURE else row["status"]
        self.store.update_line(line, person=pid, how=HOW_TAG, status=status, score=None)
        if mistaken:
            self.store.delete_prints_from(line)     # 刚才当成那个人的声纹收了
        if vec is None:
            return [line]
        if not seen:                                # 凭声音猜的不能拿来证明声音
            self.store.update_line(line, vec=None)
            return [line]
        if status == STATUS_SHORT:                  # 太短的声音证明不了什么，留着以后核对
            return [line]
        known_now: list[int] = []
        if audio is not None and (mistaken or row["status"] == STATUS_UNSURE):
            known_now = self._learn(pid, line, row, vec, audio)
        return [*dict.fromkeys([line, *known_now, *(moved[0] for moved in self.settle().lines)])]

    def _hand_over(self, source: int, target: int, session: str, known: bool,
                   votes: list[int]) -> list[int]:
        """这个声音是 `target` 的。原来没名字的整个并过去；原来有名字的是认错了：对上名牌的那几句
        （`votes`）记成证据，他名下还有哪些声纹和句子该跟着改，看证据。"""
        if not known:
            self.store.merge_people(source, target)
            self._promote(target)
            return [r["id"] for r in self.store.lines(session) if r["person"] == target]
        for line in votes:
            self.store.update_line(line, person=target, how=HOW_TAG, score=None)
        self.store.set_person_session(target, session)
        return [*votes, *(moved[0] for moved in self.settle().lines if moved[0] not in votes)]

    # ---------- 证据 ----------
    def _proofs(self, heard: list[dict] | None = None) -> _Proofs:
        """`heard`：已经读好的 `heard_lines` 结果。"""
        rows = self.store.heard_lines(PROOF_LINES) if heard is None else heard
        return _Proofs(
            [(r["id"], r["person"], 1, v) for r in rows
             if r["how"] == HOW_TAG and r["status"] != STATUS_SHORT
             and (v := unpack_vec(r["vec"])) is not None]
            + [(r["line"] or 0, r["person"], MANUAL_VOTES, v) for r in self.store.prints()
               if r["source"] == "manual" and (v := unpack_vec(r["vec"])) is not None])

    def settle(self, weed: bool = True) -> Moves:
        """拿证据回头对一遍：记在一个人名下的声纹和句子，听着其实是另一个人的，就改归那个人。
        只动有名字的人；用户指认的不动。`weed`：顺便把收错的样本扔掉，因它认出来的句子重新认。"""
        heard, moves = self.store.heard_lines(PROOF_LINES), Moves()
        proofs = self._proofs(heard)
        named = {p["id"] for p in self.store.people() if p["name"] or p["vrc"]}
        for row in heard:
            vec = unpack_vec(row["vec"])
            if row["person"] not in named or vec is None or row["how"] == HOW_ROOM:
                continue
            # 对上过名牌的那句，要这个声音对上另一个人好几次才算当初看错了
            owner = proofs.owner(row["person"], row["id"], vec,
                                 WRONG_VOTES if row["how"] == HOW_TAG else TAG_VOTES)
            if owner is not None:
                moves.lines.append((row["id"], row["person"], owner, row["how"], row["score"]))
                self.store.update_line(row["id"], person=owner, how="auto",
                                       score=proofs.likeness(owner, vec))
        if moves.lines:                         # 换了人的句子不能再拿来证明原来那个人的声音
            proofs = self._proofs()
        for row in self.store.prints():
            vec = unpack_vec(row["vec"])
            if row["source"] != "auto" or row["person"] not in named or vec is None:
                continue
            owner = proofs.owner(row["person"], row["line"] or 0, vec)
            if owner is not None:
                moves.prints.append((row["id"], row["person"], owner))
                self.store.set_print_person(row["id"], owner)
        odd = self._weed(proofs, named) if weed else set()
        self._recheck({move[1] for move in moves.prints} | odd, moves)
        self._take_back(heard, moves)
        if moves.lines or moves.prints or odd:
            log.info("对着名牌和手动标记改正：%d 条声纹、%d 句换了人，%d 个人扔掉了收错的样本",
                     len(moves.prints), len(moves.lines), len(odd))
        gained = {move[2] for move in moves.lines} | {move[2] for move in moves.prints}
        for pid in gained:
            if pid is not None:
                self._promote(pid)
        return moves

    def _weed(self, proofs: _Proofs, named: Collection[int]) -> set[int]:
        """扔掉收错的样本：和他其余的样本都不像，别的句子也没证实过他有这种声音。返回哪些人扔了。"""
        mine: dict[int, list[tuple[dict, np.ndarray]]] = {}
        for row in self.store.prints():
            if row["person"] in named and (vec := unpack_vec(row["vec"])) is not None:
                mine.setdefault(row["person"], []).append((row, vec))
        out = set()
        for pid, items in mine.items():
            while len(items) > ODD_REST:
                like = np.stack([vec for _row, vec in items])
                rest = like @ like.T
                np.fill_diagonal(rest, np.nan)
                middle = np.nanmedian(rest, axis=1)
                odd = [at for at in np.argsort(middle) if items[at][0]["source"] == "auto"
                       and middle[at] < ODD * float(_tier["scale"])
                       and not proofs.backs(pid, items[at][1])]
                if not odd:
                    break
                worst, _vec = items.pop(int(odd[0]))    # 最不像的先扔，再看剩下的
                self.store.delete_print(worst["id"])
                out.add(pid)
        return out

    def _recheck(self, people: Collection[int], moves: Moves) -> None:
        """这些人的样本有扔掉的、有改归别人的：单凭声音认成他们的句子，用剩下的样本重新认；认不出
        来就不标。"""
        gone = {move[0] for move in moves.lines}
        join, margin = thresholds()
        known: dict[str, dict[int, list[np.ndarray]]] = {}
        left = {pid: [v for r in self.store.prints(pid) if (v := unpack_vec(r["vec"])) is not None]
                for pid in people}
        for row in self.store.heard_lines(PROOF_LINES) if people else ():
            vec = unpack_vec(row["vec"])
            if (vec is None or row["person"] not in people or row["how"] != "auto"
                    or row["id"] in gone):
                continue
            if row["session"] not in known:
                known[row["session"]] = self._candidates(row["session"], False, anyone=True)
            mine = {row["person"]: left[row["person"]]} if left[row["person"]] else {}
            pid, best, second = _rank({**known[row["session"]], **mine}, vec)
            sure = pid is not None and best >= join and best - second >= margin
            if sure and pid == row["person"]:
                continue
            moves.lines.append((row["id"], row["person"], pid if sure else None, row["how"],
                                row["score"]))
            if sure:
                self.store.update_line(row["id"], person=pid, score=best)
            else:
                short = row["status"] == STATUS_SHORT
                self.store.update_line(row["id"], person=None, how="", score=best,
                                       status=STATUS_SHORT if short else STATUS_UNSURE)

    def _take_back(self, heard: list[dict], moves: Moves) -> None:
        """只因为房间里没有别人才标成他的：现在知道他的声音了，不像他的是视频、NPC 在说，撤掉。"""
        voices: dict[int, list[np.ndarray]] = {}
        for row in heard:
            vec = unpack_vec(row["vec"]) if row["how"] == HOW_ROOM else None
            if vec is None:
                continue
            pid = row["person"]
            if pid not in voices:
                voices[pid] = self._voices(pid)
            if _stranger(voices[pid], row):
                moves.lines.append((row["id"], pid, None, row["how"], row["score"]))
                self.store.update_line(row["id"], person=None, how="",
                                       status=row["status"] or STATUS_UNSURE)

    def _put_back(self, moves: Moves) -> None:
        for line, before, now, how, best in moves.lines:
            row = self.store.line(line)
            if row is not None and row["person"] == now and row["how"] == ("auto" if now else ""):
                self.store.update_line(line, person=before, how=how, score=best)
                if row["status"] == STATUS_UNSURE:
                    self.store.update_line(line, status="")
        owners = {row["id"]: row["person"] for row in self.store.prints()}
        for number, before, now in moves.prints:
            if owners.get(number) == now:
                self.store.set_print_person(number, before)

    def _confirmed(self, person: dict) -> bool:
        """用户亲自认定过这个声音是谁（起过名字，或者指认过句子）。"""
        return person["name"] != person["vrc"] or any(
            r["source"] == "manual" for r in self.store.prints(person["id"]))

    def _vote(self, pid: int, line: int, session: str, name: str, known: bool,
              vec: np.ndarray | None) -> list[int]:
        """这个声音的这一句对上了 `name` 的名牌。最近几句多半都是，才算是他的声音，返回对上的
        那几句；`known`：这个声音已经有名字了，看着名牌确认过是本人的句数越多越难改。"""
        votes = _VOTES.setdefault(pid, {})
        votes[line] = name                      # 没名字的声音，对上的那几句已经记到 `name` 头上了
        spoken = {*votes, *self.store.recent_lines(pid, session, VOTE_LINES)}
        recent = [votes.get(no, "") for no in sorted(spoken)[-VOTE_LINES:]]
        hits = recent.count(name)
        against = len(recent) - hits - recent.count("")
        if known:
            against += (self.store.tagged_lines(pid) if vec is None
                        else self._proofs().near(vec)[pid])
        sure = (hits >= (WRONG_VOTES if known else TAG_VOTES) and hits >= 2 * against
                and 2 * hits >= len(recent))
        if not sure:
            return []
        del _VOTES[pid]
        return sorted(no for no, who in votes.items() if who == name)

    def _learn(self, pid: int, line: int, row: dict, vec: np.ndarray,
               audio: np.ndarray) -> list[int]:
        """名牌认出来的这句当他的声纹。牌子亮着的未必就是说话的人（开着麦、同时出声），看到一次不算：
        头一条要有两句是同一个声音、都对上他的名牌；和他已有的声音不像的，要对上三句。像别人的不收。
        返回因此认出来的、本场之前没标的句子。"""
        voices = self._candidates(row["session"], False)
        mine = [v for r in self.store.prints(pid) if (v := unpack_vec(r["vec"])) is not None]
        others = max((score(prints, vec) for who, prints in voices.items() if who != pid),
                     default=-1.0)
        elsewhere = others >= LEAN * float(_tier["scale"]) and (
            not mine or others >= score(mine, vec))
        if elsewhere or not self._proofs().backs(pid, vec, WRONG_VOTES if mine else TAG_VOTES):
            return []
        self.add_print(pid, vec, audio, source="auto", session=row["session"], line=line,
                       seconds=float(row["seconds"]))
        if not (self.store.person(pid) or {}).get("library"):
            self.store.set_person_session(pid, row["session"])  # 上一场见过的，这一场也能比
        piles = _PILES.get(row["session"], [])
        for pile in piles:
            pile.drop(line)
        piles[:] = [pile for pile in piles if pile.lines]
        self._promote(pid)
        return [] if mine else self.backfill(row["session"], parts=False)

    def match_parts(self, session: str, parts: list[dict]) -> int:
        """给还没标的单人段找人。返回新标上的段数。"""
        hits = 0
        for part in parts:
            if part.get("person") or part.get("how") or part.get("kind") != "voice":
                continue
            vec = decode_vec(part.get("vec", ""))
            if vec is None:
                continue
            pid, _best = self.match(session, vec)
            if pid is not None:
                part["person"], part["how"] = pid, "auto"
                hits += 1
        return hits

    def backfill(self, session: str, parts: bool = True) -> list[int]:
        """用现在手上的声纹回头补标本场没标出来的。返回有变化的句号。"""
        changed = []
        for row in self.store.lines(session):
            if row["channel"] != "speaker":
                continue
            if not row["person"] and not row["how"] and row["status"] == STATUS_UNSURE:
                vec = unpack_vec(row["vec"])
                if vec is not None:
                    pid, best = self.match(session, vec)
                    if pid is not None:
                        self.store.update_line(row["id"], person=pid, how="auto", status="",
                                               score=best)
                        changed.append(row["id"])
            if parts and row["parts"] and self.match_parts(session, row["parts"]):
                self.store.update_line(row["id"], parts=row["parts"])
                changed.append(row["id"])
        return changed

    # ---------- 手动标记 ----------
    def assign(self, line: int, person: int | None, *, part: int | None = None,
               enrich: bool = True, models: VoiceModels | None = None) -> AssignResult:
        """用户指认：整句，或多人句里的第 `part` 段。

        `person`：已有的人、`NEW_PERSON`、或 None（取消标记）。改标会撤掉这段之前
        给别人贡献的声纹。重叠、轮流多人、人声不足 1.5 秒的只标名字，不进声纹。
        """
        row = self.store.line(line)
        if row is None or row["channel"] != "speaker":
            return AssignResult(None)
        session = row["session"]
        piece = None
        if part is not None:
            if not 0 <= part < len(row["parts"]):
                return AssignResult(None)
            piece = row["parts"][part]
        holder = piece if piece is not None else row
        result = AssignResult(None, line=line, part=part, before=holder.get("person"),
                              before_how=holder.get("how") or "",
                              created=person == NEW_PERSON)
        if person == NEW_PERSON:
            person = self.store.new_person(session)
        if person is not None:
            result.was_library = bool((self.store.person(person) or {}).get("library"))
            self.store.show_person(person)
        result.person = person
        audio = self.store.load_audio(line)
        start, stop = (piece["s"], piece["e"]) if piece is not None else (0, 0)
        if result.before != person:
            removed = self.store.delete_prints_from(line, start, stop)
            result.dropped = removed if result.before else 0
        self._label(line, row["parts"], part, person, "manual")
        if enrich and person is not None:
            result.why = self._enrich(person, line, session, audio, start, stop, models)
            result.enriched = not result.why
            if result.enriched:
                self.store.set_library(person)
                result.moves = self.settle(weed=False)      # 别人名下要是混进了这个声音，一起挑出来
        if person is not None:
            self._promote(person)
        result.backfilled = len(self.backfill(session))
        return result

    def undo(self, done: AssignResult, models: VoiceModels | None = None) -> bool:
        """撤销一次手动标记。之后又改过就不动；顺带回头补标出来的句子不跟着撤。"""
        row = self.store.line(done.line)
        if row is None:
            return False
        piece = None
        if done.part is not None:
            if not 0 <= done.part < len(row["parts"]):
                return False
            piece = row["parts"][done.part]
        if (piece if piece is not None else row).get("person") != done.person:
            return False
        start, stop = (piece["s"], piece["e"]) if piece is not None else (0, 0)
        if done.person is not None:
            self.store.delete_prints_from(done.line, start, stop)
        self._put_back(done.moves)
        self._label(done.line, row["parts"], done.part, done.before, done.before_how)
        if done.person is not None:
            if done.created:                    # 为这次标记建的人，连人一起收掉
                self.store.delete_person(done.person)
            elif not done.was_library:
                self.store.set_library(done.person, False)
        if done.dropped and done.before is not None:
            self._enrich(done.before, done.line, row["session"],
                         self.store.load_audio(done.line), start, stop, models)
        return True

    def _label(self, line: int, parts: list[dict], part: int | None, person: int | None,
               how: str) -> None:
        if part is None:
            self.store.update_line(line, person=person, how=how)
        else:
            parts[part].update(person=person, how=how)
            self.store.update_line(line, parts=parts)

    def _enrich(self, pid: int, line: int, session: str, audio: np.ndarray | None,
                start: int, stop: int, models: VoiceModels | None) -> str:
        if audio is None:
            return "noaudio"
        if models is None:
            return "nomodel"
        clip = audio[start:stop] if stop else audio
        voice = models.voiced(clip)
        if len(voice) < MIN_PIECE_S * RATE:
            return "short"
        overlap, other = models.crowding(clip)
        if overlap > OVERLAP_MAX or other > OTHER_MAX:
            return "multi"
        # 同一段重复确认：先撤掉旧的，免得一段声音占两条
        self.store.delete_prints_from(line, start, stop)
        self.add_print(pid, models.embed(voice), clip, source="manual", session=session,
                       line=line, start=start, stop=stop, seconds=len(voice) / RATE)
        return ""
