<p align="center">
  <img src="docs/assets/lcsay-icon.png" width="104" height="104" alt="LCSAY icon">
</p>

<h1 align="center">LCSAY</h1>

<p align="center">
  <b>Say a line — the translation shows up on screen and in VRChat's chatbox.</b><br>
  <a href="README_CN.md">中文</a> | <b>English</b>
</p>

<p align="center">
  <img src="docs/assets/ui-dark-vad-caption.png" width="720" alt="Always listening with live captions">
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

- **Real-time speech translation** — the source language is selectable (Chinese / English /
  Japanese / Korean / Spanish / French / German / Russian) and so is the target; the
  `source → target` pair lives in two dropdowns on the Translate tab. Nothing is hard-coded
  to "Chinese out to some other language".
- **Type-as-you-speak** — a rolling window is re-decoded; confirmed text is bright,
  guesses are dim.
- **Two ways to talk** — press the hotkey to delimit a segment (default), or leave it
  always-listening and let VAD cut sentences for you.
- **Two audio sources** — your microphone, plus a WASAPI loopback of whatever your
  speakers are playing (i.e. the other person in the call). Each source has its own hotkey,
  language pair and output.
- **Screen OCR** — drag a box over any part of the screen and the text inside it goes through
  the same translate → output pipeline, one-shot or continuously.
- **Three outputs** — VRChat chatbox (OSC), system clipboard, bottom overlay.
- **Works with zero keys** — defaults to the public Index-Translate endpoint, so it
  translates right after install.
- **Bring your own endpoint** — any OpenAI-compatible endpoint (local gateway / DeepSeek /
  Ollama) works.
- **7 UI languages** — 中文 / English / 日本語 / Deutsch / 한국어 / Español / Русский, switchable
  under "Model & about → Language". Takes effect immediately, no restart.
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
| Screen OCR | ✅ one-shot and continuous | ✅ including in-headset |
| Local translation engine | ✅ Index-Translate 2B via a bundled server | ✅ local MT |
| Per-sentence latency counters (STT / translate / send) | ✅ | — |
| Chatbox batching (3 lines / 140 chars / min gap) | ✅ merged, never overwrites | — each line overwrites |
| Clipboard output + auto-paste | ✅ | — |
| SteamVR overlay (world / wrist / panel) | ❌ desktop overlay bar only | ✅ |
| VR controllers / gestures / in-headset keyboard | ❌ | ✅ |
| TTS (speak the translation back) | ❌ | — |
| UI languages | 7 | 3 |
| Telemetry | none | — |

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
| Source + translation per sentence | No network | `%LOCALAPPDATA%\LCSAY\history.jsonl` (plain JSONL, no size cap) | "Control → Clear" only clears the UI; to really delete it, remove the file or make it read-only |
| `api_key` / `update_token` | No network | `config.json`, encrypted with **Windows DPAPI** (`dpapi:` prefix), bound to your account | Clear the field in settings |
| Config and logs | No network | `%LOCALAPPDATA%\LCSAY\`, ACL restricted to "this account + SYSTEM + Administrators" | Delete the folder |

A few honest notes:

- **There is no telemetry.** No analytics, no crash reporting, no startup pings. The only
  two outbound connections are "the translation endpoint you configured" and
  "the GitHub release check".
- **The history file is plaintext** (`history.jsonl`). That is a deliberate trade-off:
  you can `grep` it and import it straight into a spreadsheet. If that bothers you, point
  the data dir at an encrypted volume, or delete the file after use.
- **Updates and models are integrity-checked.** An update package is only installed when it
  ships a `SHA256SUMS.txt` and the hash matches (missing file = refused, not "warn and
  continue"); the ASR model is pinned to its official SHA256
  (`f081b2d5…`, matching HuggingFace's `lfs.oid`), and a mirror that cannot provide a hash
  is refused. `LCSAY_SKIP_MODEL_HASH=1` is the emergency escape hatch.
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
  any time later from Settings > Download model, with 24-way parallel chunks and resume.
  The default source is the [ModelScope mirror](https://www.modelscope.cn/models/aawdawd/Qwen3-ASR-0.6B-gguf)
  (mainland China: 20-35 MB/s measured, so 811 MiB takes about half a minute).
- `LCSAY-<version>-win64.zip` — portable. Unzip and run `install.bat` for a one-step
  install (copies to `%LOCALAPPDATA%\Programs\LCSAY` and creates shortcuts; the model is
  fetched from inside the app), or just double-click `LCSAY.exe` to run it in place.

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

Requires Python 3.10+ (3.13 is used for development and releases). `transcribe-cpp` bundles
its own ggml CPU and Vulkan natives — no CUDA install needed.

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
lcsay --fetch-model --mirror huggingface
```

