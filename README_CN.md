<p align="center">
  <img src="docs/assets/lcsay-icon.png" width="104" height="104" alt="LCSAY 图标">
</p>

<h1 align="center">LCSAY</h1>

<p align="center">
  <b>说一句，屏幕和 VRChat 气泡里立刻出现译文。</b><br>
  <a href="README.md">English</a> | <b>中文</b>
</p>

<p align="center">
  <a href="https://github.com/lco117/LCSAY/actions/workflows/build.yml"><img src="https://github.com/lco117/LCSAY/actions/workflows/build.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/lco117/LCSAY/releases/latest"><img src="https://img.shields.io/github/v/release/lco117/LCSAY?label=release" alt="最新版本"></a>
  <a href="https://github.com/lco117/LCSAY/releases"><img src="https://img.shields.io/github/downloads/lco117/LCSAY/total?label=downloads" alt="下载量"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-4da3ff" alt="Windows 10 / 11">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-4da3ff" alt="MIT"></a>
  <img src="https://img.shields.io/badge/UI%20languages-7-4da3ff" alt="7 种界面语言">
</p>

<p align="center">
  <b>⚡ 说完 → 译文出现在 VRChat 聊天框，约 <code>0.8–1.1 秒</code></b><br>
  <sub>约 0.2–0.3 秒先亮起「正在输入…」· 3.9 秒的一句：中位 0.75–0.93 秒 · 6.9 秒：1.05–1.14 秒 · 只用 CPU：1.7–2.4 秒<br>
  RTX 3060 笔记本、热键模式、默认翻译端点，2026-12-03 实测 — <a href="#实测数据每种模式都单独测">明细与复现方法</a></sub>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" width="720" alt="边说边出字">
</p>

<p align="center">
  <a href="#为什么选-lcsay">为什么选它</a> ·
  <a href="#跟同类比">同类对比</a> ·
  <a href="#安装">安装</a> ·
  <a href="docs/USAGE_CN.md">使用</a> ·
  <a href="docs/FAQ.md">常见问题</a> ·
  <a href="#路线图">路线图</a> ·
  <a href="docs/ARCHITECTURE.md">架构</a> ·
  <a href="https://github.com/lco117/LCSAY/discussions">讨论区</a>
</p>

LCSAY 是一个 Windows 桌面小工具，把麦克风里说的话实时翻译成目标语言，输出到
**VRChat chatbox（OSC）**、**系统剪贴板**和**屏幕底部的悬浮字幕条**。

它不是"录音 → 上传云 → 等文字"的那类工具：**音频不出本机**，识别（ASR）在本机
跑，一句话还在说的时候字幕就已经在出字，说完约 1 秒译文就发上去了。

