<p align="center">
  <img src="docs/assets/lcsay-icon.png" width="104" height="104" alt="LCSAY 图标">
</p>

<h1 align="center">LCSAY</h1>

<p align="center">
  <b>说一句，屏幕和 VRChat 气泡里立刻出现译文。</b><br>
  <a href="README.md">English</a> | <b>中文</b>
</p>

<p align="center">
  <img src="docs/assets/ui-dark-vad-caption.png" width="720" alt="连续监听 + 实时字幕">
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

- **实时语音翻译**：源语言可选（中文 / 英语 / 日语 / 韩语 / 西语 / 法语 / 德语 / 俄语），
  目标语言同样任意，`源 → 目标` 在「翻译」页两下拉框里配，不是写死的中文出外语
- **边说边出字**：滚动窗口重解码，已确认部分亮色、还在猜的部分浅色
- **两种说话方式**：按一下热键定界（默认），或常开连续监听让 VAD 自动切句
- **两路采集**：麦克风，加上扬声器的 WASAPI 回环（也就是通话里对面那个人说的话）。
  两路各有自己的热键、语言对和出口
- **屏幕 OCR**：在屏幕任意位置框一块，里面的字走同一条「翻译 → 输出」管线，
  可以一次性读，也可以持续盯着
- **三种出口**：VRChat chatbox（OSC）、系统剪贴板、屏幕底部悬浮条
- **零密钥可用**：默认接 B 站公开的 Index-Translate 端点，装完就能翻
- **可换端点**：任何 OpenAI 兼容端点（本机网关 / DeepSeek / Ollama）都能接
- **界面 7 种语言**：中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский，
  「模型与关于 → 界面语言」里切换，立刻生效、不用重启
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
| 屏幕 OCR | ✅ 一次性与持续 | ✅ 含头显内画面 |
| 本地翻译引擎 | ✅ Index-Translate 2B，随包托管 | ✅ 本地 MT |
| 逐句耗时统计（识别 / 翻译 / 发送） | ✅ | — |
| chatbox 并条（3 句 / 140 字 / 最小间隔） | ✅ 合并，不覆盖 | — 逐条覆盖 |
| 剪贴板出口 + 自动粘贴 | ✅ | — |
| SteamVR overlay（世界 / 手腕 / 面板） | ❌ 只有桌面悬浮条 | ✅ |
| 手柄 / 手势 / 头显内虚拟键盘 | ❌ | ✅ |
| TTS（把译文念出来） | ❌ | — |
| 界面语言 | 7 | 3 |
| 遥测 | 无 | — |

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
| 每句原文与译文 | 不联网 | `%LOCALAPPDATA%\LCSAY\history.jsonl`（明文 JSONL，无上限） | 「控制 → 清空」只清界面；要真删就删这个文件，或把它设成只读 |
| `api_key` / `update_token` | 不联网 | `config.json`，用 **Windows DPAPI** 加密（`dpapi:` 前缀），绑定当前账户 | 清空设置项即删除 |
| 配置文件与日志 | 不联网 | `%LOCALAPPDATA%\LCSAY\`，ACL 已收紧到「本账户 + SYSTEM + 管理员」 | 删目录即可 |

补充几条实话：

- **没有任何遥测**。程序里没有埋点、没有崩溃上报、没有启动统计；能连出去的只有
  「你配的翻译端点」和「GitHub Release 检查」这两条。
- **历史记录是明文**（`history.jsonl`）。这是刻意的取舍：要能直接 `grep` 与导入 Excel。
  介意的话把它指向加密盘，或者用完就删。
- **更新与模型都做完整性校验**：更新包必须带 `SHA256SUMS.txt` 且哈希对得上才安装
  （缺失直接拒绝，不是"警告后继续"）；ASR 模型钉死了官方 SHA256
  （`f081b2d5…`，与 HuggingFace `lfs.oid` 一致），镜像不给哈希就拒绝安装，
  应急可设 `LCSAY_SKIP_MODEL_HASH=1` 绕过。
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
  之后随时可以在设置页点「下载模型」，24 路并发 + 断点续传；首选源是
  [魔搭镜像](https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf)，国内实测 20~35 MB/s，811 MiB 约半分钟。
- `LCSAY-<版本>-win64.zip` —— 便携版。解压后运行 `install.bat` 做一键安装
  （复制到 `%LOCALAPPDATA%\Programs\LCSAY`、建快捷方式；模型同样在程序界面里下），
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

需要 Python 3.10+（开发与发布用 3.13）。`transcribe-cpp` 自带 ggml 的 CPU 与
Vulkan 原生库，不用另装 CUDA。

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
lcsay --fetch-model --mirror huggingface
```

