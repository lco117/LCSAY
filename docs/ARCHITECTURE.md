# 架构与关键取舍

## 一句话

音频进来，句子出去：`麦克风 → VAD 切句 → 识别（Edge 在线或本地 Qwen3-ASR / SenseVoice）→ 逐句翻译 → OSC/剪贴板/悬浮条`。
所有可能慢的事情都在自己的线程里，音频回调只做入队、电平与频谱统计。

## 数据流

```
           MicStream（原生采样率 → 16 kHz）→ _on_audio(chunk)
                                    │ 攒进 _parts
                                    ▼
   CaptionService（滚动窗口重解码）
     ├─ on_partial → UI 字幕（稳定/猜测）
     └─ on_final  → feed_sentence()
                                    ▼
                              IncrementalTranslator
                                    │  queue → N 个翻译 worker
                                    │  每句一次 translate_window(sentence)
                                    ▼
                              发布线程（严格按 seq 顺序）
                                    │  短句并条 → build_messages（≤140 字符）
                                    ▼
                    ChatboxSender（OSC）/ 剪贴板 / 历史 / UI 列表
```

`end()` 时如果字幕一句都没定稿（说话太短、或字幕关着），才整段识别兜底 ——
正常路径不做二次识别，因为那等于把同一段音频算两遍。

### 数据边界（哪一段出网）

用本地识别时这条链上**只有翻译那一步出网**，发出去的是识别后的文本，不是音频。两处例外：Edge
在线识别（默认不用）发音频给微软，在线朗读（默认关）发译文给微软或 Fish Audio（更新检查与按需下载是链外的联网，见
SECURITY.md）。本地识别的链路：

```
音频 ──► VAD ──► Qwen3-ASR ──► 文本 ──► [翻译端点] ──► 译文 ──► OSC/剪贴板/悬浮条
 本地           本地           本地        ↑ 这里出网             本地
```

- 音频在进程内存里处理（`MicStream` → `numpy`），不上传；只有打开「保存每句录音」或说话人识别时
  才有片段落盘（见下面「会话历史与说话人识别」）。
- 译文与原文会追加到 `history.jsonl`（明文，见 `outputs.HistoryLog`）。
- 端点若配成 `127.0.0.1` / 局域网地址，整条链就完全离线；`translator._is_loopback()`
  会强制这类地址直连，免得被系统代理劫持到公网。

## 线程清单

| 线程 | 干什么 | 不能做什么 |
|---|---|---|
| PortAudio 回调 | 攒音频、发字幕、算电平 | 任何阻塞调用（解码/网络/磁盘） |
| `rolling-asr` | 每 300~900 ms 重解码当前窗口 | 和正式识别抢会话锁（抢不到就跳过这轮） |
| `incr-tr-*` | 翻译单句（HTTP） | 直接发 chatbox（顺序由发布线程保证） |
| `incr-pub` | 按 seq 顺序发、并条、节流 | 阻塞在翻译上 |
| `finish` | 收尾、兜底识别、等队列 | 卡住 UI（UI 只定时读 `state()`） |
| 主线程（Qt） | 所有控件操作 | 直接调引擎的重活（开线程做，结果经 `EngineBridge` 信号回来） |

## 五个关键取舍

### 1. 为什么要有「伪流式」

transcribe.cpp 里 Qwen3-ASR `supports_streaming == False`，`session.stream()` 直接抛
`NotImplementedByModel`，`transcript_prefix` 也不支持。所以只能把「当前这句还没说完的
音频」整段重识别一次，再用**相邻两次结果的最长公共前缀**切成「已确认」和「还在猜」。
vulkan 下 3 s 窗口一轮约 106 ms，占空比 ~35%；cpu 下自动放宽到 900 ms 一轮。

没人声的窗口（累计人声 < 250 ms）既不送解码也不定稿：模型对纯静音会幻觉出
「嗯。」，这是「什么都没说却一直出译文」的根因。

一句话什么时候「定稿」（封句 → 投给翻译）只看连续静音达到
`caption_min_silence_ms`（默认 500 ms）：达标那一轮先补一次解码再 finalize，
否则发出去的是上一个 step 的旧假设，表现为句尾丢字。热键不参与句子边界 ——
`RegisterHotKey` 只有按下、没有抬起，它只负责一次「说话」的开头与结尾。

以上说的是 Qwen3-ASR。SenseVoice 也走滚动窗口；Edge 在线识别是服务端流式，见 `edge_asr.py`。
预览按占空比限频（`stream_asr.py`），定稿那次照常整句解码。

### 2. 为什么翻译是「一句一请求」而不是「整段一请求」

整段重发是 O(句数) 成本：讲到 20 句时单次要 7 s，队列滞后 145 s，不可用。
逐句独立请求、只翻当前这一句，延迟是常数。

