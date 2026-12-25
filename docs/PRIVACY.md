# Privacy and data flow

[README](../README.md) · [中文](PRIVACY_CN.md)

Let us be precise about the boundary: **new installs recognize locally (Qwen3-ASR), so audio never
leaves the machine. If you switch to online recognition, microphone audio is sent out:
to Microsoft with Edge, or to the provider you choose with cloud recognition.**
Either way, the recognized text goes over the network (unless you point the endpoint at your LAN).
Existing installs keep the engine they had: installs first made with 1.4.5 started on Edge online
recognition until you change it on the Speech recognition page.

| Data | Where it goes | Where it is stored | How to turn it off |
|---|---|---|---|
| Microphone audio | With Edge online recognition: speech is sent to Microsoft (`speech.platform.bing.com`). With cloud recognition: speech is sent to Alibaba Cloud (`dashscope.aliyuncs.com` or `dashscope-intl.aliyuncs.com`) or to the provider you choose (SiliconFlow / Groq / OpenAI / your own address) with your API key, under their terms. Local Qwen3-ASR and SenseVoice: **stays local** | By default memory only, dropped once the segment ends; with “Save audio of each line” on, one file per line in `history\` | That switch is off by default |
| Speaker-channel audio (the other side) | Same: sent out only with Edge online recognition or cloud recognition | Same as above | Use a local engine, or turn the speaker channel off |
| Recognized text + translation | Sent to the endpoint you configure; by default the public `index-translate.bilibili.com` | — | On the Translation service page, switch the engine to a local/LAN OpenAI-compatible endpoint |
| Same, when the default engine is unreachable and a backup takes over | Keyless public endpoints on `edge.microsoft.com`, `translate.volcengine.com` (Volcengine, ByteDance), `translate.googleapis.com` and `www.bing.com`, tried in that order; the text goes to whichever is used | — | Turn off “Switch to a backup engine when the default one fails” on the Translation service page (on by default). Picking one of these engines yourself sends the text there too |
| Same, with DeepL / Google / official Microsoft Translator selected | Sent to `api.deepl.com` (`api-free.deepl.com` for Free keys), `translation.googleapis.com` or `api.cognitive.microsofttranslator.com` with your API key, under their terms | — | Switch to another engine |
| A line you right-click to “Explain this sentence” or “Check the translation”; the translation of each of your lines while “Translate every sentence back for me” is on (off by default) | Sent to the translation service you chose, like any translation | Not stored | Nothing is sent unless you click; turn that switch off |
| Text of a session you choose to summarize | Sent to the translation service you chose. Text only, no audio or photos; speaker names are replaced with numbers first, also where they are mentioned in the text (names never recorded as a speaker can't be replaced) | The summary is in `history.db` and removed with the session | Nothing is sent until you press “Summarize” |
| An exported settings file | No network | Saved where you choose, in plain text: hotwords, phrases, board text and the server addresses you entered; no keys | Nothing is written unless you export |
| Source + translation per sentence | No network | `%LOCALAPPDATA%\LCSAY\history.jsonl` (plain JSONL, no size cap) | The Home table only shows this run; to really delete the data, remove the file or make it read-only |
| Text read aloud (off by default; the default engine is local) | Sent to Microsoft with Edge TTS, to Fish Audio with Fish Audio | Not stored separately | “Voice engine” on the Interpreter page |
| Session history (text, time, channel and label of each line) | No network | `%LOCALAPPDATA%\LCSAY\history\history.db` (SQLite, not encrypted) | Turn off “Keep session history” under History → Recording settings; delete past sessions one by one |
| Backup of the session history | No network | `history\history.backup.db`, made at most once a day with the same content as `history.db`; it is remade right after you delete a session, a person or a voice sample, so nothing deleted stays in it. If the file was ever damaged, the damaged copy is kept as `history-damaged-<date>.db` | Delete these files |
| Audio of each line (off by default) | No network | `history\audio\` (16 kHz WAV, not encrypted); kept 30 days and at most 2 GB by default, adjustable, any session can be kept forever | “Save audio of each line” on the same page |
| Other people's voiceprints and sample clips (off by default) | No network | Vectors in `history.db`, each with a clip of a few seconds in `history\voices\` | “Identify speakers on the speaker channel” on the Speaker channel page; every sample and every person can be deleted |
| Bubble board (off by default): your text, plus any inserted time, song title and artist, CPU / memory / GPU status, world name and player count | Sent only over local OSC to the VRChat chatbox, **visible to players around you**; no server receives it | Board text in `config.json`; readings and song titles are not stored | Turn off the bubble board; music and PC status are read only while it is on |
| VRChat instance list and world name (on by default) | No network | The list stays in memory; names you pick, world changes and the head count on arrival are in `history.db` | Turn off the instance list under History → Recording settings; while on, only VRChat's local log file is read |
| VRChat photos you took (shown in session history by default) | No network; left out of session exports | Normally not stored: while you view the history they are read from VRChat's photo folder by the time in the file name; thumbnails stay in memory. If you tick the photo box (off by default) when saving a web page or making an image of a conversation, reduced copies go into the file you save | "Show VRChat photos taken at the time in the chat" under History → Recording settings |
| A recording you pick to subtitle | No network | Only the length at the start of the file and the file times are read, not the picture or sound; the subtitles are saved as an `.srt` next to it | Nothing is read unless you use it |
| Names and times of others joining and leaving (on by default) | No network; left out of exports | `history.db`, removed with the session | “Record others joining and leaving in session history” under History → Recording settings |
| Image of the VRChat window (or the media player you listen to), used to read name tags (off by default) | No network | In memory only and dropped after reading; the name appears on the subtitle and is saved in the local session history (not if recording of joins and leaves is off) | “Label who is speaking by reading name tags” on the Speaker channel page; it looks only now and then while someone speaks. Only that window's own image is taken; on Windows 10 (or if the system can't provide it), subtitles or notifications on top of the window are in the image too while it is in front, and are dropped the same way |
| `api_key` / `deepl_api_key` / `google_api_key` / `microsoft_api_key` / `asr_api_key` / `ali_asr_key` / keys saved per provider / `fish_api_key` / `update_token` | Sent only with requests to the matching service | `config.json`, encrypted with **Windows DPAPI** (`dpapi:` prefix), bound to your account | Clear the field in settings |
| Config and logs | No network | `%LOCALAPPDATA%\LCSAY\`, ACL restricted to "this account + SYSTEM + Administrators" | Delete the folder |

A few honest notes:

- **Anonymous usage statistics are on by default** and can be turned off on the General & about page; every
  field is listed in [TELEMETRY_EN.md](TELEMETRY_EN.md). No audio, text, translations or keys.
  Other outbound connections are: the
  translation endpoint you configured; the update check and download; and, only when you click
  download, the Japanese reading dictionary (PyPI mirrors), the VB-CABLE driver package (an unmodified copy on `lcsay.lamacoco.live`, falling back to
  VB-Audio), the models (including speaker identification, which downloads when first needed after you turn it on), the local-translation runtime and the GPU library (ModelScope, Hugging
  Face and its mirror, GitHub and its proxies, PyPI mirrors; every file is pinned by SHA-256).
  The update check goes first through `lcsay.lamacoco.live` (a Cloudflare Worker that relays
  GitHub's release JSON and `SHA256SUMS.txt`/`.sig`, then falls back to the mirrors and GitHub).
  For update checks that server adds one to a counter keyed by **date × app version × kind**;
  usage statistics additionally carry a random install ID and a system and hardware summary. No IP
  address is stored, and nothing you say is ever sent. Turn it off with `update_home = "none"` in
  `config.json` or `LCSAY_UPDATE_HOME=none`. The update zip never goes through it, and because
  the signatures on `SHA256SUMS.txt` are verified with keys built into the app, the relay can
  decide how fast an update arrives, not what it contains.
- **Speaker identification collects other people's voiceprints** (off by default). Once on, its
  model (about 35 MB) downloads automatically the first time it is needed. It only
  processes the other side on the speaker channel — **no voiceprint is ever taken from your
  microphone** — and runs entirely on your machine. While it is on, every voiceprint keeps a
  sample clip of a few seconds even if saving line audio is off, so you can hear who it is and
  remove mistakes. People in the voice library are kept until you delete them; other voiceprints
  are purged after the audio retention period (30 days if that is set to forever). Recording
  other people's voices and voiceprints is regulated in many places: check that it is allowed
  where you are, and with the people concerned.
- **Cleanup removes audio only.** Past the age or size limit the recordings go and the text
  stays; use “Delete this session” to remove text too. Lowering a limit deletes nothing at once:
  it applies at the next launch or while recording continues.
- **The history file is plaintext** (`history.jsonl`). That is a deliberate trade-off:
  you can `grep` it and import it straight into a spreadsheet. If that bothers you, point
  the data dir at an encrypted volume, or delete the file after use.
- **Updates and models are integrity-checked.** An update is only installed when the hash
  matches and `SHA256SUMS.txt` carries valid Ed25519 **and** ML-DSA-87 signatures; the ASR model
  is pinned to its official SHA256 (`f081b2d5…`, matching HuggingFace's `lfs.oid`), and a mirror
  that cannot provide a hash is refused. `LCSAY_SKIP_MODEL_HASH=1` is the emergency escape hatch.
- **Translate-a-region in VR** reads one frame of the headset view and recognizes text on your PC; the
  image is neither saved nor uploaded. The recognized text goes to the translation endpoint as usual.
- **Chatbox output goes through local OSC** (default `127.0.0.1:9000`) and never touches
  a server.
- **Translation connection check**: at startup, when translation settings change, or when you
  click the Translate dot, one request with no text goes to the current endpoint (model list /
  usage / language list, with your key).
- **The other status dots look only at this PC**: process names, which process holds a UDP port,
  and the audio device list; read-only and never sent anywhere.
- **Mute sync** (the default trigger) receives VRChat's mute state on `127.0.0.1` while selected. With the automatic
  port (OSCQuery, default) it also runs a small HTTP service on loopback and announces itself over mDNS: others on
  your local network can see the service name (`LCSAY-<process id>`) and port numbers, but cannot connect, since both
  listen on this PC only. Turn off "Automatic port" to stop the announcement (fixed port 9001).
- **Translation proxy** (off by default) routes remote translation requests (and, with its own
  switches, online recognition and online speech requests) through your local port; that proxy program can see where they connect.