The app looks for the model in these places, in order, and never downloads twice:

1. `%LOCALAPPDATA%\LCSAY\models\` (this is what an install uses)
2. `models\` in the current directory / repo root
3. the HuggingFace cache `~\.cache\huggingface\hub\models--handy-computer--Qwen3-ASR-0.6B-gguf\`

## Usage

1. Launch `LCSAY.exe` and pick a **driver** first, then the **microphone** (the same mic
   appears once per host API — MME / DirectSound / WASAPI / WDM-KS — so they are split into
   two dropdowns instead of one long list of duplicates). The ASR model is **not** loaded at
   start-up by default (there is a switch for that on "Model & about"); it loads on the
   first hotkey press (~1–3 s; the status pill goes "Loading model…" → "Ready"). To retry
   by hand, use "Model & about → Reload".
2. Press **Shift+Alt+T** to start talking (press again to finish). Switch "Talk mode" to
   **always listening** and the button and hotkey become "Start/Stop listening", with VAD
   cutting sentences for you.
3. About a second after you stop, the translation appears in the chatbox, the overlay, and
   the list on the Control tab.

Remember to enable OSC on the VRChat side: **Action Menu → Options → OSC → Enabled**.

| Hotkey | Action |
|---|---|
| `Shift+Alt+T` | Start / stop a segment (default, configurable) |

To change it: "Model & about" → press **Capture** next to the hotkey and hit the
combination you want (a lone Esc cancels). If another program already owns it, the
line below says who - e.g. "Hotkey Ctrl+Alt+A is taken by QQ - pick another combination."
- so you are not left guessing.

### Auto-update

Six seconds after start-up the app quietly checks GitHub Releases (at most once every 24 h)
and, when a new version exists, shows a card in the **bottom-left corner**:

```
LCSAY 1.0.1 available                  x
Current 1.0.0 · new 67.3 MB · replaces itself and restarts
[ Download & install ]  [ Later ]  [ Skip this version ]
```

![Update card](docs/assets/update-toast.png)

"Download & install" does the whole thing: download (with percentage) → verify SHA256 →
spawn a detached script → this process exits → the script overwrites the install directory
→ the new version relaunches. The old directory is backed up to
`%TEMP%\lcsay-backup-<timestamp>`; on failure the script restarts the old version.

Same thing from the command line:

```powershell
lcsay --check-update     # just tell me whether there is a new version
lcsay --update           # download + verify + replace + restart
lcsay --update --no-restart
```

**A public repo needs no configuration.** If the repo is private, create a read-only token
(GitHub → Settings → Developer settings → Fine-grained tokens → **Contents: Read** for this
one repository) and paste it into `update_token` on the "Model & about" tab, or set the
`LCSAY_GITHUB_TOKEN` environment variable (takes precedence).

An update only replaces program files in the install directory. It **never touches** your
config, history, or the 811 MiB model under `%LOCALAPPDATA%\LCSAY`, nor user files such as
`portable.txt`.

### Live captions in both talk modes

| | Press-to-talk (ptt) | Always listening (vad) |
|---|---|---|
| What delimits a sentence | You press the hotkey | VAD cuts on silence |
| Live captions | Yes, typed as you speak | Yes, typed as you speak |
| Role of captions | Display **and** feed the finalized sentence to translation | **Display only** (translation runs after VAD closes the segment) |
| Why | Lowest latency: finish a sentence, it translates | Avoids translating the same sentence twice (captions + VAD) |

In vad mode the captions scroll out first; once VAD decides the sentence ended (600 ms of
silence by default) the whole segment is re-recognized (with punctuation, more accurate)
and only then translated. Stopping the listener also flushes the trailing half-sentence.

![Always listening + live captions](docs/assets/ui-dark-vad-caption.png)

### Translation table

The Control tab is not plain text but a four-column table: **source (STT) / translation /
STT time / translation time**. Both timing columns are measured: the STT column comes from
recognition (segment decode amortized per sentence; the caption path reports that round's
decode cost), and the translation column is the milliseconds from sending the request to
receiving the translation.

![Translation table](docs/assets/ui-dark-table.png)

- Rows append and scroll to the bottom automatically, alternating row colours
- "Copy table" exports the four columns as TSV, ready to paste into Excel
- The search box filters on source or translation (display only; the footer still
  reports the true total)
- Select rows and press **Ctrl+C** to copy source / translation, or use "Copy selection"
- "Export CSV" for spreadsheets, "Export SRT" for editing software; both export exactly
  the rows your filter is showing
- Only successfully published sentences appear; anything rejected by the guards
  (echo / wrong language / collision) never lands here

### UI and themes

Dark and light themes, toggled from the top-right (or "Model & about → Theme"), dark by
default. Switching rebuilds the UI, so every control follows — nothing is left behind.

Dark:

![Dark theme](docs/assets/ui-dark.png)

Light:

![Light theme](docs/assets/ui-light.png)

The window defaults to 1120×880. Speech / Translate / Output are form-style settings pages;
a one-line status sits bottom-right and the update card lives bottom-left.

**The title bar is ours.** No native caption: the top bar follows the theme and carries the
app dot, title and minimize / maximize / close. Drag to move, double-click to maximize,
resize from any edge or corner. Maximize uses the **work area** (taskbar excluded), and
minimize really goes to the taskbar and comes back. The window opens centred.

**Every settings page scrolls.** Speech / Translate / Output / Statistics / Model & about
are wrapped in a scroll container, so shrinking the window never hides a control with no
way to reach it (the wheel works directly).

**The font ships with the app**: **Noto Sans SC** (SIL OFL 1.1). It used to be `Segoe UI`,
which only covers Latin — Chinese fell back to another family, so a single line was drawn
from two fonts with mismatched weights and baselines. That was the root of the "dirty"
look. One family now covers CJK + Latin. It is registered privately with
`AddFontResourceExW(FR_PRIVATE)`: no registry writes, no system install, and a clean
fallback if the file is missing.

The UI language is switched under "Model & about → Language" — 7 of them (中文 / English /
日本語 / Deutsch / 한국어 / Español / Русский). Switching rebuilds the UI and applies immediately.
Here is the same screen in English and Japanese:

![English UI](docs/assets/ui-dark-en.png)

![Japanese UI](docs/assets/ui-dark-ja.png)

(Every screenshot here was captured from a real run on this machine; the script is
`scripts/make_screenshots.py`.)

### Overlay

A **single-line capsule** at the bottom of the screen:
`● confirmed captions + guesses · level meter`. Click-through, so it never blocks the game;
no title bar, no second line.

The rounded corners are **real window-region rounding** (`SetWindowRgn`), not transparent
key-colour trickery — switch to the light theme, record your screen, or hide and re-expose
it behind another window, and the edges stay round.

![Overlay · dark · medium](docs/assets/overlay-dark.png)

![Overlay · light · small](docs/assets/overlay-light.png)

The bottom group on the Output tab is the overlay itself: switch it off entirely
(click-through, never in the way) or tune three things:

| Item | Values | Notes |
|---|---|---|
| Overlay size | Small / Medium / Large | 380×30 / 480×34 / 620×40 |
| Overlay theme | Follow app / Dark / Light | Follows the app by default |
| Overlay opacity | 0.3 – 1.0 | 0.92 by default |

Status only, before any captions (large):

![Overlay · status only](docs/assets/overlay-large.png)

### Clipboard

Four clipboard-related settings live on the Output tab:

| Setting | Values | Notes |
|---|---|---|
| Also write to the clipboard | On/Off | Writes each published line to the clipboard |
| Clipboard content | Translation / Source (ASR) / Translation (source) | Which text gets written |
| Auto-paste into the focused window | On/Off (off by default) | Sends one Ctrl+V to the **focused window** after writing |
| When to paste | Once per session / Every line | The first does not interrupt typing; the second suits line-by-line review |
| Paste delay (ms) | 0–5000 (250 default) | Gives the target window time to take focus |

Typical use (VRChat text chat): enable "Also write" and "Auto-paste", choose "Translation"
and "Once per session" — finish speaking and the translation is already sitting in the chat
box, waiting for Enter.

> Auto-paste sends Ctrl+V to the **focused window**. If the game has focus the key may be
> swallowed or trigger a game hotkey. If unsure, leave it off and paste manually.

### Statistics page

Right next to Control sits Statistics — the whole usage picture on one screen:

| Card | Meaning |
|---|---|
| Sentences / Characters | Lines published and total translated characters |
| Talk time / Active days | Total time the mic was open, and how many days have data |
| Avg ASR / Avg translate | Per-sentence round-trip in milliseconds |
| Guard rejects / Sessions | Lines dropped by the guards (echo / wrong language / collision), recording sessions |

Below that: a 14-day bar chart of sentences, a target-language breakdown, and one line of
extras — longest session, chars per minute, best day, retries, failures, chatbox sends,
clipboard writes, model loads and backend, first use.

![Statistics page](docs/assets/ui-dark-stats.png)

It lives in `%LOCALAPPDATA%\LCSAY\stats.json` and holds **numbers only — no source or
translated text**. Delete the file and it starts from zero. Text still goes to
`history.jsonl` only (see "Privacy and data flow").

## Configuration

Config lives in `%LOCALAPPDATA%\LCSAY\config.json` (portable mode: `data\` next to the exe;
the `LCSAY_HOME` environment variable relocates the whole thing). Anything you change in the
UI is saved automatically.

`api_key` and `update_token` are run through DPAPI before hitting disk (`dpapi:` + base64),
so they cannot be decrypted on another machine or account (just re-enter them; the app still
starts fine). The file and its directory have their ACL narrowed to "this account + SYSTEM +
Administrators", so other accounts on the same machine cannot read them.

The settings people actually touch:

| Key | Default | Meaning |
|---|---|---|
| `mic_device` | `-1` | `-1` = system default input |
| `mode` | `ptt` | `ptt` = hotkey-delimited / `vad` = always listening |
| `hotkey` | `shift+alt+t` | Global hotkey |
| `asr_backend` | `cpu` | `vulkan` is 5–10x lower latency but reserves ~805 MiB of VRAM |
| `live_caption` | `true` | Type-as-you-speak; works in both ptt and vad (sluggish on cpu) |
| `source_lang` | `zh` | Source language; changeable (nothing hard-codes Chinese) |
| `target_lang` | `ja` | Target language |
| `ui_lang` | `zh` | UI language: `zh`/`en`/`ja`/`de`/`ko`/`es`/`ru` |
| `api_key` | — | DPAPI-encrypted on disk (`dpapi:` prefix); only this account can decrypt |
| `engine` | `index` | `index` = free endpoint / `openai` = your own compatible endpoint |
| `concurrency` | `2` | Translation workers; 2 halves the lag when the endpoint is slow |
| `batch_sentences` | `3` | Max sentences per chatbox message |
| `merge_below_chars` | `90` | If the previous message is shorter than this, append to it |
| `min_interval_s` | `3.5` | Minimum dwell per chatbox message (too small = messages overwrite each other) |
| `osc_enabled` | `true` | Off = translate only, no chatbox output |
| `clipboard_enabled` | `false` | Also write to the system clipboard |
| `clipboard_mode` | `translation` | Clipboard content: `translation` / `source` / `both` |
| `clipboard_auto_paste` | `false` | Auto Ctrl+V into the focused window |
| `clipboard_paste_when` | `session` | `session` (once per session) / `each` (every line) |
| `clipboard_paste_delay_ms` | `250` | Delay before pasting |
| `overlay_size` | `medium` | Overlay size: `small` / `medium` / `large` |
| `overlay_theme` | `auto` | Overlay theme: `auto` / `dark` / `light` |
| `overlay_opacity` | `0.92` | Overlay opacity |

### Using your own endpoint

On the Translate tab, switch the engine to **OpenAI-compatible endpoint** and fill in
`base_url` / `model` / `api_key`:

| Endpoint | base_url | model |
|---|---|---|
| Local OpenAI-compatible gateway | `http://127.0.0.1:8787/v1` | whatever the gateway serves |
| DeepSeek (official) | `https://api.deepseek.com/v1` | `deepseek-chat` |
| Ollama | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` |

Prompt templates using `{source}` / `{target}` are substituted with language names such as
`Chinese` / `Japanese`.

## Command line

There is a plain CLI in addition to the GUI (the packaged exe supports it too, from
cmd/PowerShell):

```powershell
lcsay --list-devices                     # list microphones
lcsay --fetch-model                      # download the ASR model (resumable)
lcsay --self-test                        # self-check: deps / model / endpoint / devices
lcsay --text "今天天气不错" --target en    # translate a piece of text
lcsay --wav test.wav --target ja --json  # translate a 16-bit mono WAV
```

## Build and release

```powershell
# 1) build the exe (PyInstaller one-dir, ~200 MB, no model)
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1

