# 本机实时接口

在「发送与悬浮条」页打开。默认关闭。

- 只监听 `127.0.0.1`（端口默认 38420），局域网和公网访问不到。
- 除了说明页和字幕页本身，每个请求都要带口令：`?token=<口令>`，或请求头 `Authorization: Bearer <口令>`。
- 口令存在配置里（和 API Key 一样经系统加密），界面上可以随时换。
- 不发送任何 CORS 头，网页脚本读不到响应。

## OBS 字幕

OBS →来源 → 浏览器，地址用界面上「复制字幕页地址」得到的那一串，大小 1280×360 左右。

地址后面可以加参数：

| 参数 | 默认 | 含义 |
| --- | --- | --- |
| `channels` | `mic,speaker` | 显示哪些通道：`mic` 我说的、`speaker` 对方、`ocr` 屏幕文字 |
| `lines` | `3` | 最多同时几条 |
| `size` | `36` | 字号（px） |
| `src` | `1` | `0` 不显示原文 |
| `live` | `1` | `0` 不显示还没说完的那一句 |
| `hide` | `12` | 几秒后淡出，`0` 一直留着 |
| `align` | `center` | `left` / `center` / `right` |

## 实时事件

`GET /events`（Server-Sent Events）。每条是一个 JSON：

```json
{"type": "translation", "channel": "speaker", "ts": 1781000000.0, "text": "こんばんは", "translation": "晚上好"}
{"type": "caption", "channel": "mic", "ts": 1781000001.0, "text": "今天晚上要不要", "final": false}
{"type": "partial", "channel": "mic", "ts": 1781000001.5, "text": "今天晚上要不要，", "translation": "今夜、"}
```

`partial` 是话还没说完时的半句译文，只有打开「边说边翻」才有；定稿后以 `translation` 为准。
没翻出来的句子 `translation` 为空。`GET /v1/recent` 给最近 100 条 `translation`。

## 翻译

`POST /translate`，请求和响应字段按 [DeepLX](https://github.com/OwO-Network/DeepLX) 的公开约定，支持它的软件改个地址即可。用的是你在「翻译服务」页配置的那个服务。

```bash
curl -X POST "http://127.0.0.1:38420/translate?token=$TOKEN" \
  -d '{"text":"晚上好","source_lang":"ZH","target_lang":"JA"}'
# {"code":200,"data":"こんばんは", ...}
```

单次最多 5000 字。

## 会话历史

需要另外打开「允许通过接口读取会话历史」。

- `GET /v1/sessions?limit=20&search=猫咖`
- `GET /v1/sessions/<id>`：每句的时间、通道、原文、译文、说话人，以及待过的世界。别人的进出记录和房间名单不从这里给出。

## 控制（Stream Deck、脚本）

需要另外打开「允许通过接口控制」。拿到口令的程序可以替你往气泡里发话，口令别给别人。

- `POST /v1/say`：`{"text":"等我一下"}`。和打字说话一样：翻译后进气泡、按设置朗读、记进会话历史。最多 500 字。
- `POST /v1/action`：`{"action":"..."}`，可选值：
  - `toggle_mic` 开始 / 结束说话
  - `toggle_speaker` 开关扬声器通道
  - `toggle_tts` 开关同声传译
  - `stop_speaking` 停止正在念的话
  - `repeat_last` 把上一次发进气泡的内容再发一遍
  - `recall_subtitles` 把刚才的字幕叫回来再看一眼（1.7.0 之后的下一个版本才有）

```bash
curl -X POST "http://127.0.0.1:38420/v1/say?token=$TOKEN" -d '{"text":"等我一下"}'
curl -X POST "http://127.0.0.1:38420/v1/action?token=$TOKEN" -d '{"action":"toggle_mic"}'
```

返回 200 表示指令已经收到；有没有翻出来看 `/events`。
