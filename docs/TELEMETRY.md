# 匿名使用统计（`src/lcsay/telemetry.py`）

[English](TELEMETRY_EN.md) · [隐私与数据流](PRIVACY_CN.md)

LCSAY 向项目自己的服务器 `https://lcsay.lamacoco.live` 发送匿名使用统计，用来了解有多少人在用、
用得多久、哪些功能有人用、哪里出错。本页列出发送的全部字段。

**默认开启。关掉**：安装向导的「选择附加任务」页取消勾选（仅全新安装），或之后在「通用与关于」页取消「发送匿名使用统计」。在设置里设 `update_home = "none"`（或环境变量
`LCSAY_UPDATE_HOME=none`）的也不会发。源码运行默认不发。

**什么时候发**：第一次运行十几秒后发一次，之后应用开着时每 30 分钟一次，退出时再发一次。关掉时会发
最后一条 `telemetry_disabled`，没发出的记录清空，之后不再记录也不再发送。

## 不发送的内容

- 麦克风和扬声器音频、识别出的原文、译文、历史记录、热词、拼音与日语读音纠正表；
- 屏幕截图和图像识别的内容；
- API Key、更新令牌、错误消息、文件路径、用户名、设备名、硬件序列号；
- 自定义翻译端点的地址和模型名（只报 `custom`）。

服务器不保存 IP 地址，IP 只在限流时使用。网站托管在 Cloudflare，Cloudflare 作为网络服务商会处理连接信息。

## 安装编号

第一次运行时随机生成一个 UUID，存在数据目录的 `telemetry.json`，和账号、硬件没有关联。删掉这个文件，
下次启动换一个新编号。发过数据且开关开着时，同目录还有只含编号的 `telemetry-id`，卸载程序读它来报告卸载。

## 每次发送都带

| 字段 | 例子 | 说明 |
|---|---|---|
| `installId` | `945c528f-…` | 安装编号 |
| `version` | `1.3.0` | LCSAY 版本 |
| `firstDate` / `sentAt` | `2026-12-10` | 首次运行日期、发送时间 |
| `os` / `osRelease` / `arch` | `Windows` / `10.0.26200` / `AMD64` | 系统与架构 |
| `locale` / `timeZone` | `Chinese_Simplified_China` / `Asia/Shanghai` | 系统区域和时区名 |
| `gpu` | `NVIDIA GeForce RTX 3060` | 主显卡型号 |
| `ramGB` / `cpuCores` | `16` / `12` | 内存（取整）和逻辑核数 |

## 每日记录

每个本地日期一条，应用开着时每 30 分钟发一次，服务器只留同一天最新的一条。

| 字段 | 说明 |
|---|---|
| `date`、`runningMinutes`、`sessions` | 日期、开着的分钟数、录音会话次数 |
| `recordingSeconds`、`sentences`、`charsSource`、`charsTarget` | 录音时长、句数、原文与译文**字数** |
| `byChannel` | 麦克风 / 扬声器 / 图像识别各多少句 |
| `oscSent`、`clipboardWrites` | 发往 VRChat 和剪贴板的次数 |
| `sttCount`、`sttSeconds`、`modelLoads`、`modelLoadSeconds` | 识别与模型加载的次数和耗时 |
| `engines` | 翻译引擎（`index` / `openai` / `local` / `deepl` / `google` / `edge` / `volc` / `gtx` / `bing`）、模型名（仅内置预设和本地模型，其余 `custom`）、端点类型；`calls`（HTTP 请求数，重试各算一次）、`failed`（连同重试都没成功的请求）、`failedStatus`（按最后一次的 HTTP 状态码计数；`200` 表示回来的内容用不了，没拿到状态码时记 `connect` 连不上、`timeout` 等回复超时、`none` 其它）、`durations`（成功请求按耗时分档：`0.5s`、`1s`、`2s`、`5s`、`10s`、`more`） |
| `asrBackend`、`uiLang`、`sourceLang`、`targetLang`、`mode`、`theme` | 当前设置 |
| `components` | 开着的可选功能：本地翻译、图像识别、扬声器通道、静音联动、热词、拼音、翻译代理、说话人识别、SteamVR、VR 框选翻译、同声传译（及“只给自己听”“回声抑制”）、日语读音、注音同行、流式识别上屏、气泡双语、房间名单、进出记录、气泡看板（只看开关是否打开） |
| `oscEnabled`、`overlayEnabled`、`clipboardEnabled`、`historyEnabled`、`checkUpdates` | 开关状态 |

## 一次性事件

| 事件 | 附带 | 什么时候 |
|---|---|---|
| `first_launch` | | 第一次带统计功能运行 |
| `guide_step` / `guide_finished` / `guide_closed` | `step` | 首次设置向导走到、完成、中途关掉 |
| `source` | `answer` | 向导里「从哪里认识 LCSAY」的回答，可以不答 |
| `crash` | `where`、`error`（异常类名）、`code`、`frames` | 未捕获的异常。`frames` 是本程序内最里面 3 处的模块和行号；不发错误消息 |
| `startup_failed` | `ver`（没能启动的版本号） | 上一次启动中途挂了（崩溃、被结束进程都算），下次能启动时马上报。靠数据目录里的 `startup.json` 判断，只记版本号和时间 |
| `update_start` | `ver`（目标版本）、`from`（当前版本）、`where`（`restart` 点了立即重启安装 / `exit` 退出时装上后台下好的） | 你确认更新、或软件退出时装上后台下好的包 |
| `update_rollback` | `ver`（没能启动的新版本）、`from`、`where`（`probe` 装完试跑就失败 / `watch` 重启后主窗口没出来） | 新版本在这台电脑上起不来，更新脚本已经还原了旧版本；之后自动更新不再提供这个版本 |
| `telemetry_disabled` / `telemetry_enabled` | | 关掉或重新打开 |
| 卸载 | 只有安装编号 | 安装版卸载时（升级不算）；统计关着时不发 |
