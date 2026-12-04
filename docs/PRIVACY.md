# Privacy and data flow

[README](../README.md) · [中文](PRIVACY_CN.md)

Let us be precise about the boundary: **microphone audio never leaves the machine;
the recognized text does go over the network** (unless you point the endpoint at your LAN).

| Data | Where it goes | Where it is stored | How to turn it off |
|---|---|---|---|
| Microphone audio | **Stays local** (Silero VAD + Qwen3-ASR both run in-process) | Memory only, dropped once the segment ends | — |
| Recognized text + translation | Sent to the endpoint you configure; by default the public `index-translate.bilibili.com` | — | On the Translate tab, switch the engine to a local/LAN OpenAI-compatible endpoint |
| Same, with DeepL / Google selected | Sent to `api.deepl.com` (`api-free.deepl.com` for Free keys) or `translation.googleapis.com` with your API key, under their terms | — | Switch to another engine |
| Source + translation per sentence | No network | `%LOCALAPPDATA%\LCSAY\history.jsonl` (plain JSONL, no size cap) | "Home → Clear" only clears the UI; to really delete it, remove the file or make it read-only |
| `api_key` / `deepl_api_key` / `google_api_key` / `update_token` | Sent only with requests to the matching service | `config.json`, encrypted with **Windows DPAPI** (`dpapi:` prefix), bound to your account | Clear the field in settings |
| Config and logs | No network | `%LOCALAPPDATA%\LCSAY\`, ACL restricted to "this account + SYSTEM + Administrators" | Delete the folder |

A few honest notes:

- **Anonymous usage statistics are on by default** and can be turned off on the About page; every
  field is listed in [TELEMETRY_EN.md](TELEMETRY_EN.md). No audio, text, translations or keys.
  Other outbound connections are: the
  translation endpoint you configured; the update check and download; and, only when you click
  download, the models, the local-translation runtime and the GPU library (ModelScope, Hugging
  Face and its mirror, GitHub and its proxies, PyPI mirrors; every file is pinned by SHA-256).
  The update check goes first through `lcsay.lamacoco.live` (a Cloudflare Worker that relays
  GitHub's release JSON and `SHA256SUMS.txt`/`.sig`, then falls back to the mirrors and GitHub).
  For update checks that server adds one to a counter keyed by **date × app version × kind**;
  usage statistics additionally carry a random install ID and a system and hardware summary. No IP
  address is stored, and nothing you say is ever sent. Turn it off with `update_home = "none"` in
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
- **Translation connection check**: at startup, when translation settings change, or when you
  click the Translate dot, one request with no text goes to the current endpoint (model list /
  usage / language list, with your key).
- **The other status dots look only at this PC**: process names, which process holds a UDP port,
  and the audio device list; read-only and never sent anywhere.
- **Mute sync** (off by default) receives VRChat's mute state on `127.0.0.1:9001` while on.
- **Translation proxy** (off by default) routes remote translation requests through your local
  port; that proxy program can see where they connect.
