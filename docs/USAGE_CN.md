# 使用说明

安装完、按下热键之后的一切：两种说话方式、实时字幕、译文表格、悬浮条、剪贴板、
统计页、全部设置项、命令行与打包发布。
回 [README](../README_CN.md)。

## 第一次打开

1. 启动 `LCSAY.exe`，界面里选**驱动**再选**麦克风**（同一支麦克风在 MME /
   DirectSound / WASAPI / WDM-KS 下各有一份，拆成两栏就不用在一长串重名里找）。识别模型默认**不会**在启动时加载（「关于」页可以改成启动即加载）；第一次按热键时才加载（约 1~3 s，
   状态胶囊显示「加载模型…」→「就绪」）；想手动重来就点「语音识别 → 重新加载」。
   模型和显卡加速库没下载过时，在「语音识别」页用同一个按钮下载（也会直接问你）。
2. 按 **Shift+Alt+T** 开始说话（再按一次结束）。把「说话方式」改成
   **常开连续监听**后，主按钮和热键都变成「开始监听 / 停止监听」，一句话由 VAD 自动切。
3. 说完 1 秒左右，译文出现在 chatbox、悬浮条和「首页」的列表里。

VRChat 侧记得开 OSC：**Action Menu → Options → OSC → Enabled**。

| 热键 | 作用 |
|---|---|
| `Shift+Alt+T` | 开始 / 结束一段说话 |
| `Shift+Alt+R` | 开 / 停扬声器通道 |
| `Shift+Alt+G` | 图像识别框选 |

改热键：「关于」页 → 热键右边点**录制**并按下新组合（单按 Esc 取消），再点**应用热键**生效。
这个组合要是已经被别的程序抢了，下面那行会直接写清楚被谁占着 —— 像
「热键 Ctrl+Alt+A 被 QQ 占用，换一个组合再试。」，不用自己一个个试。

### 自动更新

程序启动 6 秒后会静默查一次新版本（24 小时最多一次），发现时在**窗口左下角**弹一张卡片：
（线路与计数说明见 [隐私与数据流](PRIVACY_CN.md)）

![更新提示](assets/update-toast.png)

点「下载并安装」就一路到底：下载（带百分比）→ 校验哈希与两个签名 → 起一个独立脚本 →
本程序退出 → 脚本覆盖安装目录 → 自动重开新版本。即将被覆盖的文件先备份，中途失败会
还原并启动旧版本。单文件版（Portable.exe）没有安装目录可覆盖，只会打开下载页。

命令行同款：

```powershell
lcsay --check-update     # 只看有没有新版
lcsay --update           # 下载 + 校验 + 替换 + 重启
lcsay --update --no-restart
```

**仓库是 public 时不需要任何配置**。仓库暂时私有就填一个只读 token：
GitHub → Settings → Developer settings → Fine-grained tokens →
只给这一个仓库的 **Contents: Read** 权限，写进 `config.json` 的
`update_token`，或设环境变量 `LCSAY_GITHUB_TOKEN`（优先）。

