<p align="center">
  <img src="docs/assets/lcsay-icon.png" width="104" height="104" alt="LCSAY icon">
</p>

<h1 align="center">LCSAY</h1>

<p align="center">
  <b>Say a line — the translation shows up on screen and in VRChat's chatbox.</b><br>
  <a href="README_CN.md">中文</a> | <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/lco117/LCSAY/actions/workflows/build.yml"><img src="https://github.com/lco117/LCSAY/actions/workflows/build.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/lco117/LCSAY/releases/latest"><img src="https://img.shields.io/github/v/release/lco117/LCSAY?label=release" alt="Latest release"></a>
  <a href="https://github.com/lco117/LCSAY/releases"><img src="https://img.shields.io/github/downloads/lco117/LCSAY/total?label=downloads" alt="Downloads"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-4da3ff" alt="Windows 10 / 11">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-4da3ff" alt="MIT"></a>
  <img src="https://img.shields.io/badge/UI%20languages-7-4da3ff" alt="7 UI languages">
</p>

<p align="center">
  <b>⚡ Stop talking → translation in VRChat's chatbox in about <code>0.8–1.1 s</code></b><br>
  <sub>"typing…" bubble after about 0.2–0.3 s · 3.9 s sentence: 0.75–0.93 s median · 6.9 s: 1.05–1.14 s · CPU only: 1.7–2.4 s<br>
  RTX 3060 Laptop, hotkey mode, default translation endpoint, measured 2026-12-03 — <a href="#measured-numbers-every-mode-measured-separately">details and how to reproduce</a></sub>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" width="720" alt="Live captions while you speak">
</p>

<p align="center">
  <a href="#why-lcsay">Why LCSAY</a> ·
  <a href="#how-it-compares">Compare</a> ·
  <a href="#install">Install</a> ·
  <a href="docs/USAGE.md">Usage</a> ·
  <a href="docs/FAQ.md">FAQ</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="https://github.com/lco117/LCSAY/discussions">Discussions</a>
</p>

LCSAY is a small Windows desktop tool that translates speech from your microphone in
real time and puts it in **VRChat's chatbox (OSC)**, **the system clipboard**, and a
**single-line overlay at the bottom of the screen**.

It is not one of those "record → upload to the cloud → wait for text" tools:
**audio never leaves your machine** — ASR runs locally, captions start appearing while
you are still talking, and the translation is sent about a second after you finish.

What does leave the machine is the **recognized text**: it is sent to the translation
endpoint you configure (a public Bilibili endpoint by default, or an OpenAI-compatible
service on your LAN — in which case nothing leaves your network at all).
See [Privacy and data flow](#privacy-and-data-flow).

```
mic ──► Silero VAD split ──► Qwen3-ASR ──► per-sentence translate ──► chatbox / clipboard / overlay
        (0.6 s of silence)   (vulkan ~30x RT) (Index-Translate, free)      (all local)
```

## Why LCSAY

### Fast

You see "typing…" as soon as your words are recognized, and the translation about 0.8–1.1 s after
you stop (GPU). Captions appear **while you are still talking**. Every sentence shows its own
recognition and translation time in the app.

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

That is 30–52% fewer errors on the four public Mandarin sets, from a model small enough to run
beside the game. These are the model authors' figures for the original weights (LCSAY ships the
Q8 quantization). English is roughly on par, and on many other languages Whisper large-v3 is
still ahead of the 0.6B model.

- **Hotword list** — friends' nicknames, character names and game terms are recognized the way
  you write them.

### Accurate translation: Index-Translate

From Bilibili's [published evaluation](https://github.com/bilibili/Index-Translate/blob/main/docs/evaluation.md)
(higher is better):

| Model | WMT24++ (COMET-22) | WMT26 (judge) | Follows instructions (IFscore) |
|---|--:|--:|--:|
| **Index-Translate 9B** (default endpoint family) | **0.8601** | 75.35 | **0.8209** |
| **Index-Translate 2B** (LCSAY local model) | 0.8489 | 60.26 | 0.7569 |
| Hy-MT2 7B | 0.8593 | 60.51 | 0.6079 |
| Hy-MT2 1.8B | 0.8401 | 49.35 | 0.4932 |
| TranslateGemma 12B | 0.8524 | 71.19 | 0.3068 |
| Gemini 3.5 Flash Lite | 0.8497 | 79.52 | 0.6374 |
| GPT-5.6-Sol | 0.8469 | 89.10 | 0.7624 |

