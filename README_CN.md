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
  <img src="docs/assets/demo.gif" width="720" alt="边说边出字">
</p>

<p align="center">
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
跑，一句话还在说的时候字幕就已经在出字，说完 1 秒内译文就发上去了。

出去的是**识别出来的文字**：那段文字会发给你配置的翻译端点（默认是 B 站公开的
Index-Translate，也可以换成局域网里的 OpenAI 兼容服务，那样连文字都不出内网）。
详见下面的[隐私与数据流](#隐私与数据流)。

```
麦克风 ──► Silero VAD 切句 ──► Qwen3-ASR 识别 ──► 逐句翻译 ──► chatbox / 剪贴板 / 悬浮条
           (0.6 s 静音收尾)     (vulkan ~30x 实时)   (Index-Translate 免费端点)
```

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

商业上最接近的是 [OVR Overlay Translator](https://store.steampowered.com/app/4304620/)：
一个付费的 SteamVR overlay，在头显里做识别 + 翻译 + OCR。你整天待在 VR 里，它是件趁手的
工具。LCSAY 是同一套思路底下的**桌面管线**，并且免费。

| | LCSAY | OVR Overlay Translator |
|---|---|---|
| 授权 / 价格 | **MIT，免费** | 商业软件 |
| 本地识别 | ✅ Qwen3-ASR 0.6B，Vulkan RTF 0.031 | ✅ 本地 |
| 第二路采集（对面那个人） | ✅ WASAPI 回环 | ✅ |
| 两路同时开 | ✅ 共用一个识别队列，麦克风插队 | ✅ 两个开关可同开 |
| 屏幕 OCR | ✅ 框选识别 | ✅ 含头显内画面 |
| 本地翻译引擎 | ✅ Index-Translate 2B，随包托管 | ✅ 本地 MT |
| 语言对 | 内置 20 种（含繁体中文），可添加自定义语言 | ~30 种语言 |
| 逐句耗时统计（识别 / 翻译 / 发送） | ✅ | — |
| chatbox 并条（3 句 / 140 字 / 最小间隔） | ✅ 合并，不覆盖 | — 逐条覆盖 |
| 剪贴板出口 + 自动粘贴 | ✅ | — |
| 只有自己能看到的字幕 | ✅ 桌面悬浮条 | ✅ 头显内 |
| SteamVR overlay（世界 / 手腕 / 面板） | ❌ 只有桌面悬浮条 | ✅ |
| 手柄 / 手势 / 头显内虚拟键盘 | ❌ | ✅ |
| TTS（把译文念出来） | ❌ | — |
| 界面语言 | 7 | 3 |
| 隐私 | 音频不出本机；识别出的文字**只**发给你配置的端点（指到局域网就是完全离线） | 完全离线 |
| 遥测 | 无；更新检查只按日期与版本号计数（见隐私一节），可关 | — |

这张表读起来是：LCSAY 赢在**管线**——可测量的逐句耗时、不会互相覆盖的并条、三种出口、
完全离线的选项；输在**VR 那层壳**。想要手腕上挂一块面板就买它的；想要从说话到可读文字
的最短桌面路径，用这个。

## 它不做什么（有意为之）

不做 TTS、不做桌宠、不做对话机器人、不做 WebUI。这个项目只保留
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
| 识别 | Qwen3-ASR 0.6B Q8_0（transcribe.cpp） | CPU 0.218 RTF（约 4.6 倍实时）；Vulkan 0.031 RTF（约 32.7 倍实时，显存增量约 1.1 GB） |
| 切句 | Silero VAD v4 ONNX | 512 采样点一帧、带迟滞双阈值，不做切句就没有"一句"这个概念 |
| 流式 | 滚动窗口重解码 | transcribe.cpp 里 Qwen3-ASR `supports_streaming=False`，只能自己重解码 + 最长公共前缀分稳定/猜测 |
| 翻译 | Index-Translate（Index-Nailong-9B） | 免费、无需密钥、单句往返中位 0.35 s（热连接）；散文形式一次只要 1 条译文最省 |
| 输出 | OSC `/chatbox/input` | VRChat 原生气泡，单条硬限 144 字符 |

### 实测数据（每种模式都单独测）

测试机：i5-12450H（8 核 12 线程）/ RTX 3060 Laptop / Windows 11 26300 /
Python 3.13.3 / transcribe-cpp 0.4.2。输入是仓库里的 `tests/assets/zh_test.wav`
（16 kHz 单声道，6.862 s 中文）。**这些数字不是估的**，是用
`python scripts/bench.py` 现跑出来的，脚本在仓库里，谁都能复现。

| 环节 | 模式 | 加载 | 首次/预热 | 稳态 | 相对实时 |
|---|---|---|---|---|---|
| VAD 切句 | Silero v4 ONNX (CPU) | — | — | 1.53 ms / 帧（32 ms 帧） | 21× |
| ASR | **cpu**（不占显存） | 0.91 s | 0.56 s | **1.494 s** / 6.86 s 音频（RTF 0.218） | 4.6× |
| ASR | **vulkan**（GPU） | 1.85 s | 0.19 s | **0.210 s** / 6.86 s 音频（RTF 0.031） | 32.7× |

| 翻译（Index-Translate，B 站默认端点） | 握手 `GET /models` | 冷启动首句 | 热连接中位 | 最小 / 最大 |
|---|---|---|---|---|
| 中文 → 日语 | 0.13 s | 0.50 s | **0.35 s** | 0.31 / 0.38 s |
| 中文 → 英语 | 0.10 s | 0.37 s | **0.36 s** | 0.31 / 0.39 s |

| 端到端（6.86 s 音频 → 识别 → 翻译） | 识别 | 翻译 | 合计 | 端到端 RTF |
|---|---|---|---|---|
| ASR = cpu | 1.68 s | 0.46 s | **2.14 s** | 0.312 |
| ASR = vulkan | 0.23 s | 0.44 s | **0.67 s** | 0.098 |

几个能直接读出来的结论：

- **vulkan 比 cpu 快约 7 倍**，代价是常驻显存（权重 805 MiB + 调度缓冲，实测进程增量约 1.1 GB）。
  和游戏抢显存就切 cpu，端到端也只是从 0.67 s 涨到 2.14 s，仍然在"说完一句的间隙"里。
- **翻译不是瓶颈**：热连接 0.35 s，真正的大头在你的静音判定（`min_silence_ms` 默认 600 ms）
  与 chatbox 节流（`min_interval_s` 默认 3.5 s）。
- **冷启动要预热**：新连接第一次请求多付一次 TCP+TLS（实测 0.50 s vs 热 0.35 s），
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

需要 Python 3.10+（开发用 3.13；发版包钉在 3.13.18，要它自带的 OpenSSL 3.5）。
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