想临时换源不用重打包：`set LCSAY_MODEL_MIRROR_URL=<完整文件 URL>` 或
`set LCSAY_MODELSCOPE_REPO=<owner>/<repo>`；并发数 `LCSAY_MODEL_CONNECTIONS`（默认 24）。

程序会依次在下面这些位置找模型，找到就用，不会重复下载：

1. `%LOCALAPPDATA%\LCSAY\models\`（装了就用这个）
2. 当前目录 / 仓库根目录的 `models\`
3. HuggingFace 缓存 `~\.cache\huggingface\hub\models--handy-computer--Qwen3-ASR-0.6B-gguf\`

## 使用

1. 启动 `LCSAY.exe`，界面里选**驱动**再选**麦克风**（同一支麦克风在 MME /
   DirectSound / WASAPI / WDM-KS 下各有一份，拆成两栏就不用在一长串重名里找）。识别模型默认**不会**在启动时加载（「模型与关于」页可以改）；第一次按热键时才加载（约 1~3 s，
   状态胶囊显示「加载模型…」→「就绪」）；想手动重来就点「模型与关于 → 重新加载」。
2. 按 **Shift+Alt+T** 开始说话（再按一次结束）。把「说话方式」改成
   **常开连续监听**后，主按钮和热键都变成「开始监听 / 停止监听」，一句话由 VAD 自动切。
3. 说完 1 秒左右，译文出现在 chatbox、悬浮条和「控制」页的列表里。

VRChat 侧记得开 OSC：**Action Menu → Options → OSC → Enabled**。

| 热键 | 作用 |
|---|---|
| `Shift+Alt+T` | 开始 / 结束一段说话（默认，可在设置里改） |

改热键：「模型与关于」页 → 热键右边点**录制**，下一次按键就是新热键（单按 Esc 取消）。
这个组合要是已经被别的程序抢了，下面那行会直接写清楚被谁占着 —— 像
「热键 Ctrl+Alt+A 被 QQ 占用，换一个组合再试。」，不用自己一个个试。

### 自动更新

程序启动 6 秒后会静默查一次 GitHub Release（24 小时最多一次），发现新版本时
在**窗口左下角**弹一张卡片：

```
LCSAY 1.0.1 可用                       ×
当前 1.0.0 · 新版本 67.3 MB · 下载后自动替换并重启
[ 下载并安装 ]  [ 稍后 ]  [ 跳过此版本 ]
```

![更新提示](docs/assets/update-toast.png)


点「下载并安装」就一路到底：下载（带百分比）→ 校验 SHA256 → 起一个独立脚本 →
本程序退出 → 脚本覆盖安装目录 → 自动重开新版本。旧目录会备份到
`%TEMP%\lcsay-backup-<时间戳>`，失败时脚本会用旧版本重新启动。

命令行同款：

```powershell
lcsay --check-update     # 只看有没有新版
lcsay --update           # 下载 + 校验 + 替换 + 重启
lcsay --update --no-restart
```

**仓库是 public 时不需要任何配置**。仓库暂时私有就填一个只读 token：
GitHub → Settings → Developer settings → Fine-grained tokens →
只给这一个仓库的 **Contents: Read** 权限，粘到「模型与关于」页的
`update_token`，或设环境变量 `LCSAY_GITHUB_TOKEN`（优先）。

更新只替换安装目录里的程序文件，**不动** `%LOCALAPPDATA%\LCSAY` 下的配置、
历史和 811 MiB 的模型；`portable.txt` 之类的用户文件也不会被删。

### 两种说话方式都有实时字幕

|  | 按次说话（ptt） | 常开连续监听（vad） |
|---|---|---|
| 谁决定一句话的开始/结束 | 按热键 | VAD 按静音自动切 |
| 实时字幕 | ✅ 边说边出字 | ✅ 边说边出字 |
| 字幕的作用 | 显示 **+ 把定稿句投给翻译** | **只显示**（翻译由 VAD 定段后整段识别） |
| 为什么这样分工 | 你说完就翻，延迟最低 | 避免同一句被字幕和 VAD 各投一次（会翻两遍） |

vad 模式下字幕先滚出来给你看，VAD 判定这句结束（默认静音 600 ms）后再整段识别一次
（带标点、更准），然后才翻译。停止监听时会把还没到静音时长的最后半句也补上。

![连续监听 + 实时字幕](docs/assets/ui-dark-vad-caption.png)

### 译文表格

「控制」页不是一行行纯文本，而是四列表格：**原文（STT）/ 译文 / STT 耗时 / 翻译耗时**。
两列耗时是实测量出来的：STT 那列来自识别（整段识别按句均摊，字幕路径取当轮解码耗时），
翻译那列是这一句真正发出请求到拿到译文的毫秒数。

![译文表格](docs/assets/ui-dark-table.png)

- 行会随发布自动追加并滚到底，隔行变色
- 「复制表格」把四列导成 TSV（制表符分隔），可以直接粘进 Excel / 表格软件
- 左上角有搜索框：按原文或译文过滤（只改显示，底下仍报真实总数）
- 选中任意几行按 **Ctrl+C** 复制「原文 / 译文」；也可以用「复制选中」按钮
- 「导出 CSV」给 Excel 看，「导出 SRT」给剪辑软件当字幕；导出的就是当前筛出来的行
- 表里只有成功发布的句子；被守卫判掉（回声/跑偏/撞车）的不会出现在这里

### 界面与主题

深色 / 浅色两套主题，顶部右上角一键切换（也可以走「模型与关于 → 外观主题」），
默认深色。切换是重建界面，所以每个控件都会跟着变，不会漏掉哪个角落。

深色：

![深色主题](docs/assets/ui-dark.png)

浅色：

![浅色主题](docs/assets/ui-light.png)

窗口默认 1120×880；识别 / 翻译 / 输出三页是表单式设置，右下角状态栏给一行结果提示，
左下角留给更新卡片。

**窗口栏是自己画的**：没有系统标题栏，顶栏跟着主题换色，带应用圆点、标题与
最小化 / 最大化 / 关闭；拖动能移动、双击最大化、四边四角都能拉。最大化按
**工作区**（不含任务栏）计算；最小化会真正收进任务栏，点任务栏能回来。
窗口打开时按屏幕居中。

**每个设置页都能滚**：识别 / 翻译 / 输出 / 统计 / 模型与关于都套了滚动容器，
窗口拉小也不会出现"元素看不见、又滚不下去"（滚轮直接可用）。

**字体随包**：界面用 **Noto Sans SC**（SIL OFL 1.1）。以前用 `Segoe UI`，它只有拉丁字形，
中文靠系统回退，同一句里中英出自两套字体 —— 这就是界面看着"脏"的根因。现在一套字形
覆盖中日韩 + 拉丁。加载方式是 `AddFontResourceExW(FR_PRIVATE)`，只在进程内生效，
不写注册表、不装系统；字体文件缺失时自动回退系统字体。

界面语言在「模型与关于 → 界面语言」切换，7 种（中文 / English / 日本語 / Deutsch /
한국어 / Español / Русский），切换是重建界面，立刻生效。同一份界面换成英文和日文：

![英文界面](docs/assets/ui-dark-en.png)

![日文界面](docs/assets/ui-dark-ja.png)

（下面所有截图都是这台机器上真跑起来抓的，脚本在 `scripts/make_screenshots.py`。）

### 悬浮条

屏幕底部一条**单行胶囊**：`● 已确认字幕 + 还在猜的部分 · 电平`。鼠标穿透，
点不到，不挡游戏；没有标题栏、没有第二行。

圆角是**窗口区域裁出来的真圆角**（`SetWindowRgn`），不是靠透明键色抠图 ——
换浅色主题、录屏、或被别的窗口盖住再露出来，边缘都还是圆的。

![悬浮条 · 深色 · 中号](docs/assets/overlay-dark.png)

![悬浮条 · 浅色 · 小号](docs/assets/overlay-light.png)

「输出」页最下面一组是底部悬浮条，可以整条关掉（鼠标穿透，不挡游戏），也可以调三样：

| 项 | 取值 | 说明 |
|---|---|---|
| 悬浮条尺寸 | 小 / 中 / 大 | 380×30 / 480×34 / 620×40 |
| 悬浮条主题 | 跟随主界面 / 深色 / 浅色 | 默认跟随，主界面换主题它跟着换 |
| 悬浮条透明度 | 0.3 ~ 1.0 | 默认 0.92 |

只显示状态、还没有字幕时的样子（大号）：

![悬浮条 · 仅状态](docs/assets/overlay-large.png)

### 剪贴板

「输出」页里和剪贴板相关的有四项：

| 设置 | 取值 | 说明 |
|---|---|---|
| 同时写入系统剪贴板 | 开/关 | 每发布一句就把内容写进剪贴板 |
| 剪贴板内容 | 译文 / 原文（ASR）/ 译文 (原文) | 决定写进去的是哪一份 |
| 自动粘贴到当前前台窗口 | 开/关（默认关） | 写完向**当前前台窗口**发一次 Ctrl+V |
| 粘贴时机 | 会话结束时粘一次 / 每发一条就粘 | 前者不打断输入，后者适合逐句核对 |
| 粘贴前延迟 ms | 0~5000（默认 250） | 给目标窗口一点时间处理焦点更稳 |

典型用法（VRChat 文字聊天）：打开「同时写入」+「自动粘贴」，内容选「译文」，
时机选「会话结束时粘一次」——说完一段，译文已经躺在聊天输入框里，按回车就行。

> 自动粘贴是**向当前前台窗口**发 Ctrl+V。焦点如果在游戏里，按键可能被游戏吃掉或
> 触发游戏热键；不确定就先关掉这一项，用剪贴板手动粘。

### 统计页

「控制」右边是「统计」，一屏看完全部使用情况：

| 卡片 | 含义 |
|---|---|
| 总句数 / 总字数 | 已发布出去的句子数与译文总字数 |
| 累计说话 / 使用天数 | 麦克风实际打开的总时长、有记录的天数 |
| 平均识别 / 平均翻译 | 每句的 ASR 与翻译往返耗时（毫秒） |
| 守卫拦截 / 会话数 | 被守卫判掉的句数（回声 / 跑偏 / 撞车）、按次录音的会话数 |

下面还有最近 14 天句数柱状图、目标语言分布，以及一行细项：最长一次、每分钟字数、
最佳单日、重试、失败、chatbox 发送、剪贴板写入、模型加载与后端、首次使用。

![统计页](docs/assets/ui-dark-stats.png)

数据存在 `%LOCALAPPDATA%\LCSAY\stats.json`，**只有数字，没有任何原文或译文**；
删掉这个文件就从零开始。原文/译文仍然只在 `history.jsonl`（见「隐私与数据流」）。

## 配置

配置存在 `%LOCALAPPDATA%\LCSAY\config.json`（便携模式在 exe 旁 `data\`，
`LCSAY_HOME` 环境变量可整体改位置）。界面里改任何一项都会自动保存。

`config.json` 里的 `api_key` 与 `update_token` 落盘前过一遍 DPAPI（`dpapi:` + base64），
换机器或换账户就解不开（届时重填即可，程序不会因此起不来）；文件与所在目录的 ACL
也会被收到「本账户 + SYSTEM + 管理员」，不留给同机其他账户读。

常改的几项：

| 键 | 默认 | 说明 |
|---|---|---|
| `mic_device` | `-1` | `-1` = 系统默认输入 |
| `mode` | `ptt` | `ptt` 热键定界 / `vad` 常开连续监听 |
| `hotkey` | `shift+alt+t` | 全局热键 |
| `asr_backend` | `cpu` | `vulkan` 延迟低 5~10 倍，但要占约 805 MiB 显存 |
| `live_caption` | `true` | 边说边出字；ptt / vad 两种模式都生效（cpu 下会钝） |
| `source_lang` | `zh` | 源语言，可换（不是写死中文出外语） |
| `target_lang` | `ja` | 目标语言 |
| `ui_lang` | `zh` | 界面语言：`zh`/`en`/`ja`/`de`/`ko`/`es`/`ru` |
| `api_key` | — | 落盘时用 Windows DPAPI 加密（`dpapi:` 前缀），只有当前账户能解 |
| `engine` | `index` | `index` 免费端点 / `openai` 自定义兼容端点 |
| `concurrency` | `2` | 翻译并发；端点慢时 2 路比单飞少一半滞后 |
| `batch_sentences` | `3` | 一条 chatbox 里最多几句 |
| `merge_below_chars` | `90` | 上一条短于这个字数就把下一句接上去（同一条气泡往下长） |
| `min_interval_s` | `3.5` | chatbox 单条最短停留（太小会一条盖一条） |
| `osc_enabled` | `true` | 关掉就只翻译，不发 chatbox |
| `clipboard_enabled` | `false` | 同时写系统剪贴板 |
| `clipboard_mode` | `translation` | 剪贴板内容：`translation` / `source` / `both` |
| `clipboard_auto_paste` | `false` | 写完自动 Ctrl+V 到前台窗口 |
| `clipboard_paste_when` | `session` | `session`（整段一次）/ `each`（每条） |
| `clipboard_paste_delay_ms` | `250` | 粘贴前延迟 |
| `overlay_size` | `medium` | 悬浮条尺寸：`small` / `medium` / `large` |
| `overlay_theme` | `auto` | 悬浮条主题：`auto`（跟随）/ `dark` / `light` |
| `overlay_opacity` | `0.92` | 悬浮条透明度 |

### 换成自己的端点

「翻译」页把引擎切成 **OpenAI 兼容端点**，填 `base_url` / `model` / `api_key` 即可：

| 端点 | base_url | model |
|---|---|---|
| 本机 OpenAI 兼容网关 | `http://127.0.0.1:8787/v1` | 看网关配置 |
| DeepSeek 官方 | `https://api.deepseek.com/v1` | `deepseek-chat` |
| Ollama | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` |

端点用 `{source}` / `{target}` 当语言占位符的提示词模板会自动替换成
`Chinese` / `Japanese` 这类语言名。

## 命令行

GUI 之外还有一条纯命令行通路（打包后的 exe 同样支持，从 cmd/PowerShell 里跑）：

```powershell
lcsay --list-devices                  # 列出麦克风
lcsay --fetch-model                  # 下载识别模型（断点续传）
lcsay --self-test                    # 自检：依赖 / 模型 / 端点 / 设备
lcsay --text "今天天气不错" --target en  # 翻译一段文本
lcsay --wav test.wav --target ja --json  # 翻译一个 16-bit 单声道 WAV
```

## 打包与发布

```powershell
# 1) 构建 exe（PyInstaller 单目录，约 200 MB，不含模型）
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1

