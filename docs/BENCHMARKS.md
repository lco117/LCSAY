# Models and benchmarks

[README](../README.md) · [中文](BENCHMARKS_CN.md)

**Footprint (1.2.0 build, 2026-12-03):** installer 40.6 MB, 138 MiB unpacked. Packaged app idle, no
model loaded: 97 MB working set. Recognition engine measured in a bare Python process: CPU backend
about 1.15 GB working set; Vulkan backend about 150 MB working set plus 1.0–1.1 GB VRAM (nvidia-smi delta, three runs).

## Accuracy

### Accurate recognition: Qwen3-ASR, on your PC

Word error rate on public and stress benchmarks, lower is better, from the
[Qwen3-ASR technical report](https://arxiv.org/abs/2601.21337):

| Test set | **Qwen3-ASR 0.6B** (LCSAY) | Whisper large-v3 |
|---|--:|--:|
| Mandarin, AISHELL-2 | **3.15** | 5.06 |
| Mandarin, SpeechIO | **3.44** | 7.56 |
| Mandarin, FLEURS | **2.88** | 4.09 |
| Mandarin, Common Voice | **6.20** | 12.91 |
| Cantonese, FLEURS | **5.79** | 9.18 |
| Mandarin under extreme noise (Qwen's internal set) | **17.88** | 63.17 |

That is 30–54% fewer errors on the four public Mandarin sets, from a model small enough to run
beside the game. These are the model authors' figures for the original weights (LCSAY ships the
Q8 quantization). English is roughly on par, and on many other languages Whisper large-v3 is
still ahead of the 0.6B model.

### Accurate translation: Index-Translate

From Bilibili's [published evaluation](https://github.com/bilibili/Index-Translate/blob/main/docs/evaluation.md)
(higher is better):

| Model | WMT24++ (COMET-22) | WMT26 (judge) | Follows instructions (IFscore) |
|---|--:|--:|--:|
| **Index-Translate 9B** (default endpoint family) | **0.8601** | 75.35 | **0.8209** |
| **Index-Translate 2B** (LCSAY local model) | 0.8489 | 60.26 | 0.7569 |
| Hy-MT2 30B-A3B | 0.8624 | 66.81 | 0.6415 |
| Hy-MT2 7B | 0.8593 | 60.51 | 0.6079 |
| Hy-MT2 1.8B | 0.8401 | 49.35 | 0.4932 |
| TranslateGemma 12B | 0.8524 | 71.19 | 0.3068 |
| Gemini 3.5 Flash Lite | 0.8497 | 79.52 | 0.6374 |
| DeepSeek-V4.1-Flash | 0.8510 | 83.55 | 0.6374 |
| GPT-5.6-Sol | 0.8469 | 89.10 | 0.7624 |

The 2B model you can run locally beats Hy-MT2 1.8B on all three. These are vendor figures;
large frontier models still score higher on the WMT26 judge, and Google Translate and DeepL are
not in that table. The default endpoint serves `Index-Nailong-9B`, which upstream describes as
Index-Translate 9B merged with long-document translation.

## Why this stack

| Stage | Choice | Measured reason |
|---|---|---|
| ASR | Qwen3-ASR 0.6B Q8_0 (transcribe.cpp) | CPU 0.224 RTF (~4.5x realtime); Vulkan 0.029 RTF (~34x realtime, ~1.1 GB VRAM) |
| Segmentation | Silero VAD v4 ONNX | 512-sample frames, dual threshold with hysteresis; without it there is no such thing as "a sentence" |
| Streaming | Rolling-window re-decode | Qwen3-ASR is `supports_streaming=False` in transcribe.cpp, so we re-decode and split stable/guess by longest common prefix |
| Translation | Index-Translate (Index-Nailong-9B) | Free, no key, 0.54–0.69 s median round-trip on a warm connection (2026-12-03); prose form asks for a single translation, which is cheapest |
| Output | OSC `/chatbox/input` | VRChat's native bubble, hard cap of 144 characters per message |

### Measured numbers (every mode measured separately)

Test machine: i5-12450H (8C/12T) / RTX 3060 Laptop / Windows 11 26300 / Python 3.13.3 /
transcribe-cpp 0.4.2, run on 2026-12-03. Input is `tests/assets/zh_test.wav` from this repo (16 kHz mono,
6.862 s of Chinese speech). **These are not estimates** — they come from running
`python scripts/bench.py` and `python scripts/bench_chatbox.py`, which ship in the repo so anyone
can reproduce them. Network times depend on your connection and the endpoint's load.

**End of speech → chatbox packet** (recognition + translation + OSC send, median of 10; excludes
VAD silence, bubble throttling and VRChat's own rendering):

| ASR | Chinese → | Audio | Recognition | Translation | **Total** | Min / max |
|---|---|---|---|---|---|---|
| vulkan | Japanese | 3.9 s | 0.17 s | 0.58 s | **0.75 s** | 0.68 / 1.04 s |
| vulkan | English | 3.9 s | 0.16 s | 0.75 s | **0.93 s** | 0.80 / 1.16 s |
| vulkan | Japanese | 6.9 s | 0.33 s | 0.74 s | **1.05 s** | 1.01 / 1.25 s |
| vulkan | English | 6.9 s | 0.24 s | 0.90 s | **1.14 s** | 1.00 / 1.34 s |
| cpu | Japanese | 3.9 s | 1.03 s | 0.65 s | **1.70 s** | 1.54 / 1.86 s |
| cpu | English | 3.9 s | 1.04 s | 0.67 s | **1.71 s** | 1.66 / 2.45 s |
| cpu | English | 6.9 s | 1.58 s | 0.73 s | **2.34 s** | 2.29 / 2.68 s |
| cpu | Japanese | 6.9 s | 1.58 s | 0.79 s | **2.36 s** | 2.21 / 2.57 s |

In always-listening (VAD) mode, add the silence that ends a sentence (600 ms by default).

| Stage | Mode | Load | First / warm-up | Steady state | vs realtime |
|---|---|---|---|---|---|
| VAD | Silero v4 ONNX (CPU) | — | — | 1.60 ms per 32 ms frame | 20x |
| ASR | **cpu** (no VRAM) | 0.64 s | 0.54 s | **1.540 s** for 6.86 s audio (RTF 0.224) | 4.5x |
| ASR | **vulkan** (GPU) | 1.54 s | 0.13 s | **0.202 s** for 6.86 s audio (RTF 0.029) | 34x |

| Translation (Index-Translate, default endpoint) | Handshake `GET /models` | Cold first call | Warm median | Min / max |
|---|---|---|---|---|
| Chinese → Japanese | 1.11 s | 0.72 s | **0.54 s** | 0.52 / 0.74 s |
| Chinese → English | 0.79 s | 0.60 s | **0.69 s** | 0.53 / 0.84 s |

| End-to-end (6.86 s audio → ASR → translate, single run) | ASR | Translate | Total | End-to-end RTF |
|---|---|---|---|---|
| ASR = cpu | 1.51 s | 0.87 s | **2.38 s** | 0.347 |
| ASR = vulkan | 0.23 s | 0.84 s | **1.07 s** | 0.157 |

What to read out of that:

- **Vulkan is ~7x faster than CPU**, at the cost of resident VRAM (805 MiB of weights plus
  scheduling buffers; measured process delta ~1.1 GB). If it fights your game for VRAM,
  switch to cpu — end-to-end goes from about 1 s to about 2.3 s, still inside the gap between
  sentences.
- **Translation is mostly network time**: 0.5–0.9 s here. The other delays are your silence
  threshold (`min_silence_ms`, default 600 ms) and chatbox throttling
  (`min_interval_s`, default 3.5 s).
- **Cold start needs a warm-up**: a fresh connection pays TCP+TLS once (about 1 s for the
  handshake), so we `GET /models` before you start talking.

## Model downloads

| File | Size | Source | Bundled? |
|---|---|---|---|
| `Qwen3-ASR-0.6B-Q8_0.gguf` | 811 MiB (850 MB) | [handy-computer/Qwen3-ASR-0.6B-gguf](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) | Downloaded on first run |
| `silero_vad_v4.onnx` | 1.7 MB | [snakers4/silero-vad](https://github.com/snakers4/silero-vad) (MIT) | Bundled |

Mainland-China mirror of the GGUF (byte-identical, SHA-256 pinned):

- ModelScope: <https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf> — the app's
  default first source; Apache-2.0; the repo ships LICENSE / NOTICE / attribution
- HF upstream: <https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf>

You can also download manually and drop it into `%LOCALAPPDATA%\LCSAY\models\`:

```powershell
lcsay --fetch-model                 # ModelScope CDN first (20-35 MB/s in CN), then hf-mirror
lcsay --fetch-model --mirror huggingface   # or modelscope / hf-mirror
```

The app looks for the model in these places, in order, and never downloads twice:

1. `%LOCALAPPDATA%\LCSAY\models\` (this is what an install uses)
2. `models\` in the current directory / repo root
3. the HuggingFace cache `~\.cache\huggingface\hub\models--handy-computer--Qwen3-ASR-0.6B-gguf\`