The 2B model you can run locally beats Hy-MT2 1.8B on all three. These are vendor figures;
large frontier models still score higher on the WMT26 judge, and Google Translate and DeepL are
not in that table. The default endpoint serves `Index-Nailong-9B`, which upstream describes as
Index-Translate 9B merged with long-document translation.

### A chatbox built for conversation

- **"typing…" indicator** lights up as soon as speech is recognized, so the other person waits.
- **You decide what appears**: translation only or `translation (original)`; sentences on
  separate lines, separated by a space, or run straight on; a pīnyīn line for Chinese.
- **Paging that keeps pairs together**: within VRChat's 144 characters and 9 lines, long text is
  split into pages with each translation next to its original.
- **Page timing you control**: seconds per page (default 5), page limit, characters per message,
  and a minimum time on screen (default 3.5 s) so nothing gets overwritten before it is read.
- **Short sentences are merged** into one bubble instead of flashing past one by one.

### Captions, clipboard, screen

- **Live captions** in a click-through bar at the bottom of the screen: confirmed words bright,
  guesses dim, with a level meter. Three sizes, dark or light, adjustable opacity and position.
- **Clipboard with auto-paste**: copy the translation, the original or both; paste into the
  focused window once per session or after every sentence, with an adjustable delay.
- **The other person's voice** goes to a pinned window you can drag, resize and restyle.
- **Screen OCR**: press a hotkey, drag a box, get the translation; optionally copy the text.

### Statistics and a session table

Time, source, original, translation, recognition ms, translation ms and the exact chatbox
payload for every sentence, with search and CSV / SRT export. The statistics page has 20+
counters, a 14-day chart and a target-language breakdown; it stores numbers only.

<img src="docs/assets/ui-dark-table-en.png" width="720" alt="Session table with per-sentence latency">

<img src="docs/assets/ui-dark-stats-en.png" width="720" alt="Statistics page">

### Easy and private

No account, key, headset or SteamVR. A dark and light interface in 7 languages, with a first-run
wizard. MIT source, no analytics or crash reporting, API keys encrypted with Windows DPAPI, and
updates installed only with two valid signatures (Ed25519 + ML-DSA-87). The one thing counted is
the update check, by date and version, and you can turn it off.

## What it does

- **Real-time speech translation** — 20 built-in languages (including Traditional Chinese),
  plus any you add yourself; the
  `source → target` pair lives in two dropdowns on the Translate tab. Nothing is hard-coded
  to "Chinese out to some other language".
- **Pinyin** — Chinese translations can go out as three lines: Chinese / pīnyīn / (original).
- **Type-as-you-speak** — a rolling window is re-decoded; confirmed text is bright,
  guesses are dim.
- **Two ways to talk** — press the hotkey to delimit a segment (default), or leave it
  always-listening and let VAD cut sentences for you.
- **Two audio sources** — your microphone, plus a WASAPI loopback of whatever your
  speakers are playing (i.e. the other person in the call). Each source has its own hotkey,
  language pair and output.
- **Screen OCR** — drag a box over any part of the screen and the text inside it goes through
  the same translate → output pipeline.
- **Three outputs** — VRChat chatbox (OSC), system clipboard, bottom overlay.
- **Works with zero keys** — defaults to the public Index-Translate endpoint, so it
  translates right after install.
- **Bring your own endpoint** — any OpenAI-compatible endpoint (local gateway / DeepSeek /
  Ollama) works.
- **7 UI languages** — 中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский, switchable
  under "About → Language". Takes effect immediately, no restart.
- **Statistics page** — sentences, characters, total talk time, average ASR/translation
  latency, how many lines the guards rejected… 20+ counters plus a 14-day bar chart and a
  target-language breakdown. **Counters only — no text is stored.**

## How it compares

