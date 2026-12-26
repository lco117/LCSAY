<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/lcsay-logo-dark.svg">
    <img src="assets/brand/lcsay-logo-light.svg" width="360" alt="LCSAY">
  </picture>
</h1>

<p align="center">
  <b>你说的、别人说的、屏幕上写的，LCSAY 都翻给你，还能换个声音替你说出去。</b><br>
  <a href="README.md">English</a> | <b>中文</b>
</p>

<p align="center">
  <a href="https://github.com/lco117/LCSAY/actions/workflows/build.yml"><img src="https://github.com/lco117/LCSAY/actions/workflows/build.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/lco117/LCSAY/releases/latest"><img src="https://img.shields.io/github/v/release/lco117/LCSAY?label=release" alt="最新版本"></a>
  <a href="https://github.com/lco117/LCSAY/releases"><img src="https://img.shields.io/github/downloads/lco117/LCSAY/total?label=downloads" alt="下载量"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-4da3ff" alt="Windows 10 / 11">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-4da3ff" alt="AGPL-3.0"></a>
  <img src="https://img.shields.io/badge/UI%20languages-7-4da3ff" alt="7 种界面语言">
</p>

<p align="center">
  <b>⚡ 说完 → 译文出现在 VRChat 聊天框，约 <code>0.8–1.1 秒</code></b><br>
  <sub>RTX 3060 笔记本、本地显卡识别、热键模式，2026-12-03 实测 · 只用 CPU：1.7–2.4 秒 · <a href="docs/BENCHMARKS_CN.md">怎么测的</a></sub>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" width="720" alt="边说边出字">
</p>

<p align="center">
  <a href="#跟同类比">同类对比</a> ·
  <a href="#不止-vrchat">不止 VRChat</a> ·
  <a href="#为什么选-lcsay">为什么选它</a> ·
  <a href="#安装">安装</a> ·
  <a href="docs/USAGE_CN.md">使用</a> ·
  <a href="docs/FAQ.md">常见问题</a> ·
  <a href="https://github.com/lco117/LCSAY/discussions">讨论区</a> ·
  <a href="https://discord.gg/mEtQ5APEm2">Discord</a> ·
  <a href="#社群">QQ 群</a>
</p>

