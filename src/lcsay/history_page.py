"""把一场会话写成一个网页：聊天气泡、换世界的分隔、当时的照片都在一个 .html 里。

双击就能用浏览器看，不联网也行：样式、脚本、照片全写在文件里，页面的 CSP 不许加载任何外面的东西。
别人说的话和名字都来自识别结果，一律转义后才写进去。
"""

from __future__ import annotations

import base64
import hashlib
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path

#: 离上一条超过这么久，气泡旁边重新写一次名字和时间
RUN_GAP_S = 120.0

BOTH, SRC_ONLY, DST_ONLY = "both", "src", "dst"


@dataclass(frozen=True)
class Said:
    ts: float
    who: str                # 名字；空串 = 没认出是谁
    letter: str             # 头像里写什么
    color: str              # "#rrggbb"
    mine: bool
    src: str
    dst: str = ""
    star: bool = False


@dataclass(frozen=True)
class Place:
    ts: float
    text: str


@dataclass(frozen=True)
class Shot:
    """我拍的照片：像我发的一条消息那样靠右。"""

    ts: float
    path: Path
    who: str = ""
    letter: str = ""
    color: str = "#888888"


Item = Said | Place | Shot


@dataclass(frozen=True)
class Words:
    """页面上的字，由界面层翻译好传进来。"""

    search: str = "搜索"
    both: str = "双语"
    src: str = "原文"
    dst: str = "译文"
    none: str = "没有找到"


class Cancelled(Exception):
    """用户取消了；目标文件没有动过。"""


_STYLE = """
:root{--bg:#f4f6f8;--card:#fff;--line:#dde3e9;--text:#17202a;--dim:#66727f;--mine:#dcebff;--hit:#ffe28a}
@media(prefers-color-scheme:dark){:root{--bg:#0f1419;--card:#19212a;--line:#2a3540;--text:#e6edf3;--dim:#8b98a5;--mine:#1d3a5c;--hit:#7a5b00}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 system-ui,"Microsoft YaHei UI","Yu Gothic UI","Malgun Gothic",sans-serif}
header{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line)}
.in{max-width:820px;margin:0 auto;padding:12px 16px}
h1{font-size:19px;margin:0}
.sub{color:var(--dim);font-size:13px}
.bar{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap;align-items:center}
input,select{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
input{flex:1;min-width:140px}
input:focus-visible,select:focus-visible,.shot:focus-visible{outline:2px solid #4da3ff;outline-offset:1px}
#n{color:var(--dim);font-size:13px}
.at{margin:26px 0 12px;display:flex;align-items:center;gap:12px;color:var(--dim);font-size:13px;overflow-wrap:anywhere}
.at::before,.at::after{content:"";flex:1;min-width:12px;height:1px;background:var(--line)}
.m{display:flex;gap:10px;margin-top:4px}
.m.top{margin-top:14px}
.m.me{flex-direction:row-reverse}
.f{flex:none;width:32px;height:32px;border-radius:50%;display:grid;place-items:center;background:var(--c);color:#fff;font-size:13px;font-weight:600;overflow:hidden}
.m:not(.top) .f{visibility:hidden;height:0}
.w{max-width:min(78%,620px);display:flex;flex-direction:column;align-items:flex-start}
.me .w{align-items:flex-end}
.h{display:none;color:var(--dim);font-size:12px;margin-bottom:2px}
.top .h{display:block}
.b{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 12px;overflow-wrap:anywhere;white-space:pre-wrap}
.me .b{background:var(--mine);border-color:transparent}
.star .b{border-color:#e0a800}
.t{color:var(--dim);font-size:13.5px;margin-top:1px}
.only-src .two .t,.only-dst .two .s{display:none}
.only-dst .two .t{color:inherit;font-size:inherit;margin:0}
.shot{display:block;max-width:100%;margin:0;padding:0;border:0;background:none;cursor:zoom-in}
.shot img{display:block;max-width:100%;height:auto;max-height:46vh;border-radius:12px}
#big{border:0;padding:0;background:none;max-width:98vw;max-height:98vh;cursor:zoom-out}
#big::backdrop{background:rgba(0,0,0,.86)}
#big img{display:block;max-width:98vw;max-height:98vh}
mark{background:var(--hit);color:inherit;border-radius:3px}
[hidden]{display:none!important}
.find .m{cursor:pointer}.find .h{display:block}.find .f{visibility:visible!important;height:32px!important}
@media print{header{position:static}.bar{display:none}.m,.shot{break-inside:avoid}}
"""  # noqa: E501

_SCRIPT = """
const at=id=>document.getElementById(id),
box=at('q'),show=at('v'),count=at('n'),big=at('big'),main=document.querySelector('main'),
rows=[...document.querySelectorAll('.m:not(.pic)')],rest=[...document.querySelectorAll('.at,.pic')],
keep=new Map();
function paint(el,q){
  if(!keep.has(el))keep.set(el,el.textContent);
  const text=keep.get(el),low=text.toLowerCase();
  el.textContent='';
  let from=0;
  if(q&&low.length===text.length)for(let i;(i=low.indexOf(q,from))>=0;from=i+q.length){
    el.append(text.slice(from,i));
    const m=document.createElement('mark');m.textContent=text.slice(i,i+q.length);el.append(m);
  }
  el.append(text.slice(from));
}
let last='';
function find(){
  const q=box.value.trim().toLowerCase();
  if(q===last)return;
  let n=0;
  for(const row of rows){
    const parts=[...row.querySelectorAll('.s,.t')];
    const hit=!q||parts.some(p=>(keep.get(p)??p.textContent).toLowerCase().includes(q));
    row.hidden=!hit;
    if(hit){n++;if(q||last)parts.forEach(p=>paint(p,q));}
  }
  last=q;
  rest.forEach(el=>el.hidden=!!q);
  main.classList.toggle('find',!!q);
  count.textContent=q?(n||count.dataset.none):'';
}
let timer;
box.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(find,120);});
show.addEventListener('change',()=>{main.classList.remove('only-src','only-dst');
  if(show.value!=='both')main.classList.add('only-'+show.value);});
document.addEventListener('click',e=>{
  const shot=e.target.closest('.shot');
  if(shot){big.firstChild.src=shot.querySelector('img').src;big.showModal();}
  else if(e.target.closest('#big'))big.close();
  const row=e.target.closest('.find .m');       // 点搜到的一句：回到全文里它所在的地方
  if(row&&!String(getSelection())){box.value='';find();row.scrollIntoView({block:'center'});}
});
"""


