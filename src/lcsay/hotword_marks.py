"""热词标记：用户在会话历史里认定某一句的热词是不是真的说了。

- 「确认是口述」（hot=1）：这句里的热词确实是本人说的。
- 「不是我说的」（hot=-1）：声音其实是咳嗽、杂音之类，热词是识别时凭空吐出来的。

标记只存在本机，暂时不参与任何判断；用户可以把标记过的句子导出成一个包交给开发者，
用来研究更准的回吐判断规则。导出的包默认不含录音，录音要用户自己勾选。
"""

from __future__ import annotations

import json
import os
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .asr import _letters, only_hotwords
from .history_store import HistoryStore

SPOKEN, ECHO = 1, -1


def hotwords_in(text: str, vocab: Sequence[str]) -> list[str]:
    """这句话里出现了词表里的哪些热词（忽略大小写、空白和标点），按词表顺序。"""
    target = _letters(text or "")
    found: list[str] = []
    for term in vocab:
        key = _letters(term)
        if key and key in target and term not in found:
            found.append(term)
    return found


def set_mark(store: HistoryStore, line: int, mark: int, vocab: Sequence[str]) -> None:
    """给一句打标记（0 = 取消）。同时记下当时句子里的热词，以后改词表也不丢。

    改成别的标记或取消时，若这句之前被补救过（换成了裸解码结果），原文原样还回去。
    """
    row = store.line(line)
    if row is None:
        return
    if mark != ECHO:
        undo_remedy(store, line)
    if mark == 0:
        store.update_line(line, hot=0, hotword="")
        return
    names = hotwords_in(_original(row)[0], vocab)
    store.update_line(line, hot=mark, hotword="\n".join(names))


def _original(row: dict) -> tuple[str, str]:
    """补救之前的（原文, 译文）；没补救过就是现在的。"""
    if row.get("hotorig"):
        try:
            data = json.loads(row["hotorig"])
            return str(data.get("src") or ""), str(data.get("dst") or "")
        except ValueError:
            pass
    return str(row["src"]), str(row["dst"])


def remedy(store: HistoryStore, line: int, bare_text: str) -> bool:
    """把这句的原文换成不带热词的识别结果（可以是空串），译文清掉；原样记着以便撤销。"""
    row = store.line(line)
    if row is None or row["hotorig"] or bare_text.strip() == str(row["src"]).strip():
        return False
    store.update_line(line, hotorig=json.dumps({"src": row["src"], "dst": row["dst"]},
                                               ensure_ascii=False),
                      src=bare_text.strip(), dst="")
    return True


def undo_remedy(store: HistoryStore, line: int) -> bool:
    row = store.line(line)
    if row is None or not row["hotorig"]:
        return False
    src, dst = _original(row)
    store.update_line(line, src=src, dst=dst, hotorig="")
    return True


# 样本少的时候范围放得更宽：一两条录音说明不了这个人说这个词的快慢
WIDE, NORMAL, ENOUGH = (0.4, 2.5), (0.6, 1.6), 3


def hotword_spans(store: HistoryStore, vocab: Sequence[str]) -> dict[str, tuple[float, float]]:
    """用户确认过「是口述」、且整句只有一个热词的录音，按热词汇总成时长范围。

    返回 {归一化的热词: (下限, 上限)}（秒）：最短 × 0.6 到最长 × 1.6，不足 3 条时 × 0.4 到 × 2.5。
    """
    keys = {_letters(v) for v in vocab if _letters(v)}
    seen: dict[str, list[float]] = {}
    for row in store._rows("SELECT src, seconds FROM lines WHERE hot=1 AND seconds>0"):
        key = _letters(str(row["src"]))
        if key in keys and only_hotwords(str(row["src"]), vocab):
            seen.setdefault(key, []).append(float(row["seconds"]))
    out: dict[str, tuple[float, float]] = {}
    for key, values in seen.items():
        low, high = NORMAL if len(values) >= ENOUGH else WIDE
        out[key] = (min(values) * low, max(values) * high)
    return out


def marked_lines(store: HistoryStore) -> list[dict]:
    return store._rows("SELECT l.*, s.number AS session_number FROM lines l "
                       "JOIN sessions s ON s.id = l.session WHERE l.hot != 0 ORDER BY l.ts, l.id")


def count_marks(store: HistoryStore) -> tuple[int, int]:
    """(确认是口述的句数, 不是我说的句数)。"""
    row = store._one("SELECT SUM(hot=1) AS a, SUM(hot=-1) AS b FROM lines") or {}
    return int(row.get("a") or 0), int(row.get("b") or 0)


def export_marks(store: HistoryStore, dest: str | os.PathLike[str], with_audio: bool) -> int:
    """把标记过的句子写成一个 zip：samples.jsonl，勾选后还有 audio/<编号>.*。

    不含说话人、声纹、批注和译文以外的会话信息。返回写入的句数。
    """
    rows = marked_lines(store)
    target = Path(dest)
    part = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as pack:
            out: list[str] = []
            for row in rows:
                item: dict[str, Any] = {
                    "id": row["id"], "mark": "spoken" if row["hot"] == SPOKEN else "echo",
                    "hotwords": [w for w in str(row["hotword"]).split("\n") if w],
                    "src": _original(row)[0], "dst": _original(row)[1],
                    "bare_src": row["src"] if row["hotorig"] else None,
                    "seconds": row["seconds"],
                    "channel": row["channel"], "ts": row["ts"],
                }
                if with_audio:
                    source = store.audio_file(row["audio"]) if row["audio"] else None
                    if source is not None and source.is_file():
                        name = f"audio/{row['id']}{source.suffix}"
                        pack.write(source, name)
                        item["audio"] = name
                out.append(json.dumps(item, ensure_ascii=False))
            pack.writestr("samples.jsonl", "\n".join(out) + ("\n" if out else ""))
            pack.writestr("README.txt", "LCSAY hotword marks. mark=spoken: user confirmed the "
                          "hotword was spoken; mark=echo: user says it was not spoken.\n")
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return len(rows)