### 3. 为什么 `bili_mode` 是整条管线一个开关

Index-Translate 的几条脾气（见 `translator.py` 模块头）互相牵连：裸数组载荷、
src 回退成 STT 原句。拆成三个开关只会让每种组合都要单独测。
换端点时整个开关一起关掉，走标准 OpenAI 载荷。

### 4. 为什么 chatbox 要「并条」

VRChat 只显示最新一条。一句"对。"的译文换掉整屏，对方来不及看。
所以上一条不到 50 字就把下一句接上去，同一条气泡往下长；到 3 句 / 140 字 / 20 秒
任一上限才换条。节流下限 3.5 s，按长度在 3~5 s 之间线性取值。

### 5. 为什么模型不进 exe

811 MiB（850 MB）的 GGUF 进包会让下载大一个数量级，而大多数用户只用一份模型。
所以模型首次运行时下载到数据目录，断点续传、多镜像。同样的理由，Vulkan 库（下载约 18 MB、
解开 43 MB）也按需下载。程序本体解开约 138 MiB（其中 Qt 约 41 MiB）。

## 界面层（`ui/`）

Qt Widgets + QSS。引擎和界面之间只有两条路：引擎事件经 `EngineBridge` 变成 Qt 信号
（跨线程自动排队到主线程），状态快照由一个约 30 fps 的定时器读 `Engine.state()`。

| 模块 | 内容 |
|---|---|
| `ui/app.py` | 建 QApplication、字体与样式、把引擎和各控制器串起来、退出收尾 |
| `ui/context.py` / `ui/bridge.py` | 页面共用的运行时状态、防抖保存；引擎桥 |
| `ui/window.py` / `ui/main_window.py` | 无边框窗口（`nativeEvent` 保留贴边/缩放/阴影）、侧边栏与页面区 |
| `ui/pages/` | 十七个页面，一页一个模块；设置项经 `ui/forms.py` 直接绑定 `Settings` 字段 |
| `ui/controllers.py` / `ui/session.py` / `ui/hotkeys.py` | 跨页状态：模型、扬声器通道、本次会话、全局热键 |
| `ui/status.py` / `ui/mute_sync.py` | 状态点刷新、静音联动 |
| `ui/dialogs/` | 窗口内浮层宿主、首次设置向导、更新内容、OSC 教程 |
| `ui/tray.py` / `ui/updates.py` / `ui/startup.py` | 托盘与关闭行为、更新流程、启动收尾 |
| `ui/history/` | 「会话历史」页的会话列表、聊天视图、手动标记、声纹库、记录设置与播放条 |
| `ui/overlay_bar.py` / `ui/pin_window.py` / `ui/ocr_select.py` | 底部悬浮条、扬声器与图像识别小窗、框选遮罩 |

几条约定：页面之间不互相引用，跨页状态放在 `AppContext` 上的控制器里；页面外改了设置
发 `settings_changed` 让表单刷新；后台流程自己冒出来的对话框走 `OverlayHost.when_free`
排队，不顶掉正开着的那张；浮层一律回调式，不开嵌套事件循环。

## 会话历史与说话人识别

定稿的每一句由 `engine._record` 交给 `journal.Journal`：文字当场写进 SQLite，录音落盘与说话人
识别在它自己的后台线程里做，和翻译并行，不占出字链路。认出结果后发 `speaker_label` 事件，
扬声器窗口给那一句补上标记。麦克风通道只记历史，不进声纹。

识别一句：Silero 数人声时长（不足 2 秒不认）→ pyannote segmentation 看有没有重叠和第二个人 →
单人句用 CAM++ 取声纹，和库里与本场的人比（前两条样本相似度的均值，要过阈值且甩开第二名）。
保存了录音时，多人句按换人位置切段，切出的段只做匹配、不自动入库。阈值集中在
`voiceprint.py` 与 `speakers.py` 顶部。回放录音时扬声器通道喂静音，避免把回放再认一遍。

## 不变式（改动时别破）

1. **音频回调里不放锁、不做 IO**：一切入队。
2. **会话锁串行**：`Qwen3ASR._lock` 保证字幕与正式识别不同时解码；字幕抢不到就放弃。
3. **发布严格有序**：`_results[seq]` 保证第 N 句不会赶在第 N-1 句前面发出去。
4. **UI 只读快照**：`Engine.state()` 不阻塞、不加长锁；控件只在主线程动。
5. **失败不外溢**：OSC 发不出去、剪贴板被占、历史写不进，都只记日志。

## 代码地图