# 2) 打 release 包：zip + 一键安装脚本（可选再编 Setup.exe）
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.0.0
```

产物在 `dist\`：

```
dist\LCSAY\                     # 绿色运行目录（LCSAY.exe + _internal）
dist\LCSAY-1.0.0-win64.zip      # 便携版（含 install.bat 一键安装）
dist\LCSAY.iss 对应的 Setup.exe  # 用 Inno Setup 6 编译 installer\LCSAY.iss
```

推送 `v*` 标签会触发 GitHub Actions 自动构建并挂到 Release 上。

## 目录结构

```
src/lcsay/
  app.py          tkinter 界面（控制 / 识别 / 翻译 / 输出 / 模型）
  engine.py       编排：采集 → 字幕 → 识别 → 翻译队列 → 输出
  asr.py          Qwen3-ASR 会话（transcribe.cpp）
  stream_asr.py   滚动窗口伪流式（稳定/猜测前缀）
  vad.py          Silero VAD v4 流式切段
  audio.py        设备枚举 / 原生采样率采集 / 重采样 / 环形缓冲
  translator.py   Index-Translate 与 OpenAI 兼容端点、散文路、容错解析
  incr.py         逐句同传队列（并发、守卫、有序发布、并条）
  chunking.py     chatbox 装箱（140 字符、对齐切分）
  outputs.py      OSC chatbox / 剪贴板 / 历史
  overlay.py      底部悬浮条（Toplevel + 鼠标穿透）
  models.py       模型定位与断点续传下载
  settings.py     扁平配置 + 端点预置
  hotkey.py       Win32 全局热键
  cli.py          命令行
