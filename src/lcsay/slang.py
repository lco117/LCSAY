"""聊天里常见、小模型常按字面解释错的网络俚语。句子里出现了，就把确切意思一起告诉它。

只收意思固定的说法。`down`、`cap` 这种单独出现时多半是普通词的，要连着前后的词才收。
"""

from __future__ import annotations

import re

#: 写法（正则，英文按整词、不分大小写） → 英文释义
_WORDS: dict[str, str] = {
    r"no cap": "seriously, not lying",
    r"(?:that'?s|you'?re|stop) cap(?:ping)?": "that's a lie",
    r"bussin'?": "really good",
    r"(?:that|this|the|your|his|her|ur) fit": "outfit, clothes",
    r"goes (?:so )?hard": "is very cool, impressive",
    r"low-?key": "kind of, secretly",
    r"high-?key": "openly, very much",
    r"mid": "mediocre, not good",
    r"ghost(?:ed|ing)": "suddenly stopped replying",
    r"throw(?:s|ing)? shade": "insult indirectly",
    r"(?:i'?m|im|i am|we'?re) (?:so |totally )?down": "willing, happy to join",
    r"let (?:him|her|them|me|bro) cook": "let them do their thing, they know what they are doing",
    r"(?:i'?m|im) (?:so )?dead": "that is extremely funny",
    r"(?:that'?s|so|too|very) real": "so true, relatable",
    r"rizz": "charm, skill at flirting",
    r"sus": "suspicious",
    r"salty": "bitter, annoyed about something small",
    r"simp(?:ing)?": "someone who tries too hard to please a person they like",
    r"touch grass": "go outside, spend less time online",
    r"hop (?:on|off)": "join / leave the game",
    r"hits different": "feels special, better than usual",
    r"slay(?:ed|ing)?": "did great, looks great",
    r"tea": "gossip (if it is about people, not the drink)",
    r"delulu": "delusional, in a joking way",
    r"yap(?:ping|per)?": "talk too much",
    r"ngl": "not going to lie",
    r"tbh": "to be honest",
    r"fr(?: fr)?": "for real",
    r"brb": "be right back",
    r"afk": "away from keyboard",
    r"idk": "I don't know",
    r"iykyk": "if you know, you know",
    r"smh": "shaking my head, disappointed",
    r"gtg|g2g": "got to go",
    r"wdym": "what do you mean",
    r"草生える|(?:^|それは|これは|普通に|まじで|マジで|[、。！!？?ｗ])草(?=$|[、。！!？?ｗ])":
        "lol, that is funny (not grass)",
    r"ワンチャン": "maybe, there is a chance",
    r"ガチ": "seriously, for real",
    r"エグい|えぐい": "insane, extreme (good or bad)",
    r"推し": "one's favourite person or character",
    r"りょ(?:です)?(?=$|[、。！!])": "OK, got it",
    r"それな": "exactly, I agree",
    r"尊い": "so precious, adorable",
    r"얼죽아": "someone who drinks iced americano even in freezing weather",
    r"ㅇㅈ": "agreed, true",
    r"대박": "awesome, wow",
    r"ㄹㅇ": "for real",
    r"킹받": "annoying, in a joking way",
    r"노잼": "not fun",
    r"꿀잼": "very fun",
}
_ALL = [(re.compile(rf"(?<![a-z])(?:{word})(?![a-z])" if word.isascii() else word, re.IGNORECASE),
         meaning) for word, meaning in _WORDS.items()]


def known(text: str) -> list[tuple[str, str]]:
    """这句话里认得的俚语：(原文里的写法, 英文释义)。"""
    plain = text.replace("’", "'")
    found = []
    for pattern, meaning in _ALL:
        match = pattern.search(plain)
        if match:
            found.append((match.start(), match.group(), meaning))
    return [(word, meaning) for _at, word, meaning in sorted(found)]
