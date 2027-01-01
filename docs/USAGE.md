# Usage

Everything past "install it and press the hotkey" — the trigger modes, live captions, the
translation table, overlay, clipboard, statistics, every setting, and the command line.
Back to the [README](../README.md).

## First run

1. Launch `LCSAY.exe` and pick a **driver** first, then the **microphone** (the same mic
   appears once per host API — MME / DirectSound / WASAPI / WDM-KS — so they are split into
   two dropdowns instead of one long list of duplicates). New installs use local Qwen3-ASR: the ASR model is **not** loaded at
   start-up by default (there is a switch for that on "General & about"); it loads on the
   first hotkey press (~1–3 s; the status pill goes "Loading model…" → "Ready"). To retry
   by hand, use "Speech recognition → Reload". If the model or the GPU library has not been downloaded
   yet, one button on the Speech recognition page fetches whatever is missing (the app also asks).
2. The default trigger is **VRChat mute sync**: unmute in game to start talking, mute to
   stop. **Shift+Alt+T** works too (press to start, press again to finish). "Trigger" on the
   Speech recognition page also offers a toggle key or hold-to-talk.
3. About a second after you stop, the translation appears in the chatbox, the overlay, and
   the list on the Home tab.

Remember to enable OSC on the VRChat side: **Action Menu → Options → OSC → Enabled**.

| Hotkey | Action |
|---|---|
| `Shift+Alt+T` | Start / stop a segment |
| `Shift+Alt+R` | Start / stop the speaker channel |
| `Shift+Alt+B` | Bring the last subtitles back for another look (taken only with on-screen subtitles) |
| `Shift+Alt+G` | Drag a box for screen OCR |
| `Shift+Alt+X` | Stop speech (taken only while Read aloud is on) |
| `Shift+Alt+V` | Interpreter on / off |
| `Shift+Alt+C` | Pop up the input bar to type instead of talking |
| `Shift+Alt+Y` | Fix the chat bubble you just sent |
| `Shift+Alt+Z` | Stop all sound effects that are playing |
| `Shift+Alt+S` | Switch to the next scene (taken only once a scene is saved) |
| `Shift+Alt+N` | Turn pasting while you speak on / off (can also be changed next to that switch) |

Inside the LCSAY window there are a few fixed shortcuts as well (they are not global): `Ctrl+K` searches settings and runs actions,
`Ctrl+F` searches the current page, `Ctrl+Tab` / `Ctrl+Shift+Tab` switch pages.

To change it: "General & about" → press **Capture** next to the hotkey, hit the combination you want
(a lone Esc cancels), then press **Apply hotkey**. If another program already owns it, the
line below says who - e.g. "Hotkey Ctrl+Alt+A is taken by QQ - pick another combination."
- so you are not left guessing.

### Auto-update

Six seconds after start-up the app quietly checks for a new version, then every 30 minutes
while it is running (after "Later" or ×, the same version stays quiet for 24 h), and shows a card in the **bottom-left corner** (see [Privacy and data flow](PRIVACY.md)):

![Update card](assets/update-toast.png)

"Download & install" does the whole thing: download (with percentage) → verify the hash and
both signatures → spawn a detached script → this process exits → the script overwrites the
install directory → the new version relaunches. Files about to be overwritten are backed up
first; on failure they are restored and the old version is started. The single-file
`Portable.exe` has no directory to overwrite, so it only opens the download page.

Same thing from the command line:

```powershell
lcsay --check-update     # just tell me whether there is a new version
lcsay --update           # download + verify + replace + restart
lcsay --update --no-restart
```

**A public repo needs no configuration.** If the repo is private, create a read-only token
(GitHub → Settings → Developer settings → Fine-grained tokens → **Contents: Read** for this
one repository) and put it in `update_token` in `config.json`, or set the
`LCSAY_GITHUB_TOKEN` environment variable (takes precedence).

An update only replaces program files. It **never touches** your config, history or models
(under the install folder's `data\` for installed copies, `%LOCALAPPDATA%\LCSAY`
otherwise), nor user files such as `portable.txt`.

### Home: languages, chat bubble, spectrum and status dots

- Pick "source → target" right on the two channel cards; it applies from the next sentence and is
  the same setting as on the Translate and Speech pages.
- The bubble in the middle shows exactly the text VRChat is showing right now. Speaking does not
  clear it; what is being recognized or translated appears below it. Long sentences turn pages
  at the end of a sentence (at a comma only when one sentence is too long by itself),
  along with VRChat, with the character count (limit 144) and page number underneath.
- The eraser at the top right of the bubble card clears the bubble above your head in VRChat; emptying the text while editing and saving clears it too.
- The bars next to the bubble are a live spectrum of your microphone (low frequencies on the
  left); they move only while recording. If they stay flat while you talk, the device is
  probably wrong.
- Four status dots sit in a strip along the bottom of the window, on every page. Hover for the reason;
  click to re-check and open the matching page:

| Dot | Green | Amber | Red |
|---|---|---|---|
| OSC | VRChat is running and listening on the port | VRChat runs but nothing (or another program) receives on the port; another machine cannot be verified | VRChat is not running, or OSC output is off |
| Speech | Model loaded | Loading, or downloaded but not loaded | Not downloaded or failed to load |
| Translate | Last translation or connection check succeeded | Checking, or the local model is not running | Last attempt failed |
| Mic | Selected device is available | Selected device missing; system default will be used | No input device, open failure or stalled capture |

### Scenes: switch a whole set of settings

Japanese with a Japanese voice for one person, original text only for another: set things up once, click
“＋ Save current settings as a scene” under the chat bubble on Home, and name it. From then on one click on the name
switches everything. Up to 20 scenes.

- **Saved in a scene**: languages (second language and speaker channel included), translation format and style, whether
  the chatbox is used, speech (on/off, engine, voice, speed, volume, language, who hears it, learning mode), the speaker
  channel switch, readings, rules, clipboard and auto-paste.
- **Shared by all scenes**: microphone, speakers and virtual cable, API keys, translation engine, trigger mode, hotkeys,
  VR, appearance, subtitle style, recognition model, hotwords, phrases.
- **Changing a setting** takes effect at once but is not saved into the scene; the name shows “changed”. “Update” saves
  it, “Revert” goes back, “＋” saves it as a new scene. If you switch away without updating, the change is discarded.
- **Rename, reorder, delete**: the “…” button, or right-click a scene. Deleting leaves your current settings alone.
- **Other ways to switch**: “Scenes” in the tray menu, `Shift+Alt+S` for the next one, or the VR shortcut action “Switch
  to the next scene”. The last two also show the scene name on the overlay.

### Bubble board: keep your own text in the chatbox while idle

For an "AFK" note, the song you are playing or your PC specs, turn on the switch on the **Bubble board** page
(off by default; the button at the top right of the bubble card on Home toggles it too). A large preview sits on top;
write line by line below it and drag to reorder.

