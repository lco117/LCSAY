# 架构与关键取舍

## 一句话

音频进来，句子出去：`麦克风 → VAD 切句 → Qwen3-ASR → 逐句翻译 → OSC/剪贴板/悬浮条`。
所有可能慢的事情都在自己的线程里，音频回调只做入队和电平统计。

## 数据流

```
           ┌───────────── MicStream（原生采样率 → 16 kHz）─────────────┐
           │                    _on_audio(chunk)                     │
           ▼                                                          ▼
   [ptt 模式] 攒进 _parts                              [vad 模式] StreamSegmenter
           │                                                          │ 每段 → _asr_q
           │                                                          ▼
   CaptionService（滚动窗口重解码）                          vad-asr 线程：trim → ASR
     ├─ on_partial → UI 字幕（稳定/猜测）                              │
     └─ on_final  → feed_sentence()                                    │
           │                                                          │
           └────────────────► IncrementalTranslator ◄──────────────────┘
                                    │  queue → N 个翻译 worker
                                    │  每句一次 translate_window(ctx, sentence)
                                    ▼
                              发布线程（严格按 seq 顺序）
                                    │  短句并条 → build_messages（≤140 字符）
                                    ▼
                    ChatboxSender（OSC）/ 剪贴板 / 历史 / UI 列表
```

`end()` 时如果字幕一句都没定稿（说话太短、或字幕关着），才整段识别兜底 ——
正常路径不做二次识别，因为那等于把同一段音频算两遍。

### 数据边界（哪一段出网）

这条链上**只有翻译那一步出网**，发出去的是识别后的文本，不是音频：

```
音频 ──► VAD ──► Qwen3-ASR ──► 文本 ──► [翻译端点] ──► 译文 ──► OSC/剪贴板/悬浮条
 本地           本地           本地        ↑ 这里出网             本地
```

- 音频全程在进程内存里（`MicStream` → `numpy`），不落盘、不上传。
- 译文与原文会追加到 `history.jsonl`（明文，见 `outputs.HistoryLog`）。
- 端点若配成 `127.0.0.1` / 局域网地址，整条链就完全离线；`translator._is_loopback()`
  会强制这类地址直连，免得被系统代理劫持到公网。

## 线程清单

| 线程 | 干什么 | 不能做什么 |
|---|---|---|
| PortAudio 回调 | 攒音频、发字幕、算电平 | 任何阻塞调用（解码/网络/磁盘） |
| `rolling-asr` | 每 300~900 ms 重解码当前窗口 | 和正式识别抢会话锁（抢不到就跳过这轮） |
| `vad-asr`（vad 模式） | 逐段整段识别 | 并发跑多个（会话锁是串行的） |
| `incr-tr-*` | 翻译单句（HTTP） | 直接发 chatbox（顺序由发布线程保证） |
| `incr-pub` | 按 seq 顺序发、并条、节流 | 阻塞在翻译上 |
| `finish` | 收尾、兜底识别、等队列 | 卡住 UI（UI 只轮询 `state()`） |
| 主线程（Tk） | 所有控件操作 | 直接调引擎的重活（都走 `queue` + `after`） |

## 五个关键取舍

### 1. 为什么要有「伪流式」

transcribe.cpp 里 Qwen3-ASR `supports_streaming == False`，`session.stream()` 直接抛
`NotImplementedByModel`，`transcript_prefix` 也不支持。所以只能把「当前这句还没说完的
音频」整段重识别一次，再用**相邻两次结果的最长公共前缀**切成「已确认」和「还在猜」。
vulkan 下 3 s 窗口一轮约 106 ms，占空比 ~35%；cpu 下自动放宽到 900 ms 一轮。

一句话什么时候「定稿」（封句 → 投给翻译）只看连续静音达到
`caption_min_silence_ms`（默认 500 ms）：达标那一轮先补一次解码再 finalize，
否则发出去的是上一个 step 的旧假设，表现为句尾丢字。热键不参与句子边界 ——
`RegisterHotKey` 只有按下、没有抬起，它只负责一次「说话」的开头与结尾。

### 2. 为什么翻译是「一句一请求」而不是「整段一请求」

整段重发是 O(句数) 成本：讲到 20 句时单次要 7 s，队列滞后 145 s，不可用。
逐句独立请求 + 上一句当语境，主语/指代修复效果和整段相当，延迟却是常数。
（把"参考"和"待译"混在一句里会让模型把上文也译一遍，白算 0.28 s/句。）

### 3. 为什么 `bili_mode` 是整条管线一个开关

Index-Translate 的三条脾气（见 `translator.py` 模块头）互相牵连：裸数组载荷、
不注入上下文、src 回退成 STT 原句。拆成三个开关只会让每种组合都要单独测。
换端点时整个开关一起关掉，走标准 OpenAI 载荷。

### 4. 为什么 chatbox 要「并条」

VRChat 只显示最新一条。一句"对。"的译文换掉整屏，对方来不及看。
所以上一条不到 90 字就把下一句接上去，同一条气泡往下长；到 3 句 / 140 字 / 20 秒
任一上限才换条。节流下限 3.5 s，按长度在 3~5 s 之间线性取值。

### 5. 为什么模型不进 exe

811 MiB（850 MB）的 GGUF 进包会让 zip 变 190 MB+，而大多数用户只用一份模型。
所以：exe 175 MB（含 ggml CPU/Vulkan、onnxruntime、VAD 模型），
模型首次运行下载到 `%LOCALAPPDATA%\LCSAY\models`，断点续传、双镜像。

## 不变式（改动时别破）

1. **音频回调里不放锁、不做 IO**：一切入队。
2. **会话锁串行**：`Qwen3ASR._lock` 保证字幕与正式识别不同时解码；字幕抢不到就放弃。
3. **发布严格有序**：`_results[seq]` 保证第 N 句不会赶在第 N-1 句前面发出去。
4. **UI 只读快照**：`Engine.state()` 不阻塞、不加长锁；控件只在主线程动。
5. **失败不外溢**：OSC 发不出去、剪贴板被占、历史写不进，都只记日志。

## 代码地图

| 文件 | 关注点 |
|---|---|
| `engine.py` | 生命周期（begin/end/cancel）、字幕服务、兜底识别 |
| `incr.py` | 并发、守卫、有序发布、并条 |
| `translator.py` | 双端点、散文路、容错解析、重连 |
| `asr.py` / `stream_asr.py` | 会话封装 / 滚动窗口 |
| `vad.py` / `audio.py` | 切句 / 采集与重采样 |
| `chunking.py` | 140 字符装箱、对齐切分、句尾句号 |
| `outputs.py` | OSC、剪贴板、历史 |
| `app.py` / `overlay.py` | tkinter 界面 / 悬浮条 |
| `models.py` | 模型定位、断点续传 |