# 2) package a release: zip + one-step installer script (optionally a Setup.exe)
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.0.0
```

Artifacts land in `dist\`:

```
dist\LCSAY\                      # runnable folder (LCSAY.exe + _internal)
dist\LCSAY-1.0.0-win64.zip       # portable (includes install.bat)
dist\LCSAY-1.0.0-win64-Setup.exe # compiled from installer\LCSAY.iss with Inno Setup 6
```

Pushing a `v*` tag makes GitHub Actions build and attach these to a Release.

## Repository layout

```
src/lcsay/
  app.py          tkinter UI (Control / Speech / Translate / Output / Model)
  engine.py       orchestration: capture → captions → ASR → translate queue → output
  asr.py          Qwen3-ASR session (transcribe.cpp)
  stream_asr.py   rolling-window pseudo-streaming (stable/guess prefix)
  vad.py          Silero VAD v4 streaming segmentation
  audio.py        device enumeration / native-rate capture / resampling / ring buffer
  translator.py   Index-Translate and OpenAI-compatible endpoints, prose path, tolerant parsing
  incr.py         per-sentence queue (concurrency, guards, ordered publish, merging)
  chunking.py     chatbox packing (140 chars, aligned splitting)
  outputs.py      OSC chatbox / clipboard / history
  overlay.py      bottom capsule (Toplevel + click-through)
  models.py       model discovery and resumable download
  settings.py     flat config + endpoint presets
  hotkey.py       Win32 global hotkey
  cli.py          command line
tests/            unit tests (parsers / packing / queue / VAD / settings)
scripts/          build, packaging, one-step install
installer/        Inno Setup script
```

A word on the newer modules (the rest is covered in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)):

| File | Responsibility |
|---|---|
| `src/lcsay/i18n.py` | UI localization. The msgid *is* the Chinese source text; a missing translation falls back to it. `apply_to_tree()` translates the built widget tree in one pass |
| `src/lcsay/secrets.py` | DPAPI encryption for `api_key` / `update_token`, plus config ACL hardening |
| `src/lcsay/fonts.py` | Private registration of the bundled font (falls back to system fonts) |
| `src/lcsay/chrome.py` | Custom title bar: drag, resize, minimize/maximize, taskbar + Alt+Tab restored |
| `src/lcsay/stats.py` | Usage counters (numbers and timings only) persisted to `stats.json` |
| `scripts/bench.py` | Benchmark harness (VAD / both ASR backends / translation / end-to-end) — the tables above come from it |
| `scripts/make_screenshots.py` | Boots the real GUI and captures every screenshot (`--lang` for other UI languages) |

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