tests/            单元测试（解析器 / 装箱 / 队列 / VAD / 设置）
scripts/          构建、打包、一键安装
installer/        Inno Setup 安装脚本
```

关键模块补一句（其余见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)）：

| 文件 | 负责什么 |
|---|---|
| `src/lcsay/i18n.py` | 界面多语言。msgid 就是中文原文，缺翻译回退中文；`apply_to_tree()` 在建完界面后统一翻一遍 |
| `src/lcsay/secrets.py` | `api_key` / `update_token` 的 DPAPI 加密与配置文件 ACL 收紧 |
| `src/lcsay/fonts.py` | 随包字体的私有注册（失败自动回退系统字体） |
| `src/lcsay/chrome.py` | 自绘窗口栏：拖动、缩放、最小化/最大化，任务栏与 Alt+Tab 补回 |
| `src/lcsay/stats.py` | 使用统计：只累计数字与耗时，落盘 `stats.json` |
| `scripts/bench.py` | 实测数据采集（VAD / ASR 两种后端 / 翻译 / 端到端），README 里的表就是它跑出来的 |
| `scripts/make_screenshots.py` | 真起一次 GUI 抓所有截图（支持 `--lang` 出多语言界面图） |

## 已知限制

- **只支持 Windows**：悬浮条的鼠标穿透、全局热键、剪贴板都是 Win32 调用。
- **需要联网**：翻译走公网端点。要完全离线就把引擎切成局域网里的兼容端点
  （vLLM / Ollama 都行）。
- **Index-Translate 是公开免费端点**：限流与可用性不受本项目控制，重了或挂了就
  换成自己的端点，程序对此有重连与重试，但不会也不该保证它一直在。
- **Vulkan 后端会和游戏抢显存**：805 MiB 常驻，显存吃紧就用 cpu（延迟高 5~10 倍）。
- **自动更新依赖 GitHub Release**：私有仓库需要只读 token；源码运行时只提示、不自动替换（请 `git pull`）
- **识别语言默认中文**：源语言在「翻译」页可选 8 种，但提示词、切句规则与守卫
  目前是按「中文口语 → 目标语言」调优最充分的；非中文源语言能用，只是调优程度不同。
  界面语言另有一份独立清单（7 种，见上）。

## 许可

MIT。第三方组件与模型许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

- [Qwen3-ASR](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) 与 [transcribe.cpp](https://github.com/ggml-org/transcribe.cpp)
- [Silero VAD](https://github.com/snakers4/silero-vad)
- [VRChat OSC](https://docs.vrchat.com/docs/osc-overview)