- **Insert variables** with the `{ }` button at the end of a line: time (clock, date, time away, time online, countdown),
  music now playing (title, artist, position, progress bar), PC status (CPU model and load, memory, GPU load and model, GPU temperature),
  VRChat / LCSAY (world name, players, both languages, sentences today) and a divider line.
  Date and time can be used in parts (year, month, day, hour, minute, second, weekday, 12-hour clock). With a [plugin](#plugins) that adds board variables, the insert menu gets a "Plugins" submenu.
  There are two countdowns: `{countdown:20m}` counts 20 minutes from the moment the board is turned on (turn the board off and on, or reopen the app, to restart). Use any time you like with `s`, `m`, `h` and `d`, alone or combined: `45s`, `20m55s`, `1h30m`, `1d`, and `{countdown:23:00}` counts down to 11 pm.
  When the player reports no position (NetEase Cloud Music, for example), the app estimates the elapsed time and looks up the song length on NetEase to draw the bar; on single-track repeat it starts counting again (it cannot see you dragging the player's bar, so it is an estimate).
- **Character and line warnings**: the counter shows the real length; past 144 it says how much is over, and the excess is not sent. VRChat shows at most 9 lines, and word wrap counts, so from about 7 lines the page shows "about N/9 lines"; lines beyond 9 are not displayed (the line count is an estimate, the game font is not monospaced).
- **Translate this line**: the button at the end of a line lets you pick a language and puts the translation on the next line; variables like `{time}` are kept as they are.
- **Unavailable values show `—`**, for example the title when nothing is playing, or GPU temperature on non-NVIDIA cards.
  CPU temperature is not read. World name and player count need the room list (Speaker channel page, off by default).
- **Several boards, several pages:** up to 20 boards with up to 10 rotating pages each; the time per page is adjustable.
  A page holds 9 lines / 144 characters.
- **Speech comes first:** the board steps aside when you talk and returns after the chatbox has been idle for a while
  (15 seconds by default). To keep it up all the time, turn on "Keep the board while I speak or type, with the translation below it" (off by default):
  when space runs out, the board's bottom lines are dropped first, never the translation.
- **Scenes** remember whether the board is on and which one is selected.
- **Sharing:** "Copy as text" turns a board into a snippet; your friend imports it from the clipboard.

People around you can see the board, so think before showing your world or song. It is cleared when you turn it off
or quit the app.

![Bubble board](assets/ui-dark-board-en.png)

### Trigger modes

| Trigger | Start and stop |
|---|---|
| VRChat mute sync (default) | Unmuting in game starts, muting stops; the hotkey keeps working |
| Toggle key | Press the hotkey to start, press again to stop |
| Hold to talk | Hold the hotkey, release to stop |

Mute sync needs OSC enabled in VRChat. "Automatic port (OSCQuery)" is on by default: the app picks a free port and
announces it to VRChat, so it coexists with face tracking and other OSC tools without launch options; it takes
effect from the next mute / unmute. Turn it off to listen on the fixed port 9001 (also the fallback when the
automatic way fails); the "Speech recognition" page says so if the port is taken.

### Recognition engines

Pick one on the Speech recognition page. New installs default to Qwen3-ASR on the GPU; installs
that picked something else (including Edge) keep their choice.

| Engine | Where audio goes | Load and download | Limits |
|---|---|---|---|
| Qwen3-ASR · vulkan | Stays on your PC | ~805 MiB of VRAM; 811 MiB model plus a ~18 MB GPU library | — |
| Qwen3-ASR · cpu | Stays on your PC | No VRAM, 5–10x slower | — |
| SenseVoice | Stays on your PC | CPU only (2 threads by default, up to 4); ~231 MiB model | Chinese, English, Japanese, Korean and Cantonese only; no hotwords |
| Edge online recognition | **Sent to Microsoft** | Almost no local load, nothing to download | Unofficial interface that may stop working anytime; needs to reach Microsoft (proxy optional); no hotwords |
| Cloud recognition · OpenAI-compatible | **Sent to the chosen provider** | Almost no local load, nothing to download; needs your own API key, billed by the provider | Text appears after each sentence, so translating while speaking does not work; no hotwords |
| Cloud recognition · Alibaba Qwen3-ASR | **Sent to Alibaba Cloud** | Same, billed by duration | Text appears as you speak; no hotwords |
| Cloud recognition · Alibaba Fun-ASR | **Sent to Alibaba Cloud** | Same, billed by duration | Text appears as you speak; hotwords work with the Qwen-Audio model |

Each downloaded model shows where it is stored and has a “Delete model” button; you can download it again later (speech, speaker, screen-text and local translation models and the Japanese dictionary).

With Edge or cloud recognition only speech is sent; when the speaker channel is on, the other
side's voice is sent too.

For cloud recognition, enter your key first, then click "Load model" to check the connection:

- **OpenAI-compatible**: choose SiliconFlow, Groq or OpenAI under "Provider" and the address and
  model are filled in; choose "Other" to enter your own. Each provider's key is remembered
  separately. Groq bills at least 10 seconds per request, so watch usage with many short sentences.
- **Alibaba**: enter an Alibaba Cloud Model Studio API key; the region must match the one the key
  was created in. Both Alibaba engines share this key.

Live-caption previews are rate-limited by default according to recognition time (at most about 20%
of the time on vulkan, 35% on cpu / SenseVoice) so games drop fewer frames; each finished sentence
is still decoded in full. For a fixed refresh interval, turn on “Unthrottled captions (advanced)”.

### Translation format

"Translation format" on the Translation service page is a row of four buttons: **translation (original) /
translation only / original (translation) / original only**. With "original only" your own speech is not
translated or sent to any translation service; the speaker channel and screen translation work as before.

### Translation table

"This session" on the Home page is a seven-column table: **time / source / original (STT or
OCR) / translation / STT time / translation time / chatbox**. Both timing columns are measured:
STT comes from recognition (segment decode amortized per sentence; the caption path reports that
round's decode cost), translation is the milliseconds from sending the request to receiving the
translation.

![Translation table](assets/ui-dark-table.png)

- Click selects a row (Ctrl+C copies it); double-click expands its details (original, translation, pinyin, the exact chatbox payload);
  double-click again or press Esc to close
- Right-click to copy just the original, just the translation, or both (multi-select works); for your own lines,
  "Send this again" translates and sends them again with the current settings
- In a narrow window the text columns keep their width and the timing columns fold away
- The search box filters on original or translation (display only; the footer still reports the
  true total)
- Select rows and press **Ctrl+C** to copy original / translation
- "Export CSV" for spreadsheets, "Export SRT" for editing software; both export exactly the rows
  your filter is showing

### Finding a setting

Press `Ctrl+K` or click the search box in the title bar, type a few letters and press Enter: LCSAY jumps to that
setting and outlines it. Names, descriptions and drop-down options are all searchable. If the setting is hidden right
now (for example it belongs to a translation engine you haven't picked), you are told to turn on the related option first.

It runs actions too: start talking, turn the speaker channel or interpreting on and off, clear the bubble, switch scenes or themes, and so on.
These are marked "Action" on the right, together with their hotkey if they have one.

### UI and themes

seventeen pages in the left sidebar: **Home, History, Statistics**; under "Recognize & translate" **Speech
recognition, Speaker channel, Interpreter, Hotwords, Screen translation, Translation service**; under "Display & send"
**Send & overlay, Bubble board, Readings, VR headset, Desktop pet, Sound pack**; under "App" **Plugins, Log, General & about**. It collapses to icons. Dark and light themes, toggled in the title bar,
dark by default; "General & about → Theme" also has "Follow system", which switches with Windows.

**Background image:** pick one under "General & about → Window background image"; it is shared by all pages. "Background dim" sets how dark the picture is; "Sidebar and title bar opacity" and "Card opacity" set how much picture shows through those surfaces (smaller = clearer picture, harder text). Turn off "Also cover the sidebar and title bar" to cover only the content area.

Dark:

![Dark theme](assets/ui-dark.png)

Light:

![Light theme](assets/ui-light.png)

The window defaults to 1200×820, minimum 1000×700. The title bar is custom drawn and keeps the
system's snapping, resize borders and shadow.

**Fonts**: the app uses the fonts that come with Windows and bundles none. The order follows the
UI language (Microsoft YaHei UI for Chinese, Yu Gothic UI for Japanese, Malgun Gothic for
Korean, Segoe UI otherwise); the others fill in missing glyphs.

The UI language is switched under "General & about → UI language" — 7 of them (中文 / English / 日本語 /
Deutsch / 한국어 / Español / Русский), applied immediately. New installs start in English and the
first-run wizard asks. The wizard has four steps: language, VRChat's OSC, microphone, and the audio output to listen to.

![English UI](assets/ui-dark-en.png)

![Japanese UI](assets/ui-dark-ja.png)

(The screenshot script is `scripts/make_screenshots.py`.)

### Speaker channel (hearing the other side)

Use the switch on the speaker card on Home or on the Speaker channel page (or press `Shift+Alt+R`): the app records the default playback
device, recognizes and translates it and shows the result in a small pinned window, never in the
VRChat chatbox. It has its own language pair; with the source set to "Auto" the ASR model
decides. It follows when you change the default playback device. The window can be moved,
resized and restyled from its gear menu; gear, copy and close appear while the mouse is over it.

![Speaker window](assets/speaker-window-en.png)

The switch is remembered between launches. "Listen to" defaults to all system audio; the list shows the programs that
currently have a window (minimized counts, hidden in the tray does not). Pick one to hear only that, leaving music and
voice apps out; it is picked up again after a restart. Needs Windows 10 2004 or later.

**Judge by tone whether they've finished** (Sentence splitting card on the Speaker channel page, on by default): a pause to think no longer cuts the
sentence; the app waits up to 1.5 seconds ("Longest wait", 0.5–5 s). A model of about 8 MB is downloaded on first use and runs on your PC. It needs on-device
recognition with live captions on. When it misjudges, a sentence is finalized only after that full wait and someone else's reply may
merge into it; accuracy drops in noisy rooms, so shorten the wait or turn it off if things feel slower.
Your own speech has the same option with its own switch, in the Live captions card on the Speech recognition page (on by default).
There, phrases shorter than 1 second still go by silence only.

**Several voices** (Several people talking at once card, on by default): when someone cuts in or talks over, the sentence is marked in the subtitles and the
chat window. A model of about 7 MB, downloaded on first use, decides this on your PC; it extracts no voiceprints and saves no
audio. It only marks the sentence, it does not split the two people's words. A quick "uh-huh" or "ooh" on the side does not count; the line keeps the name of whoever is talking.

**When several people talk at once, separate them by direction** (same card, experimental, on by default): when two people talk over each other from
different directions, the line is split into two when it ends, each recognized and translated on its own. Two people at most; it
helps little when both are in nearly the same direction, leaves out a side that is only "uh-huh" or "ooh", and does nothing with several programs selected or with Edge online recognition.

**Show subtitles on the speaker's side** (off by default): when someone speaks on your left, the subtitle appears on the left
of the screen and never moves after that. The next line reuses the same spot unless the direction really changed. The toolbar on the
subtitles has the same switch. Front and back cannot be told apart; sounds behind you stay in the middle. VR subtitles have a separate
arrow. Distant voices can be skipped by level.

**Label who is speaking by reading name tags** (experimental, off by default): while someone speaks, the app looks at the VRChat window now
and then, reads the lit name tag and shows the name only if it matches the instance list; when unsure it shows nothing. Turning it on
for the first time downloads an image recognition model of about 30 MB (shared with Screen translation). Keep the instance list on, and don't
minimize VRChat; it may be windowed or behind other windows. Captures are not saved or uploaded. Names appear where "Show speaker" puts them, so turning this on turns that on too. On Windows 10,
name tags covered by subtitles can't be read while VRChat is in front. Recognized names are also saved in the session history (unless recording
of joins and leaves is off). With speaker identification on, a voice whose recent lines mostly match the same name (at least two) uses that name from then on; labels you set
yourself are never changed.
When only one name tag is lit for the whole line, the tag decides, unless this voice has already matched someone else three times or more (usually the
speaker has walked up close, their tag is out of view, and the lit one belongs to someone behind). If that person already has three or more voice samples
and the line sounds nothing like them, their name is not used either. When several are lit, a known voice is labeled by
voice, and if the two clearly disagree, no name is shown. Without speaker identification, or for the first few lines of an unfamiliar voice, the person
behind may still be shown.
For people recognized by name tag, a voice sample is saved automatically only when the tag and the voice agree. The first one needs two lines in the same
voice that both match the same tag. This only decides what is saved as a sample: a line said while their tag is lit shows the name even the first time you
meet. Lines from someone new whose tag wasn't seen stay blank until the voice is known, then get filled in. Lines that are
too short, or have someone else talking over them, are never saved as samples.
When only you and one other person are in the instance, everything you hear is labeled as that person from the first word, whether or not their tag can be
seen. This needs the audio source set to VRChat only, the instance list on, and either name tag reading or speaker identification on. The second or two after
someone leaves doesn't count, so their last words aren't given to the person who stayed. Videos and NPCs in the world are labeled as that person too at first;
once the person has three or more voice samples, lines that sound nothing like them are no longer labeled, and earlier wrong ones are taken back. With speaker
identification on, long lines labeled this way (4 seconds or more) are saved as that person's voice samples. The first one waits until the same voice has said
two long lines; after that, only lines that match the existing samples are saved. Short lines and lines with someone else talking over them are not.
Mistakes correct themselves: when the same voice later matches another name several times, the voiceprints and lines filed under the wrong person move
over. Wrong samples are removed, and the lines they labeled are checked again; if no one matches, the name is taken off. One line labeled by hand counts
as three name tag matches.
Once a voice is linked to a name, it is not compared while that person is not in the instance. "Only learn new voices when their name tag is seen; leave
unnamed voices unlabeled" (off by default) stops numbering unknown voices and leaves the unnamed ones collected earlier out of the comparison. "Check name tags every" sets the interval: shorter misses fewer short lines but uses more CPU.
People far away have name tags too small to read, and they are easily mistaken for the speaker, so tags shorter than 5.5% of the picture height are skipped by default. "Only name tags at least this tall" changes that (0 looks at tags of any size); adjust it if you changed the name tag size in VRChat.

Since 1.5.3 the channel is shown as **on-screen subtitles** by default (switch back to the chat window on the Speaker page):

![On-screen subtitles](assets/subtitle-en.png)

Subtitles float below the middle of the screen and share their settings between desktop and VR. Hover for a toolbar
(drag, settings, lock, close). Three sentences by default (1–15), longer ones stay longer. Fonts, colours, outline,
background, alignment, width, time and speaker labels are adjustable. They cannot cover exclusive-fullscreen games.
While locked, pointing the mouse at them fades them so you can see and click what's behind, such as VRChat's text box (can be turned off).
Missed something? `Shift+Alt+B` brings the last few lines back for a while.

**Show what I say here too** (Speaker channel page, off by default): your own speech also appears in the subtitles and
the chat window, original and translation together. It changes only what is shown, not what is sent.

### Session history and speaker identification

Each launch is one session. The History page switches between cards and a list (top right; the
choice is remembered, cards by default). Cards are grouped by day, several per row when the window
is wide: duration, line count, a row of activity bars (time slices, split by speaker color, gray
for unlabeled) and who spoke; hover the time line for the end time, languages and recording size, a bar for its time range and
lines per person, or an avatar for that person's count.
The list has one session per row, with a bar showing each person's share of the lines. Every session
has a number that is never reused and an automatic name (the world name when the VRChat
instance list is on, else “With …” when named people were recognized, else the first line); you can rename it. The star marks a favorite, whose
recordings are never auto-deleted. Search covers names, `#number`, people, text and translations.
Scrolling to the top of a session loads older lines. Open one to read it as a chat, your microphone on
the right and the speaker channel on the left. The icon button at the top right hides and shows
the people panel. Screen translation results are not logged.

**Stars and notes:** a line in the chat view can be starred and given a note (right-click); lines where the automatic speaker match was weak are marked "Unsure" so you can see which ones to check.

**Group by room:** cards and list can both be grouped by room (switch in the filter row): sessions of the same room sit together with a room-name row at each change; rooms that were recognized come first, unrecognized ones last, newest first inside each group. List column widths can be dragged.

**Session analysis:** open a session and use the two buttons at the top. "Talk share and timeline…" shows how long each person spoke, how long several people talked at once, and jumps to a sentence when you click its block on the timeline. "Voiceprint map and samples…" plots each person's voiceprint on a plane (closer = more similar voice) and lists sample quality: samples that are too short or may contain another person or noise are flagged and can be removed. The map can also be opened from the top of the voiceprint library page.

**Export and import:** the “···” menu in the title row has “Import sessions”, “Export all sessions” and “Select sessions to export” (tick cards, then “Export selected”); the “···” on a single card exports just that session. The export is one `.lcsay.zip` with every line (source and translation) and a readable transcript; “Also export recordings” adds the audio of each line. Voiceprints are never included, and imported people have names only.

**Searching:** whatever you type in `Ctrl+K`, the last result searches the session history for it. While you search in the list, each card shows the line that matched. Opening it lists only the matching lines; "Show context" next to a line takes you back to that point in the conversation.

**Summarizing a session:** pick "Summarize this session…" in the "···" menu of a session card, then press "Summarize". You get a few points: what was talked about, what was planned, what to remember. The text goes to the translation service you chose, with speaker names replaced by numbers first; the result is saved with the session and can be searched. A language model writes it, so check dates and times against the original lines. Services that only translate (DeepL, Edge and so on) and the local translation model can't do this; use the default engine or an OpenAI-compatible endpoint.

**Explaining a line:** right-click someone else's line and pick "Explain this sentence" for its meaning, the hard words and the tone.

**Moving your settings:** "General & about → Export and import settings". Keys, devices, history and sound files are not included. Your current settings are saved as `config-before-import.json` in the data folder before an import.

**Making an image of a conversation:** right-click a line and pick "Make an image of this conversation". Choose how many lines before and after to include, then copy it or save it as a PNG. Names, the world and date, and the photo taken at the time are left out unless you switch them on. The image is made on your PC and never uploaded.

**Saving a session as a web page:** pick "Save as a web page…" in the "···" menu of a session card. The conversation and the worlds you visited go into one `.html` file; double-click it to open it in your browser, no internet needed. Photos taken at the time are left out unless you tick the box. The page has a search box (click a hit to jump to its place in the full conversation) and a switch for both languages, the original or the translation; click a photo to enlarge it. If you leave names out, avatars show A, B, C instead.

**Photos** (off by default, turn it on in "Recording settings"): photos taken with the VRChat camera while LCSAY was open appear in the conversation at the moment you took them, on the right with your avatar like your own messages (read from VRChat's own photo folder, including a folder you changed in VRChat). Click to open the original, right-click to copy it or open its folder; "Photos" in the filter row shows only the pictures. Steam screenshots (F12) are kept in Steam's own folder; turn on "Also show Steam screenshots (F12)" to include them (VRChat only, no other games). Renamed files can't be matched.

“Recording settings” covers history and audio; the speaker identification switch is on the Speaker
channel page:

| Switch | Default | Notes |
|---|---|---|
| Keep session history | on | Text only |
| Save audio of each line | off | Click a bubble to replay it; kept 30 days and at most 2 GB by default, favorite sessions are never cleaned up |
| Audio format | Opus 24k | About 10.6 MB per hour of speech; each option shows its size. The button below it compresses old recordings to the chosen format; it can be stopped and resumed any time |
| Identify speakers on the speaker channel | off | Once on, the model (about 35 MB) downloads automatically the first time you use the speaker channel, or manually on the Speaker channel page |

With speaker identification on:

- Recognized lines are tagged “Voice 1”, “Voice 2” in the speaker window and in history; a voice
  gets a number after 3 clear sentences (adjustable). By default short lines (under 2 s of speech) and mixed
  lines are labelled too: short ones only match already numbered voices (otherwise left blank), mixed ones are
  split, and the line is only marked as several voices; expand it to see who said which part. Turn off “Also split and label very short or multi-speaker
  sentences” if you don't want that.
- With the room list on, you can pick a player from the room when naming a voice; "Keep unnamed voices for N days" cleans up the rest automatically.
- Naming a voice puts it in the voice library, so later sessions recognize it. Use “Merge into…”
  when two numbers are the same person.
- With line audio saved, mixed lines are cut into single-voice parts. Press the two-people button
  above the bubble to get one row per part: play it, press “Who is this?” and pick a name. The
  line’s avatar follows (overlapping avatars for several people). One line is open at a time.
- Fix a wrong whole-line label by clicking the avatar. Manual labels also remember the voice, with
  “Undo” in the message at the bottom; very short or overlapping speech is labeled only.
- Labeling adds a reference clip for that person, which improves recognition; the model itself never
  grows. Samples are not one per line: at most 8 automatic and 24 manual ones per person. Expand
  “Voice samples” to play or remove them.
- Only other people on the speaker channel are identified, never your microphone. The speaker
  channel is muted while a recording is replayed.

**VRChat instance list** (on by default; turn it off under History → Recording settings): the app reads
VRChat's local log. In the session being recorded, “Who is this?” and
the avatar menu let you pick a name from the room, and sessions you haven't renamed use the world
name. No network, no login.

With the instance list on, session history marks each world change with its time and how many people were
already there. When a session spans several worlds, its automatic name uses the one you talked in most, the
“N worlds” button next to the title jumps to each part, and renaming lets you pick one. A separate switch,
“Record others joining and leaving in session history” (on by default), also shows who came and went; those
records stay on this PC and are left out of exports. Only changes while the app is running, after the session's
first line, are recorded; older sessions cannot be filled in.

See [Privacy and data flow](PRIVACY.md) for what is stored and how it is cleaned up.

### Interpreter (read aloud)

Turn it on from the Interpreter page and the translation of what you say is spoken with a Windows
voice so others can hear it. Off by default. “Setup steps” on that page walks through the VB-CABLE
route and has the “Install VB-CABLE” button.

- **No mixer software**: click “Install VB-CABLE” (the app downloads the unmodified official package,
  checks it and opens its own installer; click “Install Driver” and restart the PC afterwards. VB-CABLE
  is donationware by VB-Audio, [website](https://vb-audio.com/Cable/))
  and choose “CABLE Output” as your mic in VRChat. The app sends your real microphone and the speech
  into it (“My own voice” set to be sent by this app; the extra switch keeps it going while interpreting is off), so that path is silent when the app is closed.
- **With mixer software** (Voicemeeter, ASIO Link …): under Advanced, point speech output at a spare
  virtual playback device, set “My own voice” to not be sent by this app, and mix it into your VRChat
  bus. Your voice never goes through the app. The recognition mic must carry voice only, or the app
  recognizes its own speech; the “Test” button checks this.
- **Keep your mic on**: speech starts about a second after you finish. With mute-synced triggering,
  muting cuts others off from it; please switch to hotkey triggering.
- **Bubble while translate-while-speaking is on** (Speech recognition page): the VRChat bubble refreshes live as
  "translation (what you are saying)", laid out like the two format switches on the Translation page; the previous
  translation stays above if both fit, and the full sentence replaces it when you stop. The separate
  "show recognized text" switch was removed.
- **Two languages in the chatbox** (Home page, next to Style): adds a second target; each translation
  gets its own line, with the original (no parentheses) third. Twice the translation usage, and more paging past 144 characters: every page then carries both languages, and the original is left out when it does not fit in one bubble.
- **Speech language**: same as the chatbox by default. With another language each sentence sends two
  translation requests at once, one to read and one for the chatbox (twice the translation usage).
- The voice follows the speech language, or pick one yourself; the volume slider is on the top card and also
  changes the sentence that is playing; speed and the output device are on the Advanced card. Add missing languages in Windows
  speech settings.
- **Engine**: Windows voices by default (local and fastest). Edge TTS and Fish Audio sound more natural
  but send the translation to Microsoft or Fish Audio and are slower. Edge uses an unofficial endpoint
  that may stop working. Fish needs your own API key (or the FISHAUDIO_API_KEY variable) and starts with the free model and a default
  voice; paste a fish.audio link or ID into “Voice ID” to change it. On failure the Windows voice is used.
  DeepSeek needs your own key (leave it empty if translation already uses DeepSeek directly), bills per character,
  speaks 10 languages and has no speed control. Alibaba Cloud Model Studio also needs a key (leave it empty to use the
  one from the Speech page, or the DASHSCOPE_API_KEY variable) and is billed by usage; Flash starts sooner, Plus sounds
  better but reads only Chinese and English, so other languages go to Flash. The small local model works offline and needs no key; it speaks only
  Japanese and Mandarin and is downloaded when first chosen (12 / 18 MB). Other languages, and Chinese with English
  words in it, use the Windows voice.
  To send an online engine through a proxy, turn on its local-proxy switch on the same page.
- **Only for yourself**: turn off “The other side hears the speech” and it plays only on your playback device,
  while others still hear your own voice. Works without VB-CABLE.
- **Echo suppression** (“While speaking, mute my own voice to others”, off by default): while speech plays, your own voice is not passed on; recognition
  and translation continue. Turn it on if others hear echo. It only affects your voice passing through this app,
  so it does nothing if you mix with your own mixer software.
- Stop speaking with the button or Shift+Alt+X. More than 15 s of backlog drops the old audio.

### Typing instead of talking, and phrases

Use the input box at the top of the home page, or press `Shift+Alt+C` for an input bar at the bottom of the screen.
Enter translates the text into the chat bubble, reads it aloud and records it like speech (it never auto-pastes).
The bar closes itself and returns focus to the game; `↑` `↓` bring back earlier entries.
Exclusive full-screen games cover the bar; use borderless window mode.

Shortcuts while typing (both boxes): `@` lists the people in the room and inserts the name without the @; `/` at the start inserts a saved phrase. Keep typing to filter, `Tab` or Enter picks, `↑` `↓` move (`W` `S` too, before you type a filter), `Esc` closes the list.
Names come from the VRChat room list, read from local logs only. They are translated with the sentence, so a few may come out spelled differently.

"No translation" next to the box sends exactly what you type; click again to translate. It resets when the app restarts.
With text-to-speech on, untranslated text is read aloud only if it is in the reading language.

The ☆ at the right end of both boxes opens your phrases: send, save (up to 9) or delete them, or pick a ready-made one.
In the input bar, `Alt+number` sends one directly. In VR,
open the LCSAY window and click it there. The first three can be bound to VR controller shortcuts ("VR headset" page, action
"Send phrase 1"): reach for your ear to send "Sorry, I didn't catch that", for example. You can also right-click something
you said (home page or session history) and pick "Save as phrase"; `Ctrl+K` finds every phrase.

### Desktop pet

Off by default; turn it on in the "Desktop pet" page. A red antenna light means the mic is listening, white means
the speaker channel is on. By default its bubble matches the VRChat chatbox exactly (only what you send); what
others say, and errors and warnings, are separate switches on the same page. Drag it, throw it, click to poke, rub its head to pet
it; double-click opens the main window, right-click has talk, type, phrases and options. It hides while an app is
full screen.

**Avatar reacts to the translator**: turn on "Send translator status to your avatar" on the Pet page (off by default). Add an
Int parameter `LCSAY_State` to the avatar's Expression Parameters (tick Synced so others see it) and switch animations in
the FX layer: 0 idle, 1 listening to you, 2 translating, 3 sent, 4 reading aloud, 5 hearing someone else, 6 failed. After
changing parameters, use Action Menu → Options → OSC → Reset Config.

### Sound pack

The page starts empty; no sounds are bundled. Drop audio files (wav / mp3 / flac / ogg; several files or folders)
on the dashed box or click it. Files are copied into the data folder. Each row has play / pause, progress, its own
volume, a drag handle for ordering, click-to-rename, and a "…" menu for the hotkey and delete. One clip plays at a
time. "Play to" prefers VB-CABLE so the other side hears it; "Play to me too" is on by default. "Match loudness"
evens out clips at playback without changing files. Stop-all defaults to `Shift+Alt+Z`. The progress bar works like a video site's: the knob is always visible and hovering shows the time; you can click or drag the bar of a clip that is not playing yet and it starts from there. Audio written to VB-CABLE now uses small 10 ms blocks with low latency, and monitoring uses small blocks too, so the other side hears fewer stutters; callbacks that arrive too late are written to the log. Sounds belong to their
authors; check the license before using them.

![Sound pack](assets/ui-dark-sounds-en.png)

### Plugins

The **Plugins** page is in the "App" group. A plugin is a small add-on written by someone else, such as "Song request": when someone (or you) says "play xxx", it searches NetEase Cloud Music or Spotify and plays it. The page has two cards:

- **Installed:** one row per plugin with name, version, description and an on/off switch. Click a row to open its details: a horizontal "Connection & checks" strip (for example whether NetEase search works and whether the client is installed, with "Re-check") and the plugin's own settings; "Back" is at the top left. Only plugins you switch on are loaded, and they load right after startup, not at the first recording.
- **Official plugins:** the latest list is fetched when you open the page, and a plugin is downloaded only when you click "Install"; switch it on afterwards. The list and the packages go through the same dual-signature check as app updates and nothing is installed if it fails.

The three icon buttons at the top right are: open the plugins folder, rescan, refresh official plugins; the "?" next to the title explains the page. Your own plugins go into the `plugins` folder in the data directory (see [plugins.md](plugins.md), Chinese). "What this plugin uses" in the details lists what a plugin declares, and you are asked to confirm before an unofficial plugin is switched on.

**A plugin has the same permissions as this app; never switch on one from an unknown source.**

![Plugins page](assets/ui-dark-plugins-en.png)

With "Song request" installed, the board's "Insert variable" menu gets "Plugins → Song request": song title, artist, previous / current / next lyric line (for any song NetEase is playing). The playback position is an estimate; if lyrics are off, adjust "Lyric time offset" in the plugin's settings.

### Local API

For OBS captions, scripts and Stream Deck. Off by default; see [local-api.md](local-api.md) (Chinese).

### Screen translation

Enable it on its page, press the hotkey and drag a box: it recognizes once, translates and shows
the result in a small window. The screen freezes the moment you press the hotkey, so you select and
read that still image; Esc or right-click cancels. Lines that wrap one sentence are joined before
translating, and tilted lines (signs, posters) are read too. Its models (about 30 MB) are downloaded on that page.

The result window closes by itself once you have had time to read it (on by default, adjustable).

The language it translates into is chosen separately on that page ("Translate into"); it does not follow the interface language. Text in the image is recognized with the language detected automatically: Chinese, Japanese and English by default, and Korean too once you download the text-recognition extension.

### Hotwords and rules

![Hotwords and rules](assets/ui-dark-hotwords-en.png)

**Hotwords**: nicknames, people, game names; recognition spells them the way you wrote them. Off by default. Type a word
and press Enter (several can be pasted, separated by commas); click ✕ on a chip to delete it. Changes apply at once.
Nouns only, ideally under 60. Edge, SenseVoice and most cloud recognition do not support hotwords.

**Rules**: "if what you say / the translation contains some text, then …": replace (empty deletes), append, send a fixed
text instead, or don't send. Plain text matching, case-insensitive, no model involved. Rules on your speech run first
(replacing changes what gets translated), then rules on the translation. Only your microphone is affected; typed
messages and other people's subtitles are not.

To read your own words aloud, pick “Original only” as the translation format and turn on the interpreter; save it as a
[scene](#scenes-switch-a-whole-set-of-settings) to switch back and forth. A warning appears at the bottom right when the microphone selected in VRChat means others will not hear you. Readings can also be added to the original text
(Readings page, off by default), and language drop-downs can be searched by typing.

### Readings and Traditional Chinese

The **Readings** page, under "Display & send":

- **Each place has its own switch, all off by default**: pinyin for Chinese translations in the bubble and in
  the speaker window; Japanese readings for translations in the bubble and speaker window, and for Japanese
  spoken by others. A bilingual bubble gives each translation its own reading.
- **Layout**: in the bubble, readings are variables in the layout box on the Output page. In the speaker window
  and clipboard they go on their own line by default, or on the same line as "translation [reading] (original)".
- **Chinese** gets pinyin. Fix a wrong reading in the corrections box, one per line: `重庆=chóng qìng`.
- **Japanese** gets romaji or hiragana after you download the dictionary on that page (about 19 MB,
  112 MB unpacked; you can delete and re-download it). Names and words with several readings are often
  wrong; correct them like `一人=ひとり`.
- The bottom of the page previews a sentence as you type.
- Choosing "Traditional Chinese" as source converts recognized text to Taiwan Traditional; as
  target the translation comes out in Taiwan Traditional.

### Overlay

A **single-line capsule** at the bottom of the screen: status dot, confirmed captions plus the
part still being guessed, and a microphone spectrum. It is click-through; only a small grip at the right
end opens a menu (open settings / close overlay / hide this time).
It also appears while the recognition model loads: yellow dot while loading, green when ready, red if it failed.

![Overlay · dark · medium](assets/overlay-dark.png)

![Overlay · light · small](assets/overlay-light.png)

The bottom group on the Send & overlay page switches it off or tunes it:

| Item | Values | Notes |
|---|---|---|
| Overlay size | Small / Medium / Large | |
| Overlay theme | Follow app / Dark / Light | Follows the app by default |
| Opacity / bottom gap | 0.3–1.0 / 0–400 px | Opacity 0.92 by default |
| Hide the overlay when there has been no new text for a while | On/Off (off by default) | You choose how long, 60 s by default. It also hides while recording and comes back as soon as you say something new; the VR overlay does the same |

Status only, before any captions (large):

![Overlay · status only](assets/overlay-large.png)

### Voice typing

Types what you say straight into other programs. The settings are in the Voice typing card on the
Send & overlay page:

| Setting | Values | Notes |
|---|---|---|
| Paste into the current window while I speak | On/Off (off by default) | Words are pasted as soon as they are confirmed, and the rest follows when the sentence ends (with Edge online recognition, each sentence is pasted when it ends). The original text is pasted, without waiting for the translation. Text goes into whichever window you are using at that moment; to keep a sentence in the window it started in, click the gear on the overlay and turn on "If I switch windows mid-sentence, wait until I switch back to paste the rest" (off by default, waits up to 1 minute). While this is on, the bottom overlay stays on screen with a mic button, a gear (common settings) and × (stop pasting); you can drag it, and clicking it leaves the cursor in the window you are typing in. "Auto-paste" and "When to paste" under Clipboard are disabled meanwhile |
| Stop recording automatically when I have been quiet for a while | On/Off (off by default) | A recording you started with a single press stops after this long without new words, in case you forget it. Hold to talk and following the in-game mic are left alone |
| Stop after silence of | 1–1000 s (30 by default) | When recognition only gives text after a whole sentence, it waits a little longer, so it never stops while you are talking |

### Clipboard

These clipboard-related settings live on the Send & overlay page:

| Setting | Values | Notes |
|---|---|---|
| Also write to the clipboard | On/Off | Writes each published line to the clipboard |
| Clipboard content | Translation / Source (ASR) / Translation (source) | Which text gets written |
| Auto-paste into the focused window | On/Off (off by default) | Sends one Ctrl+V to the **focused window** after writing |
| When to paste | Once per session / Every line | The first does not interrupt typing and joins your sentences into one paragraph; the second suits line-by-line review |
| Paste delay (ms) | 0–5000 (250 default) | Gives the target window time to take focus |

Typical use (VRChat text chat): enable "Also write" and "Auto-paste", choose "Translation"
and "Once per session" — finish speaking and the translation is already sitting in the chat
box, waiting for Enter.

> Auto-paste sends Ctrl+V to the **focused window**. If the game has focus the key may be
> swallowed or trigger a game hotkey. If unsure, leave it off and paste manually.

### Statistics page

Right below Home sits Statistics — the whole usage picture on one screen:

| Card | Meaning |
|---|---|
| Sentences / Characters | Lines published and total translated characters |
| Talk time / Active days | Total time the mic was open, and how many days have data |
| Avg ASR / Avg translate | Per-sentence round-trip in milliseconds |
| Guard rejects / Sessions | Lines dropped by the guards (echo / wrong language / collision), recording sessions |

Further down:

- a **14-day** bar chart (sentences, characters or talk time) and a target-language breakdown;
- an **activity calendar** of the last 90 days (hover a day for its numbers) and your **active hours**;
- **favourite worlds** (needs the VRChat instance list) and **people you talk with** (needs speaker
  identification; named voices only);
- **languages you speak and hear**, guessed from the script (all Latin-alphabet text counts as English);
- per-channel figures and one line of extras: longest session, chars per minute, best day, retries,
  failures, chatbox sends, clipboard writes, model loads and backend, first use.

Hours, worlds, people and languages are worked out from the session history on your PC (imported sessions
are left out). When the matching feature is off, the card offers a button to turn it on.

![Statistics page](assets/ui-dark-stats.png)

![Statistics calendar and rankings](assets/ui-dark-stats-more-en.png)

The counters live in `%LOCALAPPDATA%\LCSAY\stats.json` and hold **numbers only — no source or translated
text**; delete the file and they start from zero. Worlds, names and languages are not stored again: they are
read from the session history when you open the page (see "Privacy and data flow").

## SteamVR (experimental)

![VR shortcut editor](assets/vr-shortcuts-en.png)

Only for headsets streaming to SteamVR on this PC (Pico Connect, Steam Link, Virtual Desktop,
Quest Link, etc.). Turn it on in the **VR** page. LCSAY connects once SteamVR is running and
never launches it for you.

| Feature | How |
|---|---|
| Start / stop speaking | Raise either controller to your ear (light buzz) and pull the trigger (strong buzz). The game receives that trigger press too |
| Shortcut zones | The **VR** page lists the shortcuts; “Edit shortcuts…” opens a window (changes apply on “Save”; Cancel or closing discards them) with every trigger zone on a 3D figure on the left and the selected shortcut on the right (what it does / how to trigger / where). The list number is the priority when zones overlap on the same button (drag rows to reorder; the eye turns one off); tools are the icons in the view, and the corner axis gizmo switches views (its centre toggles parallel / perspective). Each number has its own colour; disabled shortcuts are grouped at the bottom of the list. Drag the red / green / blue arrows to move, rings to rotate, cubes to scale (W / E / R). Function (talk, translate a region, window, speaker channel, interpreting, stop speaking, clear bubble), button (trigger, grip, A/X, B/Y, stick, trackpad), gesture (press, double, long, hold, swipe, touch, dwell, both hands, pull apart), thresholds, hand and shape (ellipsoid, box, capsule) are all editable; add, disable or delete entries. The rows below describe the defaults. With custom SteamVR bindings, bind the new actions there |
| VR caption bar | Appears below your view while you speak; same content as the desktop bottom overlay |
| Settings in VR | Press the system button to open the SteamVR dashboard and pick the LCSAY icon. Scroll with the thumbstick, or hold the trigger and drag up or down |
| Window in game | No SteamVR menu needed: bring both hands together in front of you, hold both triggers and pull apart. The window appears, sized by how far you pull. Hold both with hands apart and bring them together to close. Point and pull the trigger to click, drag to scroll. The game receives these trigger pulls too. The **VR** page also has “raise a controller above your head” (off by default) |
| YiYi in VR | Turn it on in the **VR** page (off by default): the mascot follows your view, only you can see it, and its bubble keeps the latest translation (up to 60 s). Sliders set position and size. The bubble switches follow the Desktop pet page. Point a controller at it (it grows and buzzes) and pull the trigger to show / hide the window |
| Translate a region | Off by default; turn it on on the **VR** page. Raise a controller to your forehead and pull the trigger: the view freezes. Point the same controller, hold the trigger and drag a box, release to recognize. The translation covers the original text and stays there when you turn your head; texts at different distances each get their own spot (up to four), and slanted text gets a slanted translation; forehead + trigger again dismisses it. Uses the Screen translation model and source language |
| Speaker window | On by default, at the lower right of your view (follows head). Change it on the **VR** page: left wrist, lower right of view (follows head), follows your body (stays put when you look up or down), or fixed in space (“Bring in front of me” re-places it). With the SteamVR menu open, point the laser at the window, hold the trigger and drag it; the position is remembered per mode (“Reset position” clears it). A slider sets the size. Shown while the speaker channel is listening or the SteamVR menu is open |

Not available from VR: minimise / close / drag the window, file export, recording keyboard
hotkeys, the desktop screen-region picker (use the box-select shortcut in VR instead).

If it will not connect, read the status dot. The usual cause is **Steam / SteamVR running as
administrator**: quit them, start Steam normally, then your streaming app and SteamVR. Remember to
pick the headset or streaming microphone on the **Speech** page.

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
| `mode` | `mute` | `mute` = VRChat mute sync / `ptt` = toggle key / `hold` = hold to talk |
| `hotkey` | `shift+alt+t` | Global hotkey |
| `asr_backend` | `vulkan` | `cpu` uses no VRAM but is 5–10x slower; vulkan reserves ~805 MiB and downloads its library on demand; `sensevoice` is a separate ~231 MiB CPU-only model (2 threads, no GPU) that only understands Chinese, English, Japanese, Korean and Cantonese and ignores hotwords; `edge` sends your voice to Microsoft's speech service through the Edge browser's internal interface (almost no local CPU/GPU, no download, needs to reach Microsoft (proxy optional), no hotwords, may stop working whenever Microsoft changes it; only speech is sent, and it always streams, even with live captions off). Live-caption previews are rate-limited so recognition stays under 20% of GPU time on vulkan and 35% on cpu / sensevoice; the final text of each sentence is still decoded in full |
| `live_caption` | `true` | Type-as-you-speak (sluggish on cpu) |
| `caption_unthrottled` | `false` | Unthrottled live captions (snappier, more GPU / CPU) |
| `sensevoice_threads` | `2` | CPU threads for SenseVoice (1–4) |
| `source_lang` | `zh` | Source language; `auto` lets the recognition model decide (not with Edge online recognition, which then assumes Chinese) |
| `target_lang` | `ja` | Target language (set once when you first pick the UI language) |
| `ui_lang` | `en` | UI language: `zh`/`en`/`ja`/`de`/`ko`/`es`/`ru` |
| `api_key` | — | DPAPI-encrypted on disk (`dpapi:` prefix); only this account can decrypt |
| `engine` | `index` | `index` = free endpoint / `openai` = OpenAI-compatible endpoint / `deepl` / `google` / `microsoft` |
| `deepl_api_key` / `google_api_key` / `microsoft_api_key` | — | DeepL / Google / Microsoft Translator keys, DPAPI-encrypted too |
| `asr_api_key` / `ali_asr_key` | — | Cloud recognition keys (OpenAI-compatible / Alibaba Cloud), DPAPI-encrypted too |
| `translate_proxy_enabled` | `false` | Send remote translation requests through a local proxy |
| `translate_proxy_port` | `7897` | Local HTTP proxy port |
| `osc_listen_port` | `9001` | Receive port for mute sync |
| `concurrency` | `2` | Translation workers; 2 halves the lag when the endpoint is slow |
| `batch_sentences` | `2` | Max sentences per chatbox message |
| `merge_below_chars` | `50` | If the previous message is shorter than this, append to it |
| `min_interval_s` | `1.5` | Minimum dwell per chatbox message (too small = messages overwrite each other) |
| `timeout_s` | `12` | Total time limit per translated sentence (seconds) |
| `translate_enabled` | `true` | Off = what you say is sent as recognized, untranslated (speaker channel and screen translation are unaffected) |
| `show_source` | `true` | Append "(original)" after the translation |
| `pinyin_enabled` | `false` | Pinyin for Chinese translations in the bubble |
| `check_updates` | `true` | Automatic update check |
| `update_home` | empty | `none` turns the update relay off |
| `osc_enabled` | `true` | Off = translate only, no chatbox output |
| `clipboard_enabled` | `false` | Also write to the system clipboard |
| `clipboard_mode` | `translation` | Clipboard content: `translation` / `source` / `both` |
| `clipboard_auto_paste` | `false` | Auto Ctrl+V into the focused window |
| `dictation_paste` | `false` | Paste what you say into the current window as you speak |
| `dictation_same_window` | `false` | While voice typing, if you switch windows mid-sentence, paste the rest only after you switch back (waits up to 1 minute) |
| `dictation_autostop` | `false` | While voice typing, stop recording after a long time without new words |
| `dictation_autostop_s` | `30` | How long without new words before it stops (seconds, 1–1000) |
| `dictation_x` / `dictation_y` | `-1` | Position of the overlay while pasting as you speak; `-1` = bottom centre of the main screen |
| `clipboard_paste_when` | `session` | `session` (once per session) / `each` (every line) |
| `clipboard_paste_delay_ms` | `250` | Delay before pasting |
| `overlay_size` | `medium` | Overlay size: `small` / `medium` / `large` |
| `overlay_theme` | `auto` | Overlay theme: `auto` / `dark` / `light` |
| `overlay_opacity` | `0.92` | Overlay opacity |

### Using your own endpoint

On the Translation service page, switch the engine to **OpenAI-compatible endpoint**, choose
a provider and enter your key: DeepSeek, Qwen (Beijing / Singapore), SiliconFlow, Zhipu, Gemini,
OpenAI, OpenRouter, Groq, or Ollama and LM Studio on this PC. Each provider's address, model and
key are remembered separately. "Get model list" shows what the provider offers. "Test connection"
translates one real sentence and tells you whether the key, the balance or the model name is wrong.
Models that think before translating are slow: thinking is turned off where possible, and the test
warns you where it is not.

For any other endpoint choose "Other" and fill in `base_url` / `model` / `api_key`:

| Endpoint | base_url | model |
|---|---|---|
| Local OpenAI-compatible gateway | `http://127.0.0.1:8787/v1` | whatever the gateway serves |

### DeepL, Google and Microsoft Translator

Choose "DeepL", "Google Translate" or "Microsoft Translator (official API)" in the engine list, enter your own API key and click
"Test connection".

- DeepL: both Free and Pro keys work (Free keys end in `:fx` and use the Free host
  automatically); the test shows the characters used this period.
- Google: an API key from a Google Cloud project with the Cloud Translation API enabled; billed
  at Google's prices.
- Microsoft: the key of an Azure Translator resource. "Region" is the location of the resource
  (for example `eastasia`); leave it empty for a global resource.

### Matching your bubble language to whoever is talking

Off by default; turn it on in the "Languages" card of the Translation service page. It needs the speaker channel. When
people talk Japanese your bubble goes out in Japanese, when they talk English it switches to English, and the overlay bar
says so. It switches only when at least 4 of the last 5 foreign sentences are in the same language; people speaking your
own language don't count. A target language you pick yourself stays until the others change language or you change rooms.

### Using the last few sentences as context

Off by default; turn it on on the Translation service page. Up to 3 sentences said on the same channel within the past minute are shown to the model together with
their translations, so "it", "that one" and the subjects Japanese tends to drop come out right more often. It only
applies to language-model engines: the default engine, the local model and OpenAI-compatible endpoints. Pay-per-use
services charge slightly more input.

### Keyless backup engines

The engine list also has Microsoft Edge, Volcengine, Google web and Bing web, none of which
needs a key. They are not officially offered APIs: no guarantees, they may rate-limit or stop
working at any time, and hotwords, context and output styles do not apply. Bing has to load a web
page first to get a token, so it is slower. Volcengine fails at random now and then and is
retried on the spot; it does not support some less common languages.

With the default engine, "Switch to a backup engine when the default one fails" is on: after two
failures in a row the engines above are tried in that order, the default is retried after 3 minutes,
and the status bar tells you on each switch. Turn it off if you do not want your text sent to these
companies.

### Translation proxy

Set the port on the General & about page (Clash commonly uses `7897`), then turn on "Send translation
requests through a local proxy port" on the Translation service page. Remote translation endpoints, DeepL, Google and Microsoft included, then
go through `http://127.0.0.1:<port>`; local and LAN addresses still connect directly. When off,
the system proxy applies. Online recognition (Edge and cloud) and the Interpreter's online engines have their own switches. Model downloads and
updates are not affected.

## Command line

There is a plain CLI in addition to the GUI (the packaged exe supports it too, from
cmd/PowerShell):

```powershell
lcsay --list-devices                     # list microphones
lcsay --fetch-model                      # download the ASR model (resumable)
lcsay --self-test                        # self-check: deps / model / endpoint / devices
lcsay --text "今天天气不错" --target en    # translate a piece of text
lcsay --wav test.wav --target ja --json  # translate a 16-bit PCM WAV
```

## Build and release

```powershell
# 1) build the exe (PyInstaller one-dir, no model; releases need Python >= 3.13.16)
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1

# 2) package a release: zip + one-step installer script (optionally a Setup.exe)
powershell -ExecutionPolicy Bypass -File scripts\build_release.ps1 -Version 1.2.0
```

Artifacts land in `dist\`:

```
dist\LCSAY\                      # runnable folder (LCSAY.exe + _internal)
dist\LCSAY-1.2.0-win64.zip       # portable (includes install.bat)
dist\LCSAY-1.2.0-win64-Setup.exe # compiled from installer\LCSAY.iss with Inno Setup 6
```

Pushing a `v*` tag makes GitHub Actions build and publish a Release; signing and details are
in [RELEASE.md](RELEASE.md).
