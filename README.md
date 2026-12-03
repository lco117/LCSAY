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
  <img src="docs/assets/demo.gif" width="720" alt="Live captions while you speak">
</p>

<p align="center">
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
you are still talking, and the translation is sent within a second of you finishing.

What does leave the machine is the **recognized text**: it is sent to the translation
endpoint you configure (a public Bilibili endpoint by default, or an OpenAI-compatible
service on your LAN — in which case nothing leaves your network at all).
See [Privacy and data flow](#privacy-and-data-flow).

```
mic ──► Silero VAD split ──► Qwen3-ASR ──► per-sentence translate ──► chatbox / clipboard / overlay
        (0.6 s of silence)   (vulkan ~30x RT) (Index-Translate, free)      (all local)
```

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

The closest commercial neighbour is
[OVR Overlay Translator](https://store.steampowered.com/app/4304620/) — a paid SteamVR
overlay that does ASR + translation + OCR inside the headset. It is the right tool if you
live in VR. LCSAY is the desktop pipeline underneath that same idea, and it is free.

| | LCSAY | OVR Overlay Translator |
|---|---|---|
| Licence / price | **MIT, free** | Commercial |
| Local ASR | ✅ Qwen3-ASR 0.6B, Vulkan RTF 0.031 | ✅ local |
| Second audio source (the other person) | ✅ WASAPI loopback | ✅ |
| Both sources at once | ✅ one shared ASR queue, mic wins ties | ✅ both switches on |
| Screen OCR | ✅ drag a box | ✅ including in-headset |
| Local translation engine | ✅ Index-Translate 2B via a bundled server | ✅ local MT |
| Language pairs | 20 built in (incl. Traditional Chinese), plus custom ones | ~30 languages |
| Per-sentence latency counters (STT / translate / send) | ✅ | — |
| Chatbox batching (3 lines / 140 chars / min gap) | ✅ merged, never overwrites | — each line overwrites |
| Clipboard output + auto-paste | ✅ | — |
| Subtitles nobody else can see | ✅ desktop bar | ✅ inside the headset |
| SteamVR overlay (world / wrist / panel) | ❌ desktop overlay bar only | ✅ |
| VR controllers / gestures / in-headset keyboard | ❌ | ✅ |
| TTS (speak the translation back) | ❌ | — |
| UI languages | 7 | 3 |
| Privacy | audio never leaves the machine; recognized text goes **only** to the endpoint you configure (a LAN endpoint = fully offline) | fully offline |
| Telemetry | none; the update check is counted per day and version only (see Privacy), and can be switched off | — |

Read that table as: LCSAY wins on the **plumbing** — latency numbers you can measure,
chatbox batching that does not overwrite itself, three outputs, a fully offline option —
and loses on the **VR shell**. Buy theirs if you want a panel strapped to your wrist inside
VRChat; use this one if you want the shortest desktop path from speech to readable text.

## What it deliberately does not do

No TTS, no desktop pet, no chatbot, no web UI. The project keeps exactly three stages —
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
| ASR | Qwen3-ASR 0.6B Q8_0 (transcribe.cpp) | CPU 0.218 RTF (~4.6x realtime); Vulkan 0.031 RTF (~32.7x realtime, ~1.1 GB VRAM) |
| Segmentation | Silero VAD v4 ONNX | 512-sample frames, dual threshold with hysteresis; without it there is no such thing as "a sentence" |
| Streaming | Rolling-window re-decode | Qwen3-ASR is `supports_streaming=False` in transcribe.cpp, so we re-decode and split stable/guess by longest common prefix |
| Translation | Index-Translate (Index-Nailong-9B) | Free, no key, 0.35 s median round-trip on a warm connection; prose form asks for a single translation, which is cheapest |
| Output | OSC `/chatbox/input` | VRChat's native bubble, hard cap of 144 characters per message |

### Measured numbers (every mode measured separately)

Test machine: i5-12450H (8C/12T) / RTX 3060 Laptop / Windows 11 26300 / Python 3.13.3 /
transcribe-cpp 0.4.2. Input is `tests/assets/zh_test.wav` from this repo (16 kHz mono,
6.862 s of Chinese speech). **These are not estimates** — they come from running
`python scripts/bench.py`, which ships in the repo so anyone can reproduce them.

| Stage | Mode | Load | First / warm-up | Steady state | vs realtime |
|---|---|---|---|---|---|
| VAD | Silero v4 ONNX (CPU) | — | — | 1.53 ms per 32 ms frame | 21x |
| ASR | **cpu** (no VRAM) | 0.91 s | 0.56 s | **1.494 s** for 6.86 s audio (RTF 0.218) | 4.6x |
| ASR | **vulkan** (GPU) | 1.85 s | 0.19 s | **0.210 s** for 6.86 s audio (RTF 0.031) | 32.7x |

| Translation (Index-Translate, default endpoint) | Handshake `GET /models` | Cold first call | Warm median | Min / max |
|---|---|---|---|---|
| Chinese → Japanese | 0.13 s | 0.50 s | **0.35 s** | 0.31 / 0.38 s |
| Chinese → English | 0.10 s | 0.37 s | **0.36 s** | 0.31 / 0.39 s |

| End-to-end (6.86 s audio → ASR → translate) | ASR | Translate | Total | End-to-end RTF |
|---|---|---|---|---|
| ASR = cpu | 1.68 s | 0.46 s | **2.14 s** | 0.312 |
| ASR = vulkan | 0.23 s | 0.44 s | **0.67 s** | 0.098 |

What to read out of that:

- **Vulkan is ~7x faster than CPU**, at the cost of resident VRAM (805 MiB of weights plus
  scheduling buffers; measured process delta ~1.1 GB). If it fights your game for VRAM,
  switch to cpu — end-to-end only goes from 0.67 s to 2.14 s, still inside the gap between
  sentences.
- **Translation is not the bottleneck**: 0.35 s warm. The real cost is your silence
  threshold (`min_silence_ms`, default 600 ms) and chatbox throttling
  (`min_interval_s`, default 3.5 s).
- **Cold start needs a warm-up**: a fresh connection pays TCP+TLS once (0.50 s vs 0.35 s
  warm), so we `GET /models` before you start talking.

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
