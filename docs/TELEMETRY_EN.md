# Anonymous usage statistics (`src/lcsay/telemetry.py`)

[中文](TELEMETRY.md) · [Privacy](PRIVACY.md)

LCSAY sends anonymous usage statistics to the project's own server, `https://lcsay.lamacoco.live`, to learn how
many people use it, for how long, which features are used and where it breaks. This page lists every field.

**On by default. To turn it off**, untick "Send anonymous usage statistics" in the installer (the
"Select Additional Tasks" page, fresh installs only) or later on the General & about page. Nothing is sent
either with `update_home = "none"` (or `LCSAY_UPDATE_HOME=none`), or when running from source.

**When**: a few seconds after the first start, then every 30 minutes while the app runs, and once on quit.
Switching it off sends one last `telemetry_disabled`, discards anything queued, and stops recording and sending.

## Never sent

- microphone or speaker audio, recognized text, translations, history, hotwords, pinyin and Japanese reading corrections;
- screenshots or screen-OCR content;
- API keys, the update token, error messages, file paths, user or device names, hardware serial numbers;
- addresses and model names of custom translation endpoints (reported as `custom`).

The server does not store IP addresses; they are used only for rate limiting. The site is hosted on Cloudflare,
which processes connection data as the network provider.

## Install ID

A random UUID created on first run, kept in `telemetry.json` in the data folder, not linked to any account or
hardware. Delete the file to get a new one. `telemetry-id` holds just the ID so the uninstaller can report removal.

## In every report

`installId`, `version`, `firstDate`, `sentAt`, `os`, `osRelease`, `arch`, `locale`, `timeZone` (time zone name such as `Asia/Shanghai`),
`gpu` (primary graphics card model), `ramGB`, `cpuCores`.

## One record per local day

Sent every 30 minutes while the app runs; the server keeps the latest one for each day.

| Fields | Meaning |
|---|---|
| `date`, `runningMinutes`, `sessions` | date, minutes open, recording sessions |
| `recordingSeconds`, `sentences`, `charsSource`, `charsTarget` | recording time, sentences, character **counts** |
| `byChannel` | sentences per channel (microphone / speaker / screen) |
| `oscSent`, `clipboardWrites` | outputs to VRChat and the clipboard |
| `sttCount`, `sttSeconds`, `modelLoads`, `modelLoadSeconds` | recognition and model-load counts and time |
| `engines` | engine, model name (built-in presets and the local model only, otherwise `custom`), endpoint kind; `calls` (HTTP requests, each retry counted), `failed` (requests that failed including retries), `failedStatus` (by HTTP status of the last attempt; `200` = unusable reply, with no status: `connect` = could not connect, `timeout` = no reply in time, `none` = other), `durations` (successful requests bucketed: `0.5s`, `1s`, `2s`, `5s`, `10s`, `more`) |
| `asrBackend`, `uiLang`, `sourceLang`, `targetLang`, `mode`, `theme` | current settings |
| `components` | optional features that are on: local translation, screen recognition, speaker channel, mute sync, hotwords, pinyin, translation proxy, speaker identification, SteamVR, VR box translation, spoken translation (and its self-only and echo suppression options), Japanese readings, one-line annotation, live recognition in the chatbox, bilingual bubble, room roster, join/leave record, bubble board (only whether the switch is on) |
| `oscEnabled`, `overlayEnabled`, `clipboardEnabled`, `historyEnabled`, `checkUpdates` | switches |

## One-off events

`first_launch`; `guide_step` / `guide_finished` / `guide_closed` (`step`); `source` (your optional answer to
"where did you hear about LCSAY"); `crash` (`where`, exception class, error code, up to 3 module:line positions
inside LCSAY, no message); `startup_failed` (`ver`: the version that did not finish starting; reported as soon
as the next start works, judged from a `startup.json` file that holds only a version and a time);
`update_start` (`ver` target, `from` current, `where`: `restart` or `exit`; when you confirm an update or the
app installs a background download on exit); `update_rollback` (`ver`, `from`, `where`: `probe` or `watch`; the
new version could not start on this computer and the previous one was restored); `telemetry_disabled` /
`telemetry_enabled`; and, from the installed version's
uninstaller, the install ID alone.
