<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/lcsay-logo-dark.svg">
    <img src="assets/brand/lcsay-logo-light.svg" width="360" alt="LCSAY">
  </picture>
</h1>

<p align="center">
  <b>What you say, what others say, what's on screen — LCSAY translates it all, and can say it for you in another voice.</b><br>
  <a href="README_CN.md">中文</a> | <b>English</b>
</p>

<p align="center">
  <a href="https://github.com/lco117/LCSAY/actions/workflows/build.yml"><img src="https://github.com/lco117/LCSAY/actions/workflows/build.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/lco117/LCSAY/releases/latest"><img src="https://img.shields.io/github/v/release/lco117/LCSAY?label=release" alt="Latest release"></a>
  <a href="https://github.com/lco117/LCSAY/releases"><img src="https://img.shields.io/github/downloads/lco117/LCSAY/total?label=downloads" alt="Downloads"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-4da3ff" alt="Windows 10 / 11">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-4da3ff" alt="AGPL-3.0"></a>
  <img src="https://img.shields.io/badge/UI%20languages-7-4da3ff" alt="7 UI languages">
</p>

<p align="center"><strong>⚡ translation in VRChat&#39;s chatbox in about <code>0.8–1.1 s</code></strong><br><sub>RTX 3060, local GPU recognition, measured 2026-12-03 · CPU: 1.7–2.4 s · <a href="docs/BENCHMARKS.md">how it was measured</a></sub></p>

<p align="center">
  <img src="docs/assets/demo.gif" width="720" alt="Live captions while you speak">
</p>

<p align="center">
  <a href="#how-it-compares">Compare</a> ·
  <a href="#beyond-vrchat">Beyond VRChat</a> ·
  <a href="#why-lcsay">Why LCSAY</a> ·
  <a href="#install">Install</a> ·
  <a href="docs/USAGE.md">Usage</a> ·
  <a href="docs/FAQ.md">FAQ</a> ·
  <a href="https://github.com/lco117/LCSAY/discussions">Discussions</a> ·
  <a href="https://discord.gg/mEtQ5APEm2">Discord</a> ·
  <a href="#community">QQ group</a>
</p>

