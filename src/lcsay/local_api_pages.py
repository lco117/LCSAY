"""本机接口的两个网页（放在代码里，打包不用另带文件）。页面本身不含任何数据。"""

from __future__ import annotations

HELP_HTML = """<!doctype html><meta charset="utf-8"><title>LCSAY</title>
<style>body{font:15px/1.7 system-ui,sans-serif;max-width:640px;margin:48px auto;padding:0 20px;
background:#0f141a;color:#dbe4ee}code{background:#1a222c;padding:2px 6px;border-radius:5px}</style>
<h1>LCSAY 本机接口</h1>
<p>除本页和字幕页外，请求都要带口令：<code>?token=…</code> 或
<code>Authorization: Bearer …</code>。口令在软件的「发送与悬浮条」页复制。</p>
<ul>
<li><code>GET /overlay?token=…</code>：字幕页，放进 OBS 的「浏览器」来源</li>
<li><code>GET /events</code>：实时事件（Server-Sent Events）</li>
<li><code>GET /v1/recent</code>：最近的译文</li>
<li><code>POST /translate</code>：<code>{"text","source_lang","target_lang"}</code></li>
<li><code>POST /v1/say</code> <code>{"text"}</code>、<code>POST /v1/action</code>
<code>{"action"}</code>：控制（要另外打开）</li>
<li><code>GET /v1/sessions</code>、<code>/v1/sessions/&lt;id&gt;</code>：会话历史（要另外打开）</li>
</ul>
"""

#: 参数：channels=mic,speaker,ocr  lines=3  size=36  src=1  live=1  hide=12  align=center
OVERLAY_HTML = """<!doctype html><meta charset="utf-8"><title>LCSAY 字幕</title>
<style>
html,body{margin:0;height:100%;background:transparent;overflow:hidden}
body{display:flex;flex-direction:column;justify-content:flex-end;
font-family:"Segoe UI","Microsoft YaHei UI","Yu Gothic UI","Malgun Gothic",sans-serif}
#box{padding:0 3vw 3vh;display:flex;flex-direction:column;gap:.35em}
.row{max-width:100%;align-self:var(--align);background:rgba(10,14,20,.72);color:#fff;
border-radius:.45em;padding:.15em .6em;line-height:1.35;text-align:var(--text);
overflow-wrap:anywhere;transition:opacity .5s}
.row.speaker{border-left:.14em solid #4da3ff}.row.mic{border-left:.14em solid #37c28d}
.row.ocr{border-left:.14em solid #e8953a}
.src{font-size:.62em;opacity:.72}.live{opacity:.8;font-style:italic}.gone{opacity:0}
#err{position:fixed;top:8px;left:8px;color:#ffb4b4;font:13px sans-serif}
</style>
<div id="err"></div><div id="box"></div>
<script>
const q = new URLSearchParams(location.search);
const num = (k, d, lo, hi) => Math.min(hi, Math.max(lo, Number(q.get(k) ?? d) || d));
const channels = (q.get("channels") || "mic,speaker").split(",");
const maxLines = num("lines", 3, 1, 10), hideAfter = num("hide", 12, 0, 600);
const showSrc = q.get("src") !== "0", showLive = q.get("live") !== "0";
const align = {left: "flex-start", right: "flex-end"}[q.get("align")] || "center";
const root = document.documentElement.style;
root.setProperty("--align", align);
root.setProperty("--text", q.get("align") || "center");
const box = document.getElementById("box"), err = document.getElementById("err");
box.style.fontSize = num("size", 36, 12, 120) + "px";
const live = {}, said = {}, draft = {};

function row(channel, text, source, isLive) {
  const el = document.createElement("div");
  el.className = "row " + channel + (isLive ? " live" : "");
  const main = document.createElement("div");
  main.textContent = text;                       // 一律当纯文本，别人说的话进不了 HTML
  el.appendChild(main);
  if (source && showSrc) {
    const small = document.createElement("div");
    small.className = "src";
    small.textContent = source;
    el.appendChild(small);
  }
  return el;
}

function drop(channel) { live[channel]?.remove(); delete live[channel]; }

function show(el) {
  box.appendChild(el);
  while (box.querySelectorAll(".row:not(.live)").length > maxLines)
    box.querySelector(".row:not(.live)").remove();
  if (hideAfter) setTimeout(() => { el.classList.add("gone"); setTimeout(() => el.remove(), 600); },
                            hideAfter * 1000);
}

const stream = new EventSource("/events?token=" + encodeURIComponent(q.get("token") || ""));
stream.onopen = () => { err.textContent = ""; };
stream.onerror = () => { err.textContent = "LCSAY 未连接"; };
stream.onmessage = (message) => {
  const e = JSON.parse(message.data);
  if (!channels.includes(e.channel)) return;
  if (e.type === "translation") { show(row(e.channel, e.translation || e.text,
                                           e.translation ? e.text : "", false)); return; }
  if (!showLive) return;
  if (e.type === "partial") { draft[e.channel] = e.translation; }
  else if (e.type !== "caption") return;
  else if (e.final) delete draft[e.channel];
  else said[e.channel] = e.text;
  drop(e.channel);
  const text = said[e.channel], half = draft[e.channel];
  if (e.final || !(text || half)) { delete said[e.channel]; return; }
  live[e.channel] = row(e.channel, half || text, half ? text : "", true);
  box.appendChild(live[e.channel]);
};
</script>
"""
