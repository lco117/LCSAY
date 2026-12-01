# Usage

Everything past "install it and press the hotkey" — the talk modes, live captions, the
translation table, overlay, clipboard, statistics, every setting, and the command line.
Back to the [README](../README.md).

## First run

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

![Update card](assets/update-toast.png)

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

![Always listening + live captions](assets/ui-dark-vad-caption.png)

### Translation table

The Control tab is not plain text but a four-column table: **source (STT) / translation /
STT time / translation time**. Both timing columns are measured: the STT column comes from
recognition (segment decode amortized per sentence; the caption path reports that round's
decode cost), and the translation column is the milliseconds from sending the request to
receiving the translation.

![Translation table](assets/ui-dark-table.png)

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

![Dark theme](assets/ui-dark.png)

Light:

![Light theme](assets/ui-light.png)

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

![English UI](assets/ui-dark-en.png)

![Japanese UI](assets/ui-dark-ja.png)

(Every screenshot here was captured from a real run on this machine; the script is
`scripts/make_screenshots.py`.)

### Overlay

A **single-line capsule** at the bottom of the screen:
`● confirmed captions + guesses · level meter`. Click-through, so it never blocks the game;
no title bar, no second line.

The rounded corners are **real window-region rounding** (`SetWindowRgn`), not transparent
key-colour trickery — switch to the light theme, record your screen, or hide and re-expose
it behind another window, and the edges stay round.

![Overlay · dark · medium](assets/overlay-dark.png)

![Overlay · light · small](assets/overlay-light.png)

The bottom group on the Output tab is the overlay itself: switch it off entirely
(click-through, never in the way) or tune three things:

| Item | Values | Notes |
|---|---|---|
| Overlay size | Small / Medium / Large | 380×30 / 480×34 / 620×40 |
| Overlay theme | Follow app / Dark / Light | Follows the app by default |
| Overlay opacity | 0.3 – 1.0 | 0.92 by default |

Status only, before any captions (large):

![Overlay · status only](assets/overlay-large.png)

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

![Statistics page](assets/ui-dark-stats.png)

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