A free Windows tool for voice chat across languages. Built for VRChat, and
[usable with Discord, in-game voice and other apps](#beyond-vrchat): your speech is translated in real time
into **VRChat's chatbox**, the **clipboard** and an **on-screen caption bar**; what the other side
says appears translated as on-screen subtitles; drag a box over anything on screen to translate it; and
your translation can be read aloud for others to hear. Recognition runs on your PC (Qwen3-ASR),
so audio never leaves it; only the recognized text goes to the translation endpoint you choose.
An optional Edge online recognition needs no download but sends audio to Microsoft.

## How it compares

| | **LCSAY** | VRCT | Kikitan Translator | OVR Overlay Translator |
|---|---|---|---|---|
| Free and open source | ✅ AGPL-3.0 | ✅ | ✅ | ❌ US$8.99 |
| Works without a VR headset | ✅ | ✅ | ✅ | ❌ SteamVR only |
| Local speech recognition (audio stays on your PC) | ✅ by default | ✅ Whisper | ❌ online only | ✅ |
| Small full download | ✅ **~40 MB** installer | ❌ 510 MB (CUDA 1.8 GB) | ✅ 44 MB | ❌ 10 GB disk |
| Reads your translation aloud to others | ✅ Windows / Edge / Fish | ❌ | ❌ | ✅ |
| Choice of read-aloud voice | ✅ Fish voices (your API key) | ❌ | ❌ | ✅ cloud voice cloning |
| Hotword list for names and game terms | ✅ | ✅ Whisper only | ❌ | ❌ |
| Long text paged, each page with its original | ✅ | ❌ | ❌ | ❌ |
| Pīnyīn under Chinese translations | ✅ configurable: on/off, custom readings | ❌ | ❌ | ❌ |
| Drag-a-box screen translation | ✅ desktop and in VR | ❌ chat bubbles only | ❌ | ❌ in VR only |
| Clipboard output with auto-paste | ✅ | ✅ | ❌ | ❌ |
| Session history with per-line audio replay | ✅ off by default | ❌ | ❌ | — |
| Speaker identification (who on the other side said it) | ✅ on your PC, unsure lines stay unlabeled | ❌ | ❌ | — |
| Live captions split by speaker, colored by voice | ✅ provisional labels while talking | — | — | — |
| Match voices to names from the VRChat room list | ✅ works after they leave too | — | — | — |
| Replay what others said into the virtual mic as well | ✅ | — | — | — |
| One-click translation styles (tactful / catgirl / tsundere / custom) | ✅ | ❌ | ❌ | — |
| Captions inside SteamVR | ✅ experimental | ✅ | ✅ | ✅ |

<sub>Checked December 2026 against public docs, store and release pages, and source code (VRCT, Kikitan); OVR Overlay Translator's read-aloud rows come from its Steam update notes.
❌ = not offered or not found there; — = not verified. LCSAY's size is the program only: for local recognition the speech model (811 MiB) is a separate download, plus ~18 MB for GPU use. The table covers
LCSAY's focus. Corrections welcome in issues.</sub>

## Beyond VRChat

Sending to the chatbox is VRChat-only; the rest works with other software:

| To | In other apps and games |
|---|---|
| Understand the other side | Turn on the speaker channel: it records the default playback device, or just one program you pick, and shows translations as subtitles or in a pinned window |
| Understand text on screen | Press the hotkey and drag a box |
| Type your translation into their chat | Turn on clipboard and auto-paste: it goes into the focused text field, you press Enter |
| Let others hear your translation | Turn on read-aloud, install VB-CABLE and pick "CABLE Output" as the microphone in that app |

Mute sync and the room roster are VRChat-only too, so elsewhere switch the trigger to hotkey toggle or
push-to-talk. The speaker channel records the whole playback device by default; pick a single program (Windows 10 2004+) to leave game sound and music out.

## Seen in VRChat

![Chat bubbles from friends using LCSAY in VRChat](docs/assets/vrchat-friends.jpg)

## Interface

Home: pick languages or click a scene to switch a whole set of settings, and watch your own words appear in a VRChat-style bubble next to a live
spectrum of your microphone; four dots along the bottom of the window show at a glance whether OSC,
recognition, translation and the microphone are working.

![Home page](docs/assets/ui-dark-en.png)

Statistics: latency and counters, trends, a 90-day activity calendar, active hours, favourite worlds and
people you talk with.

![Statistics page](docs/assets/ui-dark-stats-en.png)

History: each launch is one session, read back like a chat; with speaker identification on, you can
tell who said what.

![Session history](docs/assets/ui-dark-history-chat-en.png)

Speaker channel: what the other side says is recognized, translated and shown in an
always-on-top window, never in the VRChat chatbox.

![On-screen subtitles](docs/assets/subtitle-en.png)

![Speaker chat window](docs/assets/speaker-window-en.png)

Interpreter: your translation is read aloud into VB-CABLE, so people in VRChat hear it.

![Interpreter page](docs/assets/ui-dark-interpret-en.png)

Screen translation: press the hotkey, drag a box over anything on screen, and the text is recognized
and translated.

![Screen translation page](docs/assets/ui-dark-ocr-en.png)

VR shortcuts: every trigger zone is drawn on a 3D figure wearing a headset; drag a zone to where it feels right.

![VR shortcut editor](docs/assets/vr-shortcuts-en.png)

## Why LCSAY

- **Scenes** — save languages, voice, readings, rules and more as one scene, and switch the whole set with one click
  when you talk to someone else.
- **Fast** — "typing…" lights up as soon as your words are recognized; captions appear while you
  are still talking.
- **Accurate** — an optional current local speech model and a dedicated translation model, plus your own
  hotword list and send rules.
- **Small** — ~40 MB installer; about 100 MB of RAM before the model loads; runs on CPU if the game needs the GPU.
- **Your chatbox, your way** — translation only or with the original; new lines, spaces or run-on;
  pinyin for Chinese, romaji or kana for Japanese; "typing…" indicator.
- **Bubble board** (off by default) — keep your own text in the chatbox while idle, with time, now playing,
  CPU / GPU / memory, world and player count; several boards with rotating pages, and it steps aside when you talk.
- **Hands-free in game** — VRChat mute sync by default: unmute to talk, mute to stop; or switch to
  hotkey toggle or push-to-talk (mouse side buttons work).
- **Translation style** — as is, tactful, catgirl, tsundere, or your own; only the translation changes.
- **Look back** — session history with optional audio (your own voice too); click the ear to replay for yourself only, or
  into VB-CABLE so the room hears it as well.
- **Know who is talking** — speaker identification for the speaker channel runs on your PC (off by default): captions split by
  speaker and colored per voice; unsure lines stay white and unlabeled; a new person needs 3 clean lines first; with the VRChat
  room list on, only people in the room at that time are matched; choose a Chinese, Chinese+English or English voiceprint model.
- **Works in VR (experimental, off by default)** — SteamVR caption bar, the window in the dashboard or pulled open in game with two hands, the mascot YiYi in your view,
  raise a controller to your ear and pull the trigger to talk, or hold the trigger at your forehead to translate a region
  (gestures and zones can be changed in a 3D editor); the other person's lines can sit on your wrist.
- **Pick your translator** — free default endpoint, a local model, your own OpenAI-compatible
  endpoint, or DeepL / Google with your API key; keyless backups take over if the default fails (optional); local proxy port.
- **Nothing gets lost** — paging within 144 characters / 9 lines, each bubble stays long enough to read (longer text, longer),
  minimum time on screen, short sentences merged.
- **Captions and clipboard** — click-through caption bar; copy translation, original or both, with
  auto-paste.
- **Both sides and the screen** — your mic, the other person's voice as subtitles, and
  drag-a-box OCR.
- **Read aloud** — the other side can hear your translation (off by default): Windows voices on your
  PC, or Edge TTS / Fish Audio online. With Fish you can change the voice: pick one on fish.audio and
  paste its link or ID.
- **Runs on any PC** — local Qwen3-ASR by default (GPU or CPU, audio stays on your PC); SenseVoice
  (CPU only) is lighter. Short on resources? Switch to Edge online recognition: nothing to
  download, almost no local load (audio goes to Microsoft).
- **Type instead of talking** — a hotkey pops up an input bar; the text is translated into the chatbox and read
  aloud like speech. Keep frequent lines as one-key phrases.
- **Plug into other software** (off by default) — a [local API](docs/local-api.md) for OBS captions, scripts and
  Stream Deck, with a DeepLX-compatible translate endpoint.
- **Desktop pet** (off by default) — the mascot sits on your desktop, listens, and shows exactly what you sent to VRChat.
- **Sound pack** — drop in your own clips and play them to the virtual mic with a hotkey; per-clip volume and loudness
  matching. No sounds are bundled.
- **Statistics** — per-sentence recognition and translation time, activity calendar and hours, favourite
  worlds and people (computed on your PC); the translation table exports to CSV / SRT.
- **Easy** — no account or API key; 20 languages plus your own; 7 UI languages.

## Install

1. Get `LCSAY-<version>-win64-Setup.exe` (or the portable zip) from
   [Releases](https://github.com/lco117/LCSAY/releases). Windows 10 / 11.
   The installer is not code-signed yet, so Windows may show "Windows protected your PC":
   click **More info** → **Run anyway**. The portable zip needs no installer, and every
   release lists its SHA-256 in `SHA256SUMS.txt` so you can check the download.
2. New installs use local Qwen3-ASR: download the model on the Speech page (811 MiB, fast mirror in
   mainland China). Want to talk right away? Switch to Edge online recognition there (audio goes to
   Microsoft).
3. Enable OSC in VRChat and pick your microphone and languages. Unmute to talk and mute to finish,
   or press `Shift+Alt+T` to start and stop.

More: [usage](docs/USAGE.md) · [FAQ](docs/FAQ.md). From source (Python 3.10+):

```powershell
git clone https://github.com/lco117/LCSAY
cd LCSAY
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\pip install -e .
.venv\Scripts\lcsay
```

## Privacy and data flow

**Anonymous usage statistics** go to `lcsay.lamacoco.live`: version, system and hardware summary (including the
graphics card model), engines and features used, usage counts and time, some settings, code positions of errors
and a random install ID. No speech, text, translations, screen content, keys, error messages or files. Every
field is in [docs/TELEMETRY_EN.md](docs/TELEMETRY_EN.md). On by default; turn it off on the General & about page.

Recognition is local by default, so audio stays on your PC. If you switch to Edge online recognition,
audio goes to Microsoft (including the other side's voice when the speaker channel is on). Recognized text is sent to the translation endpoint you configured (by
default the public Index-Translate endpoint; a local model or LAN endpoint keeps it local). The
update check is counted by date and version only, with no IP or ID stored, and can be turned off
(`update_home = "none"`). History stays on your disk, unencrypted; saving audio and speaker
identification (which takes voiceprints of the other side, never of your microphone) are off by
default. Full details: [docs/PRIVACY.md](docs/PRIVACY.md).

## Models and benchmarks

Qwen3-ASR 0.6B remains the default. For native streaming on a CPU or Vulkan GPU, select
Nemotron 3 (English only) or Nemotron 3.5 (multilingual) under Speech recognition.
Other options include Qwen3-ASR 1.7B, SenseVoice Small (CPU) and Edge online recognition.
Index-Translate supports a free endpoint or a local 2B model. See the measurements and downloads in
[docs/BENCHMARKS.md](docs/BENCHMARKS.md). Internals: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Roadmap

Known limits: Windows only; SteamVR features are experimental; the default translation endpoint needs a network and is a free public
service; Chinese is the best-tuned source language.

## Community

- Discord: <https://discord.gg/mEtQ5APEm2>
- QQ group: `1136657020`
- [GitHub Discussions](https://github.com/lco117/LCSAY/discussions)

## Disclaimer

- LCSAY is not affiliated with VRChat Inc. or Bilibili.
- Recording other people's voices or voiceprints is regulated in many places. Get consent and follow the
  law where you are; that is your responsibility.
- Recognition and translation can be wrong; don't rely on them for anything important.
- Some online engines use unofficial public endpoints that may stop working at any time.

## License

[AGPL-3.0-only](LICENSE), Copyright (c) 2026 LCSAY contributors. You may use, modify and
redistribute LCSAY; if you distribute a modified version, or let others use it over a network, you
must offer them its source under the same license. Releases up to and including 1.2.0 were
published under the MIT license and stay MIT. Third-party components and model licenses:
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Contributions require signing the [CLA](CLA.md).

## Credits

- [Qwen3-ASR](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf) and [transcribe.cpp](https://github.com/ggml-org/transcribe.cpp)
- [Silero VAD](https://github.com/snakers4/silero-vad)
- [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)
- [VRChat OSC](https://docs.vrchat.com/docs/osc-overview)

## Star history

<a href="https://star-history.com/#lco117/LCSAY&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/image?repos=lco117/LCSAY&type=Date&theme=dark">
    <img src="https://api.star-history.com/image?repos=lco117/LCSAY&type=Date" alt="LCSAY star history" width="720">
  </picture>
</a>
