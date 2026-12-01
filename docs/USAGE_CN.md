# 使用说明

安装完、按下热键之后的一切：两种说话方式、实时字幕、译文表格、悬浮条、剪贴板、
统计页、全部设置项、命令行与打包发布。
回 [README](../README_CN.md)。

## 第一次打开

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

![更新提示](assets/update-toast.png)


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

![连续监听 + 实时字幕](assets/ui-dark-vad-caption.png)

### 译文表格

「控制」页不是一行行纯文本，而是四列表格：**原文（STT）/ 译文 / STT 耗时 / 翻译耗时**。
两列耗时是实测量出来的：STT 那列来自识别（整段识别按句均摊，字幕路径取当轮解码耗时），
翻译那列是这一句真正发出请求到拿到译文的毫秒数。

![译文表格](assets/ui-dark-table.png)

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

![深色主题](assets/ui-dark.png)

浅色：

![浅色主题](assets/ui-light.png)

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

![英文界面](assets/ui-dark-en.png)

![日文界面](assets/ui-dark-ja.png)

（下面所有截图都是这台机器上真跑起来抓的，脚本在 `scripts/make_screenshots.py`。）

### 悬浮条

屏幕底部一条**单行胶囊**：`● 已确认字幕 + 还在猜的部分 · 电平`。鼠标穿透，
点不到，不挡游戏；没有标题栏、没有第二行。

圆角是**窗口区域裁出来的真圆角**（`SetWindowRgn`），不是靠透明键色抠图 ——
换浅色主题、录屏、或被别的窗口盖住再露出来，边缘都还是圆的。

![悬浮条 · 深色 · 中号](assets/overlay-dark.png)

![悬浮条 · 浅色 · 小号](assets/overlay-light.png)

「输出」页最下面一组是底部悬浮条，可以整条关掉（鼠标穿透，不挡游戏），也可以调三样：

| 项 | 取值 | 说明 |
|---|---|---|
| 悬浮条尺寸 | 小 / 中 / 大 | 380×30 / 480×34 / 620×40 |
| 悬浮条主题 | 跟随主界面 / 深色 / 浅色 | 默认跟随，主界面换主题它跟着换 |
| 悬浮条透明度 | 0.3 ~ 1.0 | 默认 0.92 |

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

「控制」右边是「统计」，一屏看完全部使用情况：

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