def _clock(ts: float, form: str = "%H:%M") -> str:
    return time.strftime(form, time.localtime(ts))


def _whose(item: Said | Shot) -> tuple[bool, str, str]:
    return isinstance(item, Shot) or item.mine, item.who, item.color


def _said(item: Said, top: bool) -> str:
    dst = "" if item.dst == item.src else item.dst
    kinds = ["m", *(["top"] if top else []), *(["me"] if item.mine else []),
             *(["two"] if dst and item.src else []), *(["star"] if item.star else [])]
    head = " · ".join(part for part in (item.who, _clock(item.ts)) if part)
    text = f'<div class="s">{escape(item.src)}</div>' if item.src else ""
    if dst:
        text += f'<div class="t">{escape(dst)}</div>'
    return (f'<div class="{" ".join(kinds)}" title="{_clock(item.ts, "%H:%M:%S")}">'
            f'<div class="f" style="--c:{escape(item.color)}" aria-hidden="true">'
            f'{escape(item.letter)}</div><div class="w"><div class="h">{escape(head)}</div>'
            f'<div class="b">{text}</div></div></div>\n')


def _shot(item: Shot, jpeg: bytes, top: bool) -> str:
    when = _clock(item.ts, "%H:%M:%S")
    head = " · ".join(part for part in (item.who, _clock(item.ts)) if part)
    data = base64.b64encode(jpeg).decode("ascii")
    return (f'<div class="m{" top" if top else ""} me pic" title="{when}">'
            f'<div class="f" style="--c:{escape(item.color)}" aria-hidden="true">'
            f'{escape(item.letter)}</div><div class="w"><div class="h">{escape(head)}</div>'
            f'<button class="shot" type="button"><img loading="lazy" decoding="async" '
            f'alt="{when}" src="data:image/jpeg;base64,{data}"></button></div></div>\n')


def write_page(path: str | os.PathLike[str], *, lang: str, title: str, sub: str,
               items: Sequence[Item], words: Words, load: Callable[[Path], bytes | None],
               progress: Callable[[int, int], None] = lambda _done, _total: None,
               cancel: Callable[[], bool] = lambda: False) -> int:
    """写成网页，返回放进去了几张照片。`load` 把照片读成 JPEG，读不出给 None（跳过那张）。

    先写到旁边的临时文件，写完再换上去：中途取消或磁盘满了，原来的文件还在。
    """
    # 同一刻：先说在哪个世界，再是照片，再是话
    order = {Place: 0, Shot: 1, Said: 2}
    queue = sorted(items, key=lambda item: (item.ts, order[type(item)]))
    digest = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode("ascii")
    policy = (f"default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
              f"script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'")
    options = "".join(f'<option value="{value}">{escape(text)}</option>' for value, text in (
        (BOTH, words.both), (SRC_ONLY, words.src), (DST_ONLY, words.dst)))
    target = Path(path)
    part = target.with_name(target.name + ".part")
    shots = 0
    try:
        with open(part, "w", encoding="utf-8", newline="\n") as out:
            out.write(
                f'<!DOCTYPE html>\n<html lang="{escape(lang)}"><head><meta charset="utf-8">\n'
                f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
                '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
                '<meta name="color-scheme" content="light dark">\n'
                f"<title>{escape(title)}</title><style>{_STYLE}</style></head><body>\n"
                f'<header><div class="in"><h1>{escape(title)}</h1>'
                f'<div class="sub">{escape(sub)}</div><div class="bar">'
                f'<input id="q" type="search" placeholder="{escape(words.search)}" '
                f'aria-label="{escape(words.search)}"><span id="n" role="status" '
                f'data-none="{escape(words.none)}"></span>'
                f'<select id="v">{options}</select></div></div></header>\n<main class="in">\n')
            before: Said | Shot | None = None
            for done, item in enumerate(queue):
                if cancel():
                    raise Cancelled
                progress(done, len(queue))
                if isinstance(item, Place):
                    before = None               # 换了世界，名字重新写一次
                    out.write(f'<div class="at">{escape(item.text)}</div>\n')
                    continue
                top = (before is None or item.ts - before.ts > RUN_GAP_S
                       or _whose(item) != _whose(before))
                if isinstance(item, Said):
                    out.write(_said(item, top))
                elif jpeg := load(item.path):
                    out.write(_shot(item, jpeg, top))
                    shots += 1
                else:
                    continue
                before = item
            out.write('</main><dialog id="big"><img alt=""></dialog>\n'
                      f"<script>{_SCRIPT}</script></body></html>\n")
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    progress(len(queue), len(queue))
    return shots