更新只替换程序文件，**不动**配置、历史和模型（安装版在安装目录的 `data\`，其余在
`%LOCALAPPDATA%\LCSAY`）；`portable.txt` 之类的用户文件也不会被删。

### 首页：语言、气泡、频谱与状态点

- 两张通道卡片上直接选「源语言 → 目标语言」，下一句生效；和「翻译」「语音识别」页是同一份设置。
- 中间的气泡只显示你自己的话：正在说时边说边出字（浅色部分还在猜），等翻译时跳三个点，
  发出后显示对方实际看到的内容；气泡右下角是字数（上限 144），翻页时标出页码。
- 气泡右边的竖条是麦克风声音的实时频谱（左低右高频），录音时才动；说话时一排都不动，
  多半是选错了设备。
- 侧边栏底部有四个状态点（每一页都在），悬停看原因，点一下重新检查并跳到对应设置页：

| 点 | 绿 | 橙 | 红 |
|---|---|---|---|
| OSC | VRChat 在运行并在接收端口监听 | VRChat 在运行但端口没人接收，或被别的程序接收；发往别的机器时无法确认 | VRChat 没运行，或 OSC 输出关着 |
| 识别 | 模型已加载 | 正在加载，或已下载还没加载 | 没下载或加载失败 |
| 翻译 | 最近一次翻译或连通检查成功 | 检查中，或本地翻译模型还没启动 | 最近一次失败 |
| 麦克风 | 选定的设备可用 | 找不到选定设备，会用系统默认 | 没有输入设备、打开失败或录音断流 |

### VRChat 静音联动

「输出」页打开「VRChat 静音联动」后，游戏里**解除静音 = 开始说话，静音 = 结束**，和按
`Shift+Alt+T` 一样（热键照常可用）。需要 VRChat 里开着 OSC。程序只在开关打开时在本机
接收端口（默认 9001）上监听；打开时并不知道你当前是否静音，下一次开关麦起生效。
端口被别的 OSC 程序占用时，开关下面会写明，换端口需要对应改 VRChat 的 OSC 启动参数或
让那个程序转发。

### 两种说话方式都有实时字幕

|  | 按次说话（ptt） | 常开连续监听（vad） |
|---|---|---|
| 谁决定一句话的开始/结束 | 按热键 | VAD 按静音自动切 |
| 实时字幕 | ✅ 边说边出字 | ✅ 边说边出字 |
| 字幕的作用 | 显示 **+ 把定稿句投给翻译** | **只显示**（翻译由 VAD 定段后整段识别） |
| 为什么这样分工 | 你说完就翻，延迟最低 | 避免同一句被字幕和 VAD 各投一次（会翻两遍） |

vad 模式下字幕先滚出来给你看，VAD 判定这句结束（默认静音 600 ms）后再整段识别一次
（带标点、更准），然后才翻译。停止监听时会把还没到静音时长的最后半句也补上。

![连续监听 + 实时字幕](assets/ui-dark-vad-caption.png)

### 译文表格

「首页」的「本次会话」是一张七列表格：**时间 / 来源 / 原文（STT/OCR）/ 译文 / STT / 翻译 /
chatbox**。两列耗时是实测的：STT 来自识别（整段识别按句均摊，字幕路径取当轮解码耗时），
翻译是这一句从发请求到拿到译文的毫秒数。

![译文表格](assets/ui-dark-table.png)

- 单击一行在它下面展开详情（原文、译文、拼音、chatbox 实际发出的报文），再点或按 Esc 收起
- 搜索框按原文或译文过滤（只改显示，底下仍报真实总数）
- 选中任意几行按 **Ctrl+C** 复制「原文 / 译文」；也可以用「复制选中」按钮
- 「导出 CSV」给 Excel 看，「导出 SRT」给剪辑软件当字幕；导出的就是当前筛出来的行

### 界面与主题

左侧边栏九页：**首页、统计、语音识别、热词表、图像识别、翻译、输出、日志、关于**（后七页归在
「设置」下），可折叠成只剩图标。深色 / 浅色两套主题，标题栏右侧一键切换，默认深色。

深色：

![深色主题](assets/ui-dark.png)

浅色：

![浅色主题](assets/ui-light.png)

窗口默认 1200×820，最小 1000×700。标题栏是自绘的，保留系统的贴边分屏、缩放边框与阴影。

**字体**：用 Windows 自带字体，不随包带。按界面语言排优先级（中文是微软雅黑 UI，
日文是 Yu Gothic UI，韩文是 Malgun Gothic，其余是 Segoe UI），其他几套补缺字。

界面语言在「关于 → 界面语言」切换，7 种（中文 / English / 日本語 / Deutsch /
한국어 / Español / Русский），立刻生效；新装默认英文，向导第一步就让你选。

![英文界面](assets/ui-dark-en.png)

![日文界面](assets/ui-dark-ja.png)

（截图脚本是 `scripts/make_screenshots.py`。）

### 扬声器通道（听对面说话）

打开首页扬声器卡片上的开关、或「语音识别」页的「扬声器通道」（或按 `Shift+Alt+R`），程序录默认播放设备的声音，
识别、翻译后显示在一个固定小窗里，不进 VRChat 气泡。它有自己的语言对；源语言选「自动」
由识别模型判断。换默认播放设备时自动跟过去。小窗可拖动、缩放，齿轮里调字号与配色。
鼠标进入小窗时右上角出现齿轮、复制、关闭三个按钮。
程序每次启动时这个开关都是关的。

![扬声器窗口](assets/speaker-window.png)

### 图像识别

「图像识别」页打开后，按快捷键拖一个框：识别一次、翻译、显示在小窗里。模型约 30 MB，
需要先在该页下载。

### 热词表

「热词表」页写朋友昵称、人名、游戏名，识别就按你写的写法出字。默认关闭。

### 拼音与繁体

- 目标语言是中文时，「翻译」页可以打开「中文译文带拼音」：气泡和剪贴板分三行
  「中文 / pīnyīn / (原文)」。扬声器窗口的开关在「语音识别」页。读错的词在「拼音纠正」里
  一行一个写：`重庆=chóng qìng`。
- 语言选「繁体中文」：作源语言时识别结果转台湾正体，作目标语言时译文用台湾正体。

### 悬浮条

屏幕底部一条**单行胶囊**：状态点、已确认字幕与还在猜的部分、麦克风频谱。鼠标穿透，不挡游戏；
只有右端一小块热区可以点开菜单（打开设置 / 关闭悬浮栏 / 隐藏这一条）。

![悬浮条 · 深色 · 中号](assets/overlay-dark.png)

![悬浮条 · 浅色 · 小号](assets/overlay-light.png)

「输出」页最下面一组可以整条关掉，也可以调：

| 项 | 取值 | 说明 |
|---|---|---|
| 悬浮条尺寸 | 小 / 中 / 大 | |
| 悬浮条主题 | 跟随主界面 / 深色 / 浅色 | 默认跟随 |
| 透明度 / 底部间距 | 0.3~1.0 / 0~400 px | 透明度默认 0.92 |

只显示状态、还没有字幕时的样子（大号）：

![悬浮条 · 仅状态](assets/overlay-large.png)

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

「首页」下面是「统计」，一屏看完全部使用情况：

| 卡片 | 含义 |
|---|---|
| 总句数 / 总字数 | 已发布出去的句子数与译文总字数 |
| 累计说话 / 使用天数 | 麦克风实际打开的总时长、有记录的天数 |
| 平均识别 / 平均翻译 | 每句的 ASR 与翻译往返耗时（毫秒） |
| 守卫拦截 / 会话数 | 被守卫判掉的句数（回声 / 跑偏 / 撞车）、按次录音的会话数 |

下面还有最近 14 天句数柱状图、目标语言分布，以及一行细项：最长一次、每分钟字数、
最佳单日、重试、失败、chatbox 发送、剪贴板写入、模型加载与后端、首次使用。

![统计页](assets/ui-dark-stats.png)

数据存在 `%LOCALAPPDATA%\LCSAY\stats.json`，**只有数字，没有任何原文或译文**；
删掉这个文件就从零开始。原文/译文仍然只在 `history.jsonl`（见「隐私与数据流」）。

## SteamVR（实验）

只支持串流到电脑 SteamVR 的头显（Pico Connect、Steam Link、Virtual Desktop、Quest Link 等）。
在「VR」页打开开关；LCSAY 检测到 SteamVR 在运行才连接，不会替你启动它。

| 功能 | 怎么用 |
|---|---|
| 开始 / 结束说话 | 任一手柄抬到耳边（轻震一下），扣扳机（重震一下）。游戏同样会收到这次扳机 |
| VR 悬浮条 | 说话时出现在视野下方，内容与桌面底部悬浮条一样 |
| VR 里改设置 | 按系统键打开 SteamVR 仪表盘，选底部的 LCSAY 图标 |

在 VR 里点不了的：窗口最小化 / 关闭 / 拖动、导出文件、录制键盘热键、框选屏幕识别。

连不上时看状态点的说明。最常见的是 **Steam / SteamVR 以管理员身份运行**：退出后先用普通权限
打开 Steam，再启动串流软件和 SteamVR。麦克风记得在「语音识别」页选串流软件的虚拟设备或头显麦克风。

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
| `asr_backend` | `vulkan` | `cpu` 不占显存但慢 5~10 倍；vulkan 约占 805 MiB 显存，加速库按需下载 |
| `live_caption` | `true` | 边说边出字；ptt / vad 两种模式都生效（cpu 下会钝） |
| `source_lang` | `zh` | 源语言，可换（不是写死中文出外语） |
| `target_lang` | `ja` | 目标语言（首次选界面语言时会定一次） |
| `ui_lang` | `en` | 界面语言：`zh`/`en`/`ja`/`de`/`ko`/`es`/`ru` |
| `api_key` | — | 落盘时用 Windows DPAPI 加密（`dpapi:` 前缀），只有当前账户能解 |
| `engine` | `index` | `index` 免费端点 / `openai` 自定义兼容端点 / `deepl` / `google` |
| `deepl_api_key` / `google_api_key` | — | DeepL / Google 的密钥，同样用 DPAPI 加密 |
| `translate_proxy_enabled` | `false` | 远程翻译请求走本机代理 |
| `translate_proxy_port` | `7897` | 本机 HTTP 代理端口 |
| `mute_sync_enabled` | `false` | VRChat 静音联动 |
| `osc_listen_port` | `9001` | 静音联动的接收端口 |
| `concurrency` | `2` | 翻译并发；端点慢时 2 路比单飞少一半滞后 |
| `batch_sentences` | `3` | 一条 chatbox 里最多几句 |
| `merge_below_chars` | `50` | 上一条短于这个字数就把下一句接上去（同一条气泡往下长） |
| `min_interval_s` | `3.5` | chatbox 单条最短停留（太小会一条盖一条） |
| `timeout_s` | `12` | 每句翻译的总时限（秒） |
| `show_source` | `true` | 译文后带「(原文)」 |
| `pinyin_enabled` | `false` | 中文译文带拼音 |
| `check_updates` | `true` | 自动检查更新 |
| `update_home` | 空 | `none` 关闭更新中转 |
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

### DeepL 与 Google 翻译

引擎下拉框选「DeepL」或「Google 翻译」，填自己的 API Key，点「测试连接」。

- DeepL：免费版与专业版密钥都行（免费版密钥以 `:fx` 结尾，会自动走免费版域名）；
  测试时显示本期已用字符。
- Google：Google Cloud 里启用 Cloud Translation API 后创建的 API Key，按 Google 的价格计费。

### 翻译代理

「翻译」页打开「翻译请求走本机代理端口」并填端口（Clash 常用 `7897`），远程翻译端点
（包括 DeepL、Google）都走 `http://127.0.0.1:<端口>`；本机和局域网地址仍直连。关闭时跟随
系统代理。模型下载与程序更新不受这个设置影响。

