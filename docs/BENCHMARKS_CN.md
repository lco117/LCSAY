# 模型与实测

[README](../README_CN.md) · [English](BENCHMARKS.md)

**体积与内存（1.2.0 构建，2026-12-03）：** 安装包 40.6 MB，解开 138 MiB。打包版空闲、未加载模型时
工作集 97 MB。识别引擎在独立 Python 进程里实测：CPU 后端工作集约 1.15 GB；Vulkan 后端工作集约
150 MB，另占显存 1.0–1.1 GB（nvidia-smi 增量，三次）。

## 精度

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

四个公开普通话测试集上错误少 30%–54%，而模型小到可以和游戏一起跑。这是模型作者给出的原始权重
成绩（LCSAY 用的是 Q8 量化版）。英语大致持平；很多其他语言上 Whisper large-v3 仍强于 0.6B。

### 翻译准：Index-Translate

出自 B 站[公开评测](https://github.com/bilibili/Index-Translate/blob/main/docs/evaluation.md)
（越高越好）：

| 模型 | WMT24++（COMET-22） | WMT26（评审打分） | 指令遵循（IFscore） |
|---|--:|--:|--:|
| **Index-Translate 9B**（默认端点同系） | **0.8601** | 75.35 | **0.8209** |
| **Index-Translate 2B**（LCSAY 本地模型） | 0.8489 | 60.26 | 0.7569 |
| Hy-MT2 30B-A3B | 0.8624 | 66.81 | 0.6415 |
| Hy-MT2 7B | 0.8593 | 60.51 | 0.6079 |
| Hy-MT2 1.8B | 0.8401 | 49.35 | 0.4932 |
| TranslateGemma 12B | 0.8524 | 71.19 | 0.3068 |
| Gemini 3.5 Flash Lite | 0.8497 | 79.52 | 0.6374 |
| DeepSeek-V4.1-Flash | 0.8510 | 83.55 | 0.6374 |
| GPT-5.6-Sol | 0.8469 | 89.10 | 0.7624 |

能在本机跑的 2B 模型三项都高于 Hy-MT2 1.8B。这是厂商自测数据；WMT26 评审打分上大型前沿模型仍更高，
表里也没有 Google 翻译和 DeepL。默认端点用的是 `Index-Nailong-9B`，上游说明它是
Index-Translate 9B 与长文档翻译能力的合并版。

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

## 模型下载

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