免费的 Windows 跨语言语音聊天工具，为 VRChat 做的，Discord、游戏语音等[别的软件也能用](#不止-vrchat)：你说的话实时翻进 **VRChat 聊天框**、**剪贴板**和
**屏幕字幕条**；对面说的话翻好显示成屏幕字幕或置顶小窗里；屏幕上任何地方框一下就翻；译文还能读出来让对方听到。
识别默认在本机跑（Qwen3-ASR），音频不出本机；识别出的文字只发给你选的翻译端点。
想不下模型直接用，可以在「语音识别」页换成 Edge 在线识别（声音会发给微软）。

## 跟同类比

| | **LCSAY** | VRCT | Kikitan Translator | OVR Overlay Translator |
|---|---|---|---|---|
| 免费开源 | ✅ AGPL-3.0 | ✅ | ✅ | ❌ US$8.99 |
| 不需要 VR 头显 | ✅ | ✅ | ✅ | ❌ 仅 SteamVR |
| 本地语音识别（音频不出本机） | ✅ 默认就是 | ✅ Whisper | ❌ 只能在线 | ✅ |
| 完整程序下载小 | ✅ 安装包 **约 40 MB** | ❌ 510 MB（CUDA 版 1.8 GB） | ✅ 44 MB | ❌ 占盘 10 GB |
| 译文读出来让对方听到 | ✅ 系统语音 / Edge / Fish | ❌ | ❌ | ✅ |
| 朗读换音色 | ✅ Fish 声线（自备 Key） | ❌ | ❌ | ✅ 云端声音克隆 |
| 热词表（昵称、游戏术语） | ✅ | ✅ 仅 Whisper | ❌ | ❌ |
| 长文翻页且每页带对应原文 | ✅ | ❌ | ❌ | ❌ |
| 中文译文带拼音 | ✅ 可开关，读音可自定义 | ❌ | ❌ | ❌ |
| 屏幕任意区域框选翻译 | ✅ 桌面和 VR 内 | ❌ 仅聊天气泡 | ❌ | ❌ 仅 VR 内 |
| 写入剪贴板并自动粘贴 | ✅ | ✅ | ❌ | ❌ |
| 会话历史可回放每句录音 | ✅ 默认关 | ❌ | ❌ | — |
| 说话人识别（分清对面是谁） | ✅ 本机计算，拿不准的不乱标 | ❌ | ❌ | — |
| 实时字幕按说话人分行、按声音配色 | ✅ 边说边出暂定标签 | — | — | — |
| 用 VRChat 房间名单把声音对上名字 | ✅ 下线后也能指认 | — | — | — |
| 回放别人的话时同时送进虚拟麦克风 | ✅ | — | — | — |
| 译文风格一键切换（高情商 / 猫娘 / 傲娇 / 自定义） | ✅ | ❌ | ❌ | — |
| SteamVR 里看字幕 | ✅ 实验性 | ✅ | ✅ | ✅ |

<sub>2026 年 12 月对照公开文档、商店页、发布页及源码（VRCT、Kikitan）核实，OVR Overlay Translator 的朗读两项依据其 Steam 更新说明。❌ = 没有提供或没有找到；
— = 未核实。LCSAY 的体积是程序本体；换本地识别时模型（811 MiB）另外下载，用显卡再加约 18 MB 加速库。本表只比 LCSAY 的侧重点。
有出入欢迎提 issue。</sub>

## 不止 VRChat

聊天框直发是 VRChat 专用的，其余功能不挑软件：

| 想做什么 | 在别的软件、游戏里怎么用 |
|---|---|
| 看懂对方说的话 | 打开扬声器通道：录系统默认播放设备（或只录你选的一个程序），翻好显示成屏幕字幕或置顶小窗 |
| 看懂屏幕上的字 | 按快捷键框一下 |
| 把译文打进聊天框 | 打开剪贴板和自动粘贴，译文贴进当前输入框，回车自己按 |
| 让对方听到译文 | 打开朗读，装 VB-CABLE，在那个软件里把麦克风选成「CABLE Output」 |

静音联动和房间名单也只有 VRChat 有，别处请把触发方式改成按键开关或按住说话。扬声器通道默认录的是整个
播放设备，游戏声和音乐会一起进来。

## VRChat 里的实际使用

![朋友在 VRChat 里使用 LCSAY 的聊天气泡](docs/assets/vrchat-friends.jpg)

## 界面

首页：直接选语言，点场景按钮整套设置一起换；自己说的话实时出现在仿 VRChat 的气泡里，旁边是麦克风的实时频谱；窗口底部
四个状态点让 OSC、识别、翻译、麦克风是否正常一眼可见。

![首页](docs/assets/ui-dark.png)

统计页：耗时与计数、趋势图、90 天使用日历、活跃时段、常去的世界和常聊的人。

![统计页](docs/assets/ui-dark-stats.png)

会话历史：每次启动算一场，按聊天记录回看；打开说话人识别后能分清是谁说的。

![会话历史](docs/assets/ui-dark-history-chat.png)

扬声器通道：对面说的话识别、翻译后显示成屏幕字幕（也可以换成置顶小窗），不进 VRChat 气泡。

![屏幕字幕](docs/assets/subtitle.png)

![扬声器聊天窗口](docs/assets/speaker-window.png)

同声传译：把你说话的译文读出来，送进 VB-CABLE，VRChat 里的人直接听得到。

![同声传译页](docs/assets/ui-dark-interpret.png)

屏幕翻译：按快捷键框一下屏幕上的任何地方，认出文字再翻译。

![屏幕翻译页](docs/assets/ui-dark-ocr.png)

VR 快捷键：戴头显的三维小人上画着每个触发区域，拖一拖就能挪到顺手的地方。

![VR 快捷键编辑器](docs/assets/vr-shortcuts.png)

## 为什么选 LCSAY

- **场景一键换**：把语言、朗读声音、注音、规则等一整套设置存成场景，换个聊天对象点一下就全换过去。
- **快**：话一识别出来就亮「正在输入…」；话还没说完字幕已经在出。
- **准**：可选新一代本地识别模型 + 专门的翻译模型，还有你自己的热词表和发送规则。
- **小**：安装包约 40 MB，加载模型前内存约 100 MB；游戏吃显卡时可以只用 CPU。
- **聊天框显示什么你定**：只发译文或带原文；分行、空格或直接接在后面；中文拼音、日语罗马字或假名；「正在输入…」提示。
- **气泡看板**（默认关）：不说话时聊天框常驻显示你写的内容，能插时间、正在听的歌、CPU / 显卡 / 内存、世界名和人数；多套多页轮播，一说话自动让开。
- **游戏里不用按键**：默认 VRChat 静音联动，开麦即说、闭麦即停；也可以改成按键开关或按住说话（支持鼠标侧键）。
- **译文风格**：原样、高情商、猫娘、傲娇，或自己写；只改译文，不改原文。
- **聊过什么能回看**：会话历史，可选保存录音（也可记自己的声音），点耳朵选「仅自己听」或「同时送进 CABLE」让房间里的人也听到。
- **分清谁在说**：扬声器通道的说话人识别全在本机算；字幕按人分行、按各自的声音配色，拿不准就不标（保持白色）；至少攒够 3 句干净样本才新建一个人；开着 VRChat 房间名单时，只会在当时房间里的人里认；声纹模型可选中文 / 中英通用 / 英文专用。
- **VR 里也能用（实验，默认关）**：SteamVR 悬浮条、仪表盘里操作窗口、游戏里双手一拉展开窗口、吉祥物译译常驻视野、手柄抬到耳边扣扳机说话；在额头前扣住扳机框选翻译；手势和触发区域能在 3D 编辑器里自己调；对方的话可以挂在手腕上看。
- **翻译端点随你换**：默认免费端点、本地模型、自己的 OpenAI 兼容端点，或填密钥用 DeepL / Google；默认端点连不上时自动换用免密钥备用（可关）；可指定本机代理端口。
- **不丢字**：144 字符 / 9 行内翻页，每条按长度停够时间，最短停留时间可调，短句自动并条。
- **字幕与剪贴板**：鼠标穿透的悬浮字幕条；复制译文、原文或两者，可自动粘贴。
- **双向加屏幕**：你的麦克风、固定小窗里对方的声音、框一下就翻的屏幕 OCR。
- **朗读**：让对方听到译文（默认关）：本机的 Windows 语音，或联网的 Edge TTS / Fish Audio；用 Fish 可以换音色，在 fish.audio 挑好声音贴链接或 ID。
- **什么电脑都能用**：默认本地 Qwen3-ASR（显卡或 CPU，音频不出本机）；配置低可以换 SenseVoice（只用 CPU），或 Edge 在线识别（不用下模型、几乎不占本机，声音发给微软）。
- **不想开口就打字**：热键呼出输入条，翻译后进气泡、照样朗读；常说的话存成常用语，一键发送。
- **接别的软件**（默认关）：[本机接口](docs/local-api.md)给 OBS 加字幕、给脚本和 Stream Deck 控制，翻译接口兼容 DeepLX。
- **桌宠**（默认关）：吉祥物在桌面上陪你，听你说话，话泡里就是你发到 VRChat 的那句。
- **音效包**：拖进自己的音频，热键放进虚拟麦克风；每条单独调音量，可一键对齐响度。不内置任何音效。
- **统计**：逐句识别与翻译耗时、使用日历和活跃时段、常去的世界和常聊的人（只在本机算）；译文表格可导出 CSV / SRT。
- **省心**：不用账号和密钥；20 种语言还能自己加；界面 7 种语言。

## 安装

1. 到 [Releases](https://github.com/lco117/LCSAY/releases) 下载 `LCSAY-<版本>-win64-Setup.exe`（或便携 zip）。支持 Windows 10 / 11。
   目前安装包还没有代码签名，Windows 可能弹出「Windows 已保护你的电脑」：
   点 **更多信息** → **仍要运行** 即可。便携 zip 不需要安装；每个版本的 `SHA256SUMS.txt`
   里有 SHA-256，可以核对下载文件。
2. 新装默认用本地 Qwen3-ASR：到「语音识别」页按提示下载模型（811 MiB，国内默认走 ModelScope）。想马上就说，可以先换成 Edge 在线识别（声音发给微软）。
3. 在 VRChat 里打开 OSC，选麦克风和语言。解除静音说话，静音结束；也可以按 `Shift+Alt+T` 开始和结束。

更多：[使用说明](docs/USAGE_CN.md) · [常见问题](docs/FAQ.md)。从源码运行（Python 3.10+）：

```powershell
git clone https://github.com/lco117/LCSAY
cd LCSAY
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\pip install -e .
.venv\Scripts\lcsay
```

## 隐私与数据流

识别默认在本机，音频不出本机；换成 Edge 在线识别后，声音会发给微软（扬声器通道开着时也包括对方的声音）。
识别出的文字会发给你配置的翻译端点（默认是公开的 Index-Translate；换成本地模型
或局域网端点就不出去）。更新检查只按日期和版本号计数，不存 IP 或标识，可关闭
（`update_home = "none"`）。历史记录只在你的硬盘上，不加密；保存录音和说话人识别（会采集对方声纹，
不采麦克风）默认关。

**匿名使用统计**：发到 `lcsay.lamacoco.live`，内容是版本号、系统和硬件概况（含显卡型号）、用的哪种
引擎、开了哪些功能、使用次数和时长、部分设置、出错的代码位置，以及一个随机生成的安装编号；不含你
说的话、识别和翻译出的文字、屏幕内容、密钥、错误消息和你的文件。每个字段见
[docs/TELEMETRY.md](docs/TELEMETRY.md)。默认开启，在「通用与关于」页可以关掉。

完整说明：[docs/PRIVACY_CN.md](docs/PRIVACY_CN.md)。

## 模型与实测

默认识别模型为 Qwen3-ASR 0.6B。「语音识别」页可选 Nemotron 3（仅英语）或 Nemotron 3.5（多语言），在 CPU 或 Vulkan 显卡上使用原生流式识别。
还可选 Qwen3-ASR 1.7B、SenseVoice Small（CPU）或 Edge 在线识别。Index-Translate 翻译支持免费端点或本地 2B 模型。耗时表、精度数据、
内存占用与模型下载见 [docs/BENCHMARKS_CN.md](docs/BENCHMARKS_CN.md)；实现见
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 路线图

已知限制：只支持 Windows；SteamVR 功能仍是实验性的；
默认翻译端点需要联网，且是免费公开服务；中文是调得最好的源语言。

## 社群

- QQ 群：`1136657020`
- Discord：<https://discord.gg/mEtQ5APEm2>
- [GitHub 讨论区](https://github.com/lco117/LCSAY/discussions)

## 声明

- 本项目与 VRChat Inc. 及哔哩哔哩无隶属关系。
- 很多地区对录下别人的声音、声纹有规定。请先征得同意并遵守当地法律，这由使用者负责。
- 识别和翻译可能出错，重要的事不要只依赖它。
- 部分在线引擎用的是非官方公开接口，可能随时失效。

## 许可

[AGPL-3.0-only](LICENSE)，Copyright (c) 2026 LCSAY contributors。可以使用、修改和再分发；分发
修改版，或让别人通过网络使用修改版时，必须按同一许可向对方提供源码。1.2.0 及更早的发行版按
MIT 发布，仍适用 MIT。第三方组件与模型许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
贡献代码需要签署 [CLA](CLA.md)。

## 致谢

- [Qwen3-ASR](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) 与 [transcribe.cpp](https://github.com/ggml-org/transcribe.cpp)
- [Silero VAD](https://github.com/snakers4/silero-vad)
- [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)
- [VRChat OSC](https://docs.vrchat.com/docs/osc-overview)

## Star 历史

<a href="https://star-history.com/#lco117/LCSAY&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/image?repos=lco117/LCSAY&type=Date&theme=dark">
    <img src="https://api.star-history.com/image?repos=lco117/LCSAY&type=Date" alt="LCSAY star history" width="720">
  </picture>
</a>