出去的是**识别出来的文字**：那段文字会发给你配置的翻译端点（默认是 B 站公开的
Index-Translate，也可以换成局域网里的 OpenAI 兼容服务，那样连文字都不出内网）。
详见下面的[隐私与数据流](#隐私与数据流)。

```
麦克风 ──► Silero VAD 切句 ──► Qwen3-ASR 识别 ──► 逐句翻译 ──► chatbox / 剪贴板 / 悬浮条
           (0.6 s 静音收尾)     (vulkan ~30x 实时)   (Index-Translate 免费端点)
```

## 为什么选 LCSAY

### 快

话一识别出来就亮起「正在输入…」，说完约 0.8–1.1 秒译文就到（显卡模式）。**话还没说完，字幕已经在出**。
应用里每一句都显示自己的识别耗时和翻译耗时。

### 识别准：Qwen3-ASR，就在你电脑上

公开测试集与压力测试的错误率（越低越好），出自
[Qwen3-ASR 技术报告](https://arxiv.org/abs/2601.21337)：

| 测试集 | **Qwen3-ASR 0.6B**（LCSAY） | Whisper large-v3 |
|---|--:|--:|
| 普通话 AISHELL-2 | **3.15** | 5.06 |
| 普通话 SpeechIO | **3.44** | 7.56 |
| 普通话 FLEURS | **2.88** | 4.09 |
| 普通话 Common Voice | **6.20** | 12.91 |
| 粤语 FLEURS | **5.79** | 9.18 |
| 极端噪声普通话（Qwen 内部测试集） | **17.88** | 63.17 |

四个公开普通话测试集上错误少 30%–52%，而模型小到可以和游戏一起跑。这是模型作者给出的原始权重
成绩（LCSAY 用的是 Q8 量化版）。英语大致持平；很多其他语言上 Whisper large-v3 仍强于 0.6B。

- **热词表**：朋友昵称、角色名、游戏术语，按你写的写法识别出来。

### 翻译准：Index-Translate

出自 B 站[公开评测](https://github.com/bilibili/Index-Translate/blob/main/docs/evaluation.md)
（越高越好）：

| 模型 | WMT24++（COMET-22） | WMT26（评审打分） | 指令遵循（IFscore） |
|---|--:|--:|--:|
| **Index-Translate 9B**（默认端点同系） | **0.8601** | 75.35 | **0.8209** |
| **Index-Translate 2B**（LCSAY 本地模型） | 0.8489 | 60.26 | 0.7569 |
| Hy-MT2 7B | 0.8593 | 60.51 | 0.6079 |
| Hy-MT2 1.8B | 0.8401 | 49.35 | 0.4932 |
| TranslateGemma 12B | 0.8524 | 71.19 | 0.3068 |
| Gemini 3.5 Flash Lite | 0.8497 | 79.52 | 0.6374 |
| GPT-5.6-Sol | 0.8469 | 89.10 | 0.7624 |

能在本机跑的 2B 模型三项都高于 Hy-MT2 1.8B。这是厂商自测数据；WMT26 评审打分上大型前沿模型仍更高，
表里也没有 Google 翻译和 DeepL。默认端点用的是 `Index-Nailong-9B`，上游说明它是
Index-Translate 9B 与长文档翻译能力的合并版。

### 为对话打磨的聊天框

- **「正在输入…」提示**：话一识别出来就亮，对方知道要等你。
- **显示什么你说了算**：只发译文，或「译文 (原文)」；多句之间分行、空格隔开，或直接接在后面；
  中文译文还能带拼音行。
- **翻页不拆散对照**：在 VRChat 的 144 字符、9 行限制内分页，每页的译文和原文对得上。
- **翻页节奏可调**：每页停留秒数（默认 5）、翻页上限、单条字符上限，以及单条最短停留
  （默认 3.5 秒），不会没读完就被盖掉。
- **短句自动并条**：合进同一个气泡，不会一句一闪。

### 字幕、剪贴板、屏幕

- **实时字幕悬浮条**：屏幕底部、鼠标穿透；已确认的字亮色，还在猜的浅色，带电平波形。
  三种尺寸、深浅主题、透明度和位置可调。
- **写入系统剪贴板并自动粘贴**：写译文、原文或两者；向前台窗口整段粘一次或每句都粘，延迟可调。
- **对面的声音**显示在固定小窗里，可拖动、缩放、换配色字号。
- **屏幕 OCR**：按快捷键框一下就出译文，识别结果可顺手写进剪贴板。

### 统计与会话表格

每一句的时间、来源、原文、译文、识别毫秒、翻译毫秒和聊天框实际发出的内容，可搜索、导出
CSV / SRT。统计页有 20 多项计数、14 天柱状图和目标语言分布，只存数字。

<img src="docs/assets/ui-dark-table.png" width="720" alt="带逐句耗时的会话表格">

<img src="docs/assets/ui-dark-stats.png" width="720" alt="统计页">

### 省心、隐私

不用账号、密钥、头显和 SteamVR。深浅两套界面、7 种语言、首次启动有向导。MIT 开源，没有埋点和
崩溃上报，密钥用 Windows DPAPI 加密，更新包要过 Ed25519 + ML-DSA-87 两个签名才安装。唯一计数的是
更新检查（按日期与版本号），且可以关。

## 它做什么

- **实时语音翻译**：内置 20 种语言可选（含繁体中文），还能自己添加，`源 → 目标` 在「翻译」页两下拉框里配，不是写死的中文出外语
- **中文拼音**：译文是中文时可以分三行带上「中文 / pīnyīn / (原文)」
- **边说边出字**：滚动窗口重解码，已确认部分亮色、还在猜的部分浅色
- **两种说话方式**：按一下热键定界（默认），或常开连续监听让 VAD 自动切句
- **两路采集**：麦克风，加上扬声器的 WASAPI 回环（也就是通话里对面那个人说的话）。
  两路各有自己的热键、语言对和出口
- **屏幕 OCR**：在屏幕任意位置框一块，里面的字走同一条「翻译 → 输出」管线
- **三种出口**：VRChat chatbox（OSC）、系统剪贴板、屏幕底部悬浮条
- **零密钥可用**：默认接 B 站公开的 Index-Translate 端点，装完就能翻
- **可换端点**：任何 OpenAI 兼容端点（本机网关 / DeepSeek / Ollama）都能接
- **界面 7 种语言**：中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский，
  「关于 → 界面语言」里切换，立刻生效、不用重启
- **统计页**：说了多少句、多少字、累计说话多久、平均识别/翻译耗时、被守卫拦了多少句⋯⋯
  共 20 多项，附最近 14 天柱状图与目标语言分布；**只记数字，不记文本**

## 跟同类比

大家常拿来对比的三个：
[VRCT](https://github.com/misyaguziya/VRCT)、
[Kikitan Translator](https://github.com/YusufOzmen01/kikitan-translator) 和
Steam 上的 [OVR Overlay Translator](https://store.steampowered.com/app/4304620/)。

| | LCSAY | VRCT | Kikitan Translator | OVR Overlay Translator |
|---|---|---|---|---|
| 价格 / 授权 | 免费，MIT | 免费，MIT（一个 OCR 模型仅限 VRCT） | 免费，MIT | Steam 付费（US$8.99），闭源 |
| 需要 VR 头显 | 不需要 | 不需要 | 不需要 | 需要（SteamVR，仅限 VR） |
| 语音识别 | **本地**（Qwen3-ASR） | 默认 Google 在线；可选本地 Whisper 或云端 API | 仅在线（Bing、Groq、Gemini） | 本地（Qwen3-ASR）或在线 |
| 翻译 | 默认免费公开端点；可换本地模型或任意 OpenAI 兼容端点 | **默认本地**（CTranslate2）；另有多种在线引擎和大模型 | 仅在线（Google、Groq、Gemini） | 内置在线、自带密钥，或本地 Hy-MT2 |
| VRChat 聊天框（OSC） | ✅ | ✅ | ✅ | ✅ |
| 识别对面的声音 | ✅ | ✅ | ✅ | ✅ |
| 屏幕 OCR | ✅ 任意框选 | 仅 VRChat 聊天气泡 | ❌ | ✅ 头显内画面 |
| 剪贴板出口 + 自动粘贴 | ✅ | ✅ | — | — |
| 中文译文带拼音 | ✅ | —（有日语罗马音） | — | — |
| SteamVR overlay | ❌ 只有桌面端 | ✅ 含 VR 内操作界面 | ✅ | ✅ 世界 / 手腕、手柄操作 |
| 把译文念出来（TTS） | ❌ | —（可接外部工具） | — | ✅ 支持声音克隆 |
| 界面语言 | 7 | 5 | 4 | 20 种以上 |
| 使用遥测 | 无（更新检查按日期与版本号计数，可关） | 匿名统计，默认开启，可关 | — | — |

以上内容于 2026 年 12 月对照各项目的 README、文档、商店页核实（VRCT 与 Kikitan 还查了源码）。
「—」表示没有找到相应功能或说明，不代表一定没有。这几个项目更新很快，有出入欢迎提 issue 指正。

**怎么选**

- **LCSAY**：想要不做任何设置就在自己电脑上识别，桌面或配合 VR 使用，需要拼音或繁体中文，不要遥测。
- **VRCT**：想要最多的引擎选择、VR 内操作界面或 OBS 浏览器源。
- **Kikitan**：不介意云端识别，想要小巧简单。
- **OVR Overlay Translator**：整天戴着头显，需要对 VR 画面做 OCR、手柄操作和语音朗读。
  它标注的最低配置是 16 GB 内存和 GTX 1060 6GB。

## 它不做什么（有意为之）

不做桌宠、不做对话机器人、不做 WebUI。TTS 还没有，是[路线图](#路线图)上的下一项。目前这个项目只保留
**识别（qwen3asr）+ 翻译（biliapi）+ 输出** 三段，其余在别处维护。

## 隐私与数据流

先把边界说清楚：**麦克风音频不出本机，识别出来的文字会出网**（除非你把端点换到局域网）。

| 数据 | 去哪儿 | 存在哪 | 怎么关 |
|---|---|---|---|
| 麦克风音频 | **不出本机**（Silero VAD + Qwen3-ASR 都在本地进程里跑） | 只在内存里，说完即弃 | — |
| 识别出的文字 + 译文 | 发给你配置的翻译端点；默认是 B 站公开的 `index-translate.bilibili.com` | — | 「翻译」页把引擎切成局域网/本机的 OpenAI 兼容端点，文字就只走内网 |
| 每句原文与译文 | 不联网 | `%LOCALAPPDATA%\LCSAY\history.jsonl`（明文 JSONL，无上限） | 「首页 → 清空」只清界面；要真删就删这个文件，或把它设成只读 |
| `api_key` / `update_token` | 不联网 | `config.json`，用 **Windows DPAPI** 加密（`dpapi:` 前缀），绑定当前账户 | 清空设置项即删除 |
| 配置文件与日志 | 不联网 | `%LOCALAPPDATA%\LCSAY\`，ACL 已收紧到「本账户 + SYSTEM + 管理员」 | 删目录即可 |

补充几条实话：

- **没有埋点、崩溃上报或启动统计**。会连出去的有：你配的翻译端点、更新检查与下载，以及你点了
  下载才发生的模型 / 运行时 / 显卡加速库下载（ModelScope、Hugging Face 及其镜像、GitHub
  及其代理、PyPI 镜像；每个文件都钉了 SHA-256）。更新检查先走 `lcsay.lamacoco.live`（一个
  Cloudflare Worker，转发 GitHub 的版本信息与 `SHA256SUMS.txt` / `.sig`，失败再退回镜像和
  GitHub）。它只按**日期 × 版本号 × 类型**累加计数，不存 IP、设备或账户标识，说的话一个字都
  不发过去；用途是让维护者知道还有多少人停在旧版本。在 `config.json` 里设
  `update_home = "none"` 或设环境变量 `LCSAY_UPDATE_HOME=none` 即可关闭。安装包本身不经过它；
  而且校验和的签名用程序内置公钥验证，中转只能影响快慢，影响不了装进去的是什么。
- **历史记录是明文**（`history.jsonl`）。这是刻意的取舍：要能直接 `grep` 与导入 Excel。
  介意的话把它指向加密盘，或者用完就删。
- **更新与模型都做完整性校验**：更新包必须哈希对得上、且校验和带 Ed25519 与 ML-DSA-87
  两个有效签名才安装；ASR 模型钉死了官方 SHA256（`f081b2d5…`，与 HuggingFace `lfs.oid`
  一致），镜像不给哈希就拒绝安装，应急可设 `LCSAY_SKIP_MODEL_HASH=1` 绕过。
- **聊天框输出走本机 OSC**（默认 `127.0.0.1:9000`），不经过任何服务器。

## 为什么是这个组合

| 环节 | 选择 | 实测理由 |
|---|---|---|
| 识别 | Qwen3-ASR 0.6B Q8_0（transcribe.cpp） | CPU 0.224 RTF（约 4.5 倍实时）；Vulkan 0.029 RTF（约 34 倍实时，显存增量约 1.1 GB） |
| 切句 | Silero VAD v4 ONNX | 512 采样点一帧、带迟滞双阈值，不做切句就没有"一句"这个概念 |
| 流式 | 滚动窗口重解码 | transcribe.cpp 里 Qwen3-ASR `supports_streaming=False`，只能自己重解码 + 最长公共前缀分稳定/猜测 |
| 翻译 | Index-Translate（Index-Nailong-9B） | 免费、无需密钥、单句往返中位 0.54–0.69 s（热连接，2026-12-03）；散文形式一次只要 1 条译文最省 |
| 输出 | OSC `/chatbox/input` | VRChat 原生气泡，单条硬限 144 字符 |

### 实测数据（每种模式都单独测）

测试机：i5-12450H（8 核 12 线程）/ RTX 3060 Laptop / Windows 11 26300 /
Python 3.13.3 / transcribe-cpp 0.4.2，2026-12-03 实跑。输入是仓库里的 `tests/assets/zh_test.wav`
（16 kHz 单声道，6.862 s 中文）。**这些数字不是估的**，是用
`python scripts/bench.py` 和 `python scripts/bench_chatbox.py` 现跑出来的，脚本在仓库里，谁都能复现。
联网耗时取决于你的网络和端点负载。

**说完 → 聊天框报文**（识别 + 翻译 + OSC 发送，10 次中位；不含 VAD 静音等待、气泡节流和 VRChat
自己的渲染）：

| ASR | 中文 → | 音频 | 识别 | 翻译 | **合计** | 最小 / 最大 |
|---|---|---|---|---|---|---|
| vulkan | 日语 | 3.9 s | 0.17 s | 0.58 s | **0.75 s** | 0.68 / 1.04 s |
| vulkan | 英语 | 3.9 s | 0.16 s | 0.75 s | **0.93 s** | 0.80 / 1.16 s |
| vulkan | 日语 | 6.9 s | 0.33 s | 0.74 s | **1.05 s** | 1.01 / 1.25 s |
| vulkan | 英语 | 6.9 s | 0.24 s | 0.90 s | **1.14 s** | 1.00 / 1.34 s |
| cpu | 日语 | 3.9 s | 1.03 s | 0.65 s | **1.70 s** | 1.54 / 1.86 s |
| cpu | 英语 | 3.9 s | 1.04 s | 0.67 s | **1.71 s** | 1.66 / 2.45 s |
| cpu | 英语 | 6.9 s | 1.58 s | 0.73 s | **2.34 s** | 2.29 / 2.68 s |
| cpu | 日语 | 6.9 s | 1.58 s | 0.79 s | **2.36 s** | 2.21 / 2.57 s |

常开监听（VAD）模式下，再加上判定一句话结束的静音时长（默认 600 ms）。

| 环节 | 模式 | 加载 | 首次/预热 | 稳态 | 相对实时 |
|---|---|---|---|---|---|
| VAD 切句 | Silero v4 ONNX (CPU) | — | — | 1.60 ms / 帧（32 ms 帧） | 20× |
| ASR | **cpu**（不占显存） | 0.64 s | 0.54 s | **1.540 s** / 6.86 s 音频（RTF 0.224） | 4.5× |
| ASR | **vulkan**（GPU） | 1.54 s | 0.13 s | **0.202 s** / 6.86 s 音频（RTF 0.029） | 34× |

| 翻译（Index-Translate，B 站默认端点） | 握手 `GET /models` | 冷启动首句 | 热连接中位 | 最小 / 最大 |
|---|---|---|---|---|
| 中文 → 日语 | 1.11 s | 0.72 s | **0.54 s** | 0.52 / 0.74 s |
| 中文 → 英语 | 0.79 s | 0.60 s | **0.69 s** | 0.53 / 0.84 s |

| 端到端（6.86 s 音频 → 识别 → 翻译，单次） | 识别 | 翻译 | 合计 | 端到端 RTF |
|---|---|---|---|---|
| ASR = cpu | 1.51 s | 0.87 s | **2.38 s** | 0.347 |
| ASR = vulkan | 0.23 s | 0.84 s | **1.07 s** | 0.157 |

几个能直接读出来的结论：

- **vulkan 比 cpu 快约 7 倍**，代价是常驻显存（权重 805 MiB + 调度缓冲，实测进程增量约 1.1 GB）。
  和游戏抢显存就切 cpu，端到端也只是从约 1 s 涨到约 2.3 s，仍然在"说完一句的间隙"里。
- **翻译耗时主要是网络**：这里 0.5–0.9 s。其余延迟来自你的静音判定（`min_silence_ms` 默认 600 ms）
  与 chatbox 节流（`min_interval_s` 默认 3.5 s）。
- **冷启动要预热**：新连接第一次请求多付一次 TCP+TLS（握手实测约 1 s），
  所以每次开始说话前先 `GET /models` 握手。

## 安装

### 方式一：一键安装包（推荐）

从 [Releases](https://github.com/lco117/LCSAY/releases) 下载：

- `LCSAY-<版本>-win64-Setup.exe` —— 双击安装，只装程序和快捷方式，**安装过程不下载模型**
  （装完立刻结束）。识别模型（约 811 MiB，即 850 MB）在程序里下：首次启动会问你一次，
  之后随时可以在「语音识别」页下载，24 路并发 + 断点续传；首选源是
  [魔搭镜像](https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf)，国内实测 20~35 MB/s，811 MiB 约半分钟。
- `LCSAY-<版本>-win64.zip` —— 便携版。解压后运行 `install.bat` 做一键安装
  （复制到 `%LOCALAPPDATA%\Programs\LCSAY`、建快捷方式；模型同样在程序界面里下，
  装好后配置与模型在安装目录的 `data\` 里），
  或者直接双击 `LCSAY.exe` 用绿色模式跑。

首次启动如果没有模型，程序会自己弹窗问你要不要下载，不需要手动找文件。

### 方式二：从源码跑

```powershell
git clone https://github.com/lco117/LCSAY
cd lcsay
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\pip install -e .
.venv\Scripts\lcsay            # 启动界面
```

开发装依赖用 `requirements-dev.txt` 就够；**出包**走的是带 sha256 的
`requirements-lock.txt`（`pip install --require-hashes`），改了依赖要重跑
`scripts/gen_requirements_lock.ps1`，详见 [发布流程](docs/RELEASE.md)。

需要 Python 3.10+（开发用 3.13；发版包钉在 3.13.17，要它自带的 OpenSSL 3.5）。
`transcribe-cpp` 自带 ggml 的 CPU 与 Vulkan 原生库，不用另装 CUDA（打包版的 Vulkan 库
是按需下载的）。

### 模型

| 文件 | 大小 | 来源 | 是否随包 |
|---|---|---|---|
| `Qwen3-ASR-0.6B-Q8_0.gguf` | 811 MiB（850 MB） | [handy-computer/Qwen3-ASR-0.6B-gguf](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) | 首次运行下载 |
| `silero_vad_v4.onnx` | 1.7 MB | [snakers4/silero-vad](https://github.com/snakers4/silero-vad)（MIT） | 已内置 |

GGUF 的国内镜像（字节与原版一致，SHA-256 已钉死）：

- 魔搭 ModelScope：<https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf>
  —— 程序默认首选源，Apache-2.0，仓库里带 LICENSE / NOTICE / 归属说明
- HF 上游：<https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf>

手动下载也可以，放到 `%LOCALAPPDATA%\LCSAY\models\`：

```powershell
lcsay --fetch-model                 # 默认魔搭 CDN（国内 20~35 MB/s），失败自动换 hf-mirror
lcsay --fetch-model --mirror huggingface   # 也可以 modelscope / hf-mirror
```

想临时换源不用重打包：`set LCSAY_MODEL_MIRROR_URL=<完整文件 URL>` 或
`set LCSAY_MODELSCOPE_REPO=<owner>/<repo>`；并发数 `LCSAY_MODEL_CONNECTIONS`（默认 24）。

程序会依次在下面这些位置找模型，找到就用，不会重复下载：

1. `%LOCALAPPDATA%\LCSAY\models\`（装了就用这个）
2. 当前目录 / 仓库根目录的 `models\`
3. HuggingFace 缓存 `~\.cache\huggingface\hub\models--handy-computer--Qwen3-ASR-0.6B-gguf\`

## 使用

两种说话方式、实时字幕、译文表格、悬浮条、剪贴板、统计页、全部设置项、命令行与
打包发布流程，都在单独一页：**[docs/USAGE_CN.md](docs/USAGE_CN.md)**。

第一天真正要做的三件事：

1. 打开 `LCSAY.exe`，先选**驱动**再选**麦克风**
2. 在「翻译」页选好 `源 → 目标`
3. 按 `Shift+Alt+T` 说一句，再按一下——译文会同时进 chatbox、剪贴板和悬浮条

## 目录结构

```
src/lcsay/
  ui/             PySide6 界面：无边框主窗口、各页面、托盘、向导、更新、浮动小窗
  engine.py       编排：采集 → 字幕 → 识别 → 翻译队列 → 输出
  asr.py          Qwen3-ASR 会话（transcribe.cpp）
  stream_asr.py   滚动窗口伪流式（稳定/猜测前缀）
  vad.py          Silero VAD v4 流式切段
  audio.py        设备枚举 / 原生采样率采集 / 重采样 / 环形缓冲
  translator.py   Index-Translate 与 OpenAI 兼容端点、散文路、容错解析
  incr.py         逐句同传队列（并发、守卫、有序发布、并条）
  chunking.py     chatbox 装箱（140 字符、对齐切分）
  romanize.py     中文拼音
  zhconv.py       简繁转换
  outputs.py      OSC chatbox / 剪贴板 / 历史
  models.py       模型定位与断点续传下载
  settings.py     扁平配置 + 端点预置
  hotkey.py       Win32 全局热键
  cli.py          命令行
tests/            单元测试（解析器 / 装箱 / 队列 / VAD / 设置）
scripts/          构建、打包、一键安装、截图与演示动图、文档检查
installer/        Inno Setup 安装脚本
docs/             使用说明、FAQ、架构、同类对比
```

关键模块补一句（其余见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)）：

| 文件 | 负责什么 |
|---|---|
| `src/lcsay/i18n.py` | 界面多语言。msgid 就是中文原文，缺翻译回退中文；译文在 `locales/*.json` |
| `src/lcsay/secrets.py` | `api_key` / `update_token` 的 DPAPI 加密与配置文件 ACL 收紧 |
| `src/lcsay/fonts.py` | 按界面语言选系统字体链（不随包带字体） |
| `src/lcsay/ui/window.py` | 无边框窗口 + 自绘标题栏，保留贴边分屏、系统缩放边框与阴影 |
| `src/lcsay/ui/overlay_bar.py` | 底部字幕悬浮条（鼠标穿透） |
| `src/lcsay/stats.py` | 使用统计：只累计数字与耗时，落盘 `stats.json` |
| `scripts/bench.py` | 实测数据采集（VAD / ASR 两种后端 / 翻译 / 端到端），README 里的表就是它跑出来的 |
| `scripts/make_screenshots.py` | 真起一次 GUI 抓所有截图（支持 `--lang` 出多语言界面图） |
| `scripts/make_demo_gif.py` | 逐帧驱动真的 `OverlayBar`，编码出 `docs/assets/demo.gif`（调色板 + LZW + 帧差分，不用 Pillow） |
| `scripts/check_readme.py` | 文档的 CI 门禁：失效的相对链接、中英章节漂移、缺图 |
| `scripts/check_gif.py` | 把 `demo.gif` 的像素真解出来数一遍，某帧几乎没画出东西就报错——结构合法的 GIF 也可能什么都不显示 |

## 路线图

不是承诺清单，是实际在做的顺序。

| | 项目 | 状态 |
|---|---|---|
| ✅ | 扬声器回环（对面那个人的声音）· 屏幕 OCR · 本地翻译引擎 | 1.1 已发 |
| 🔜 | **TTS**：把译文念进耳机，也念进虚拟麦克风 | 下一个 |
| 🔜 | **术语表**：人名、技能名、游戏术语强制按指定译名翻 | 下一个 |
| 🔜 | **SteamVR overlay**（世界 / 手腕 / 面板）+ 手柄输入 | 计划中 |
| 💭 | 出口插件：WebSocket、Twitch 聊天、SRT 录制 | 探索中 |
| 💭 | 每项设置配一句人话解释（OVR 这点做得比我们好） | 探索中 |

哪个用法你觉得该提前，去[讨论区](https://github.com/lco117/LCSAY/discussions)说一声。

## 已知限制

- **只支持 Windows**：悬浮条的鼠标穿透、全局热键、剪贴板都是 Win32 调用。
- **需要联网**：翻译走公网端点。要完全离线就把引擎切成局域网里的兼容端点
  （vLLM / Ollama 都行）。
- **Index-Translate 是公开免费端点**：限流与可用性不受本项目控制，重了或挂了就
  换成自己的端点，程序对此有重连与重试，但不会也不该保证它一直在。
- **Vulkan 后端会和游戏抢显存**：805 MiB 常驻，显存吃紧就用 cpu（延迟高 5~10 倍）。
- **自动更新依赖 GitHub Release**：私有仓库需要只读 token；源码运行时只提示、不自动替换（请 `git pull`）
- **识别语言默认中文**：源语言在「翻译」页可换，但提示词、切句规则与守卫
  目前是按「中文口语 → 目标语言」调优最充分的；非中文源语言能用，只是调优程度不同。
  界面语言另有一份独立清单（7 种，见上）。

## 许可

MIT。第三方组件与模型许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

- [Qwen3-ASR](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) 与 [transcribe.cpp](https://github.com/ggml-org/transcribe.cpp)
- [Silero VAD](https://github.com/snakers4/silero-vad)
- [VRChat OSC](https://docs.vrchat.com/docs/osc-overview)

## Star 走势

<a href="https://star-history.com/#lco117/LCSAY&Date">
  <img src="https://api.star-history.com/svg?repos=lco117/LCSAY&type=Date" width="620" alt="Star 走势">
</a>