Three tools people usually weigh against LCSAY:
[VRCT](https://github.com/misyaguziya/VRCT),
[Kikitan Translator](https://github.com/YusufOzmen01/kikitan-translator) and
[OVR Overlay Translator](https://store.steampowered.com/app/4304620/) (Steam).

| | LCSAY | VRCT | Kikitan Translator | OVR Overlay Translator |
|---|---|---|---|---|
| Price / licence | Free, MIT | Free, MIT (one OCR model is VRCT-only) | Free, MIT | Paid on Steam (US$8.99), closed source |
| Needs a VR headset | No | No | No | Yes (SteamVR, VR only) |
| Speech recognition | **Local** (Qwen3-ASR) | Google online by default; local Whisper or cloud APIs optional | Online only (Bing, Groq, Gemini) | Local (Qwen3-ASR) or online |
| Translation | Free public endpoint by default; local model or any OpenAI-compatible endpoint | **Local by default** (CTranslate2); many online engines and LLMs | Online only (Google, Groq, Gemini) | Built-in online, your own API, or local Hy-MT2 |
| VRChat chatbox (OSC) | ✅ | ✅ | ✅ | ✅ |
| The other person's voice | ✅ | ✅ | ✅ | ✅ |
| Screen OCR | ✅ any region you drag | VRChat chat bubbles only | ❌ | ✅ inside VR |
| Clipboard output + auto-paste | ✅ | ✅ | — | — |
| Pīnyīn under Chinese translations | ✅ | — (romaji for Japanese) | — | — |
| SteamVR overlay | ❌ desktop only | ✅ with in-VR controls | ✅ | ✅ world / wrist, controllers |
| Speaks the translation (TTS) | ❌ | — (external tools can connect) | — | ✅ with voice cloning |
| UI languages | 7 | 5 | 4 | 20+ |
| Usage telemetry | None (update check counted by date and version, can be off) | Anonymous, on by default, can be off | — | — |

Checked in December 2026 against each project's README, docs, store page and (for VRCT and
Kikitan) source code. "—" means we found no such feature or statement, not proof that it is
absent. These projects move quickly; corrections are welcome as issues.

**Which one to pick**

- **LCSAY** — you want recognition on your own PC without setting anything up, on desktop or
  alongside VR, with pīnyīn or Traditional Chinese, and no telemetry.
- **VRCT** — you want the widest choice of engines, an in-VR UI or an OBS browser source.
- **Kikitan** — you are happy with cloud recognition and want a small, simple setup.
- **OVR Overlay Translator** — you live in the headset and want OCR over the VR world,
  controller input and spoken translations. Its listed minimum is 16 GB RAM and a GTX 1060 6GB.

## What it deliberately does not do

No desktop pet, no chatbot, no web UI. TTS is not there yet; it is next on the
[roadmap](#roadmap). Today the project keeps exactly three stages —
**ASR (qwen3asr) + translation (biliapi) + output** — and nothing else.

## Privacy and data flow

Let us be precise about the boundary: **microphone audio never leaves the machine;
the recognized text does go over the network** (unless you point the endpoint at your LAN).

| Data | Where it goes | Where it is stored | How to turn it off |
|---|---|---|---|
| Microphone audio | **Stays local** (Silero VAD + Qwen3-ASR both run in-process) | Memory only, dropped once the segment ends | — |
| Recognized text + translation | Sent to the endpoint you configure; by default the public `index-translate.bilibili.com` | — | On the Translate tab, switch the engine to a local/LAN OpenAI-compatible endpoint |
| Source + translation per sentence | No network | `%LOCALAPPDATA%\LCSAY\history.jsonl` (plain JSONL, no size cap) | "Home → Clear" only clears the UI; to really delete it, remove the file or make it read-only |
| `api_key` / `update_token` | No network | `config.json`, encrypted with **Windows DPAPI** (`dpapi:` prefix), bound to your account | Clear the field in settings |
| Config and logs | No network | `%LOCALAPPDATA%\LCSAY\`, ACL restricted to "this account + SYSTEM + Administrators" | Delete the folder |

A few honest notes:

- **There is no analytics, crash reporting or startup ping.** Outbound connections are: the
  translation endpoint you configured; the update check and download; and, only when you click
  download, the models, the local-translation runtime and the GPU library (ModelScope, Hugging
  Face and its mirror, GitHub and its proxies, PyPI mirrors; every file is pinned by SHA-256).
  The update check goes first through `lcsay.lamacoco.live` (a Cloudflare Worker that relays
  GitHub's release JSON and `SHA256SUMS.txt`/`.sig`, then falls back to the mirrors and GitHub).
  That server only adds one to a counter keyed by **date × app version × kind** — no IP, device
  or account id is stored, and nothing you say is ever sent. It exists so the maintainer can tell
  how many people are still on an old version. Turn it off with `update_home = "none"` in
  `config.json` or `LCSAY_UPDATE_HOME=none`. The update zip never goes through it, and because
  the signatures on `SHA256SUMS.txt` are verified with keys built into the app, the relay can
  decide how fast an update arrives, not what it contains.
- **The history file is plaintext** (`history.jsonl`). That is a deliberate trade-off:
  you can `grep` it and import it straight into a spreadsheet. If that bothers you, point
  the data dir at an encrypted volume, or delete the file after use.
- **Updates and models are integrity-checked.** An update is only installed when the hash
  matches and `SHA256SUMS.txt` carries valid Ed25519 **and** ML-DSA-87 signatures; the ASR model
  is pinned to its official SHA256 (`f081b2d5…`, matching HuggingFace's `lfs.oid`), and a mirror
  that cannot provide a hash is refused. `LCSAY_SKIP_MODEL_HASH=1` is the emergency escape hatch.
- **Chatbox output goes through local OSC** (default `127.0.0.1:9000`) and never touches
  a server.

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

## Install

### Option 1: the installer (recommended)

Download from [Releases](https://github.com/lco117/LCSAY/releases):

- `LCSAY-<version>-win64-Setup.exe` — double-click to install. The wizard only lays down
  the app and shortcuts and then exits; **it never downloads the model**. The ASR model
  (~811 MiB / 850 MB) is fetched from inside the app: once at first launch if you say yes,
  any time later from the Speech page, with 24-way parallel chunks and resume.
  The default source is the [ModelScope mirror](https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf)
  (mainland China: 20-35 MB/s measured, so 811 MiB takes about half a minute).
- `LCSAY-<version>-win64.zip` — portable. Unzip and run `install.bat` for a one-step
  install (copies to `%LOCALAPPDATA%\Programs\LCSAY` and creates shortcuts; the model is
  fetched from inside the app and kept in the install folder's `data\`), or just double-click `LCSAY.exe` to run it in place.

On first launch, if no model is present, it asks whether to download one — you never have
to hunt for files by hand.

### Option 2: from source

```powershell
git clone https://github.com/lco117/LCSAY
cd lcsay
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\pip install -e .
.venv\Scripts\lcsay            # launch the GUI
```

Requires Python 3.10+ (3.13 for development; release builds are pinned to 3.13.17 for its
OpenSSL 3.5). `transcribe-cpp` bundles its own ggml CPU and Vulkan natives — no CUDA install
needed (packaged builds download the Vulkan library on demand).

Development uses `requirements-dev.txt`; **packaging** installs `requirements-lock.txt`
instead (a full, sha256-pinned closure, installed with `--require-hashes`). Changed a
dependency? Re-run `scripts/gen_requirements_lock.ps1` — see [release flow](docs/RELEASE.md).

### Models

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

## Usage

Talk modes, live captions, the translation table, overlay, clipboard, settings, the
command line and the release process have their own page: **[docs/USAGE.md](docs/USAGE.md)**.

What you actually need on day one:

1. Launch `LCSAY.exe`, pick a **driver** and then a **microphone**.
2. Pick `source → target` on the **Translate** tab.
3. Press `Shift+Alt+T`, say a sentence, press it again — the translation lands in the
   chatbox, on the clipboard and in the overlay.

## Repository layout

```
src/lcsay/
  ui/             PySide6 UI: frameless window, pages, tray, wizard, updater, floating windows
  engine.py       orchestration: capture → captions → ASR → translate queue → output
  asr.py          Qwen3-ASR session (transcribe.cpp)
  stream_asr.py   rolling-window pseudo-streaming (stable/guess prefix)
  vad.py          Silero VAD v4 streaming segmentation
  audio.py        device enumeration / native-rate capture / resampling / ring buffer
  translator.py   Index-Translate and OpenAI-compatible endpoints, prose path, tolerant parsing
  incr.py         per-sentence queue (concurrency, guards, ordered publish, merging)
  chunking.py     chatbox packing (140 chars, aligned splitting)
  romanize.py     pinyin for Chinese translations
  zhconv.py       Simplified / Traditional conversion
  outputs.py      OSC chatbox / clipboard / history
  models.py       model discovery and resumable download
  settings.py     flat config + endpoint presets
  hotkey.py       Win32 global hotkey
  cli.py          command line
tests/            unit tests (parsers / packing / queue / VAD / settings)
scripts/          build, packaging, one-step install, screenshots / demo GIF, docs check
installer/        Inno Setup script
docs/             usage, FAQ, architecture, comparison notes
```

A word on the newer modules (the rest is covered in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):

| File | Responsibility |
|---|---|
| `src/lcsay/i18n.py` | UI localization. The msgid *is* the Chinese source text; a missing translation falls back to it. Translations live in `locales/*.json` |
| `src/lcsay/secrets.py` | DPAPI encryption for `api_key` / `update_token`, plus config ACL hardening |
| `src/lcsay/fonts.py` | System font stacks per UI language (no bundled fonts) |
| `src/lcsay/ui/window.py` | Frameless window with a custom title bar that keeps Aero Snap, system resize borders and the DWM shadow |
| `src/lcsay/ui/overlay_bar.py` | Bottom caption capsule (click-through) |
| `src/lcsay/stats.py` | Usage counters (numbers and timings only) persisted to `stats.json` |
| `scripts/bench.py` | Benchmark harness (VAD / both ASR backends / translation / end-to-end) — the tables above come from it |
| `scripts/make_screenshots.py` | Boots the real GUI and captures every screenshot (`--lang` for other UI languages) |
| `scripts/make_demo_gif.py` | Drives a real `OverlayBar` frame by frame and encodes `docs/assets/demo.gif` (palette + LZW + frame diff, no Pillow) |
| `scripts/check_readme.py` | CI gate for the docs: dead relative links, EN/CN section drift, missing images |
| `scripts/check_gif.py` | Decodes `demo.gif` pixel by pixel and fails if a frame came out nearly empty — a structurally valid GIF can still show nothing |

## Roadmap

Not a promise list — it is the order things are actually being built in.

| | Item | Status |
|---|---|---|
| ✅ | Speaker loopback (the other person's voice) · screen OCR · local translation engine | shipped in 1.1 |
| 🔜 | **TTS** — speak the translation into your ears and into a virtual microphone | next |
| 🔜 | **Glossary** — force the translation of names, skill names and game terms | next |
| 🔜 | **SteamVR overlay** (world / wrist / panel) + controller input | planned |
| 💭 | Plugin outputs — WebSocket, Twitch chat, SRT recorder | exploring |
| 💭 | A plain-language one-liner under every setting (the density OVR gets right) | exploring |

If one of your use cases should move a row up, say so in
[Discussions](https://github.com/lco117/LCSAY/discussions).

## Known limitations

- **Windows only**: the click-through overlay, global hotkeys and clipboard all use Win32 APIs.
- **Translation needs a network**: it calls a public endpoint. For a fully offline setup, point
  the engine at an OpenAI-compatible service on your LAN (vLLM / Ollama both work).
- **Index-Translate is a free public endpoint**: rate limits and availability are outside this
  project’s control. If it gets busy or dies, switch to your own endpoint — the app retries
  and reconnects, but cannot and should not promise that endpoint stays up.
- **The Vulkan backend competes with your game for VRAM**: 805 MiB resident. If VRAM is tight,
  use cpu (5–10x higher latency).
- **Auto-update depends on GitHub Releases**: a private repo needs a read-only token; running
  from source it only notifies and never self-replaces (use `git pull`).
- **Chinese is the best-tuned source language**: the source language is selectable (8 options
  on the Translate tab), but the prompts, sentence-splitting rules and guards are tuned most
  thoroughly for “spoken Chinese → target”. Other source languages work, they are just less
  tuned. The UI language is a separate list of 7 — see above.

## License

MIT. Third-party components and model licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Credits

- [Qwen3-ASR](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) and [transcribe.cpp](https://github.com/ggml-org/transcribe.cpp)
- [Silero VAD](https://github.com/snakers4/silero-vad)
- [VRChat OSC](https://docs.vrchat.com/docs/osc-overview)

## Star history

<a href="https://star-history.com/#lco117/LCSAY&Date">
  <img src="https://api.star-history.com/svg?repos=lco117/LCSAY&type=Date" width="620" alt="Star history">
</a>