## 命令行

GUI 之外还有一条纯命令行通路（打包后的 exe 同样支持，从 cmd/PowerShell 里跑）：

```powershell
lcsay --list-devices                  # 列出麦克风
lcsay --fetch-model                  # 下载识别模型（断点续传）
lcsay --self-test                    # 自检：依赖 / 模型 / 端点 / 设备
lcsay --text "今天天气不错" --target en  # 翻译一段文本
lcsay --wav test.wav --target ja --json  # 翻译一个 16-bit PCM 的 WAV
```

## 打包与发布

```powershell
# 1) 构建 exe（PyInstaller 单目录，不含模型；发版要求 Python ≥ 3.13.16）
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1

# 2) 打 release 包：zip + 一键安装脚本（可选再编 Setup.exe）
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.2.0
```

产物在 `dist\`：

```
dist\LCSAY\                     # 绿色运行目录（LCSAY.exe + _internal）
dist\LCSAY-1.2.0-win64.zip      # 便携版（含 install.bat 一键安装）
dist\LCSAY-1.2.0-win64-Setup.exe # 用 Inno Setup 6 编译 installer\LCSAY.iss
```

推送 `v*` 标签会触发 GitHub Actions 构建并发布 Release，签名与细节见 [RELEASE.md](RELEASE.md)。