| 文件 | 关注点 |
|---|---|
| `engine/` | `Engine` 按职责分文件：`mic`（begin/end/cancel、兜底识别）、`speaker`、`caption`（字幕服务）、`sentences`、`publish`、`chatbox`、`models`、`local_mt`、`screen_text`、`offline`；`_base` 只放类型声明 |
| `incr.py` | 并发、守卫、有序发布、并条 |
| `translator.py` | 后端接口与注册表 |
| `translator_llm.py` | 双端点、散文路、容错解析、重连 |
| `translator_net.py` | 代理与直连判定、断线判定 |
| `mt_services.py` | DeepL / Google 官方接口 |
| `asr.py` / `stream_asr.py` | 会话封装 / 滚动窗口 |
| `sensevoice.py` / `sensevoice_models.py` | SenseVoice 推理（纯 CPU）/ 模型下载 |
| `edge_asr.py` | Edge 在线识别（标准库 WebSocket） |
| `ocr.py` | 屏幕文字检测与识别、折行拼句 |
| `vad.py` / `audio.py` | 切句 / 采集与重采样 |
| `chunking.py` | 140 字符装箱、对齐切分、带注音的三行分页 |
| `romanize.py` / `zhconv.py` | 注音开关与拼音（首次使用才加载）/ 简繁转换 |
| `furigana.py` / `ja_dict.py` | 日语读音（罗马字、假名）/ 词典按需下载与加载 |
| `gpulib.py` | 显卡加速库按需下载：把内置原生库与下载的 Vulkan 库拼到数据目录，首次 `import transcribe_cpp` 前用 `TRANSCRIBE_LIBRARY` 指过去 |
| `outputs.py` | OSC、剪贴板、历史 |
| `board.py` / `board_sources.py` / `ui/board_ctl.py` | 气泡看板：数据与排版 / 电脑状态和正在播放的音乐 / 定时发送（说话翻译优先） |
| `osc_in.py` | 接收 VRChat 的 `MuteSelf`（静音联动），其余转给插件 |
| `plugins.py` / `plugin_runtime.py` / `plugin_services.py` | 插件宿主与接口 / 插件的线程、定时器、限频 / 插件能用的引擎功能 |
| `probes.py` | 侧边栏状态点的判定与 UDP 端口归属查询 |
| `ui/` | PySide6 界面（见下节） |
| `journal.py` / `history_store.py` | 会话历史：记录队列 / SQLite、录音与保留清理 |
| `history_backup.py` | 会话历史库每日备份、损坏后恢复 |
| `history_insights.py` | 统计页从会话历史现算的时段、语言、常聊的人和常去的世界 |
| `tts.py` / `tts_voices.py` / `tts_online.py` / `tts_route.py` | 朗读服务 / Windows 语音 / Edge 与 Fish Audio / 虚拟声卡输出、麦克风直通、监听 |
| `speakers.py` / `voiceprint.py` / `speaker_models.py` | 认人与手动标记 / 声纹与分段推理 / 模型下载 |
| `vbcable.py` | VB-CABLE 驱动包下载、核对、打开官方安装程序 |
| `vrchat_log.py` | 只读 VRChat 本机日志：当前世界、房间名单与进出事件（默认关；换世界记进历史，别人进出另有开关） |
| `phrases.py` / `ui/phrase_menu.py` | 常用语：存取规则 / 发出去、存下来和首页 ☆ 的菜单 |
| `history_page.py` / `ui/history/page_card.py` | 把一场会话写成一个网页（不联网、全部转义、CSP 锁死）/ 选要不要名字和照片的弹窗 |
| `ui/text_units.py` | Python 和 Qt 数字符位置的换算；位置交给 Qt 或从 Qt 拿来切字符串时都要用 |
| `ui/pictures.py` | 挑背景图片；能选的格式和打包时留的 Qt 图片插件要对上（`packaging/qt_trim.py`） |
| `ui/talk_card.py` / `ui/history/talk_image.py` | 把一段对话画成图片 / 选句数和开关的弹窗；和统计图片共用 `ui/dialogs/image_panel.py` |
| `vrchat_photos.py` / `ui/history/photos.py` | 按文件名里的时间找 VRChat 照片 / 聊天记录里的缩略图，后台读 |
| `video_time.py` / `video_subs.py` | 给录像配字幕：读 MP4、MKV 的时长和开录时刻 / 把那段时间的句子排成 `.srt` |
| `mt_context.py` / `follow_lang.py` / `mention.py` | 翻译时参考的前几句 / 气泡语言跟着对方换 / 听到自己的名字 |
| `highlights.py` | 更新之后「多了什么」的内容；发新版时改这里 |
| `playback.py` | 历史录音回放 |
| `vr/`、`ui/vr/` | SteamVR 叠加层：检测与 OpenVR 封装、手势判定、画面与空间的几何换算；纹理上传、VR 悬浮条、框选翻译、扬声器窗口、主窗口投进仪表盘。所有 OpenVR 调用在主线程 |
| `models.py` | 模型定位、断点续传 |
| `model_cleanup.py` | 删除下载过的模型和词典 |
