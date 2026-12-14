# Babel

**Dictation for the Mac that stays on the Mac.** Hold a key, talk, let go: Babel types what
you said wherever your cursor is: in Slack, Mail, your editor, a browser, anywhere.

The speech model runs on your Mac's own chip. No account, no subscription, no audio sent
anywhere. Every dictation goes into a history you can search, browse by day and export.

- **Speech model:** Cohere Transcribe 2 Nano (14 languages) by default, Underdog Bark 3.0 as
  an alternative.
- **Fast engine:** on macOS 26, Transcribe 2 Nano runs on hand-written Metal kernels
  ([cohere-metal](https://github.com/BradleyFarquharson/cohere-metal)): the same text,
  several times faster than PyTorch, with less memory. Older macOS uses PyTorch.
- **Needs:** a Mac with Apple silicon (M1 or newer), macOS 13 or later, and a few GB of disk
  for the speech engine.

## What it does

**Dictation**
- **Hold to talk.** Hold fn (or any key or combination you pick), speak, let go. There's no
  time limit. A small "Listening…" pill shows at the top of the screen while you talk.
- **Hands-free.** Double-tap the shortcut and talk without holding anything; tap it again
  to finish. **Esc** cancels any recording, and nothing is typed.
- **Types where you are.** Text goes into the field you're in. If there's no text field, a
  toast shows the transcript with a Copy button. **⌃⌥V** types your last dictation again.
- **Nothing you say is lost.** A dictation is written to disk while you speak. If the
  microphone or the speech model gets stuck, or Babel quits, the recording goes into your
  history and is transcribed as soon as Babel can; until then it has a Transcribe button.
- **Spoken line breaks.** Say "new line" or "new paragraph" (also "neue Zeile" and
  "neuer Absatz"). They're typed as Shift+Return, so chat apps don't send the message.

**Your words**
- **Dictionary.** Names and terms Babel gets wrong: what it hears, and how you write it.
  Correct a dictation in your history and Babel offers to remember the word.
- **Snippets.** Say "my address" and Babel types your address: a link, a sign-off, anything.

**Meetings**
- **Transcribe your calls.** When Zoom, Teams, FaceTime, Meet or another call app starts using
  the microphone, Babel asks whether to transcribe the call (turn that off in Settings ›
  Meetings; then start it with ● Meeting). It records your microphone and the call's own sound,
  so the transcript says what *you* said and what the *others* said, live.
- **Who said what.** After the call a speaker model tells the other people apart ("Speaker 1",
  "Speaker 2"…); click a name to rename it. The meeting is in your history and calendar like
  any dictation: searchable, exportable, and you can play it back.
- Needs macOS 14.2 or later. Tell people before you transcribe a call: in many places
  (Germany, for one) recording a conversation needs everyone's consent.

**History and calendar**
- **Search everything you ever said.** Typos still match ("dentsit" finds "dentist"), and
  you can use `"exact phrases"`, `-word` to leave words out, and `app:slack`.
- **A calendar of your dictations.** Days you dictated are green. Click a day to read it,
  ← and → to step through the days, T for today. Month and year views.
- **Stats** for the month or year: words, minutes spoken, time saved compared with
  typing, your longest streak, speaking speed, and the apps you dictate into most.
- **Fix and reuse.** Edit or delete a dictation, play the recording back, or transcribe it
  again in another language. Copy a whole day, or export a day, a month or everything as
  Markdown.
- **Transcribe a file.** Babel › Transcribe a File… (⌘O) puts the text of an audio file
  into your history.

## Install

Paste this into Terminal. It downloads the newest release and installs it; the first run
also downloads the speech engine (about 2.2 GB, 5-15 minutes).

```bash
curl -fL -o ~/Downloads/Babel.zip https://github.com/smolwizard/babel/releases/latest/download/Babel.zip && ditto -xk ~/Downloads/Babel.zip ~/Downloads && bash ~/Downloads/Babel/install.sh
```

Releases are built and signed by GitHub Actions from this repository
(`.github/workflows/release.yml`). Babel installs an update only if it's signed with the key
it already has (`app/release-key.pub`) and the download matches the signed checksum.

**Or from a clone**, to follow the code (Babel then updates from that folder with git):

```bash
git clone https://github.com/smolwizard/babel.git ~/Developer/babel   # keep this folder
cd ~/Developer/babel && bash install.sh
```

Then:
1. Allow the **Microphone** when macOS asks.
2. Turn on **Babel** under System Settings › Privacy & Security › **Accessibility**, so it
   can hear your shortcut and type for you. The Babel window shows a step for this until
   it's done.
3. Hold **fn**, talk, let go.

If macOS asks to install Apple's Command Line Tools, click Install: the installer waits for
them and carries on. You can run `install.sh` again at any time. It keeps your history,
settings, the speech engine and the permissions.

## Using it

| | |
| --- | --- |
| Hold **fn** | Dictate while you hold it |
| Double-tap **fn** | Hands-free: talk, then tap fn again to finish |
| **Esc** while recording | Cancel. Nothing is typed or saved |
| **⌃⌥V** | Type your last dictation again |
| Click the menu bar icon | Your recent dictations, search, Settings |
| Menu › **Open window** | The calendar, your stats and every day's dictations |
| **⌘F** in the window | Search; **←** **→** step through days, **T** jumps to today |

Everything else is in **Settings**: the shortcut (pick a preset or record your own key or
combination), the language you speak, where text goes (typed, pasted or only shown), your
Dictionary and Snippets, the microphone, turning other sound down while you dictate, how
long recordings are kept, sounds, the Dock icon and opening at login.

## Your data

Everything stays on your Mac, in `~/.babel`:

- `history.jsonl`: your dictations (text, time, app). Edit, delete or clear them in Babel.
- `audio/`: recordings, kept 14 days by default so you can play them back or transcribe
  them again. Change it under Settings › Recordings, from "Don't keep them" to "Until I
  delete them".
- `config.json`: your settings. `babel.log` is the log, for when something goes wrong.
- `model-metal/`: Transcribe 2 Nano prepared for the fast engine (about 1 GB, made once on
  your Mac from the model you already have; `model-metal.log` says how that went).
- `meetings/`: a meeting while it's being transcribed (saved to your history if Babel stops
  mid-call). `model-speakers/`: the speaker model, downloaded on your first meeting.

Babel only goes online to download the speech engine once (the speaker model and its parts
on your first meeting) and to check for updates. Your audio and text never leave the Mac. Updates and reinstalls keep all of it; `uninstall.sh`
removes Babel and everything in `~/.babel`.

## Updates

Babel checks every few hours: a release install checks the GitHub releases, a clone checks
its git branch. When there's a new version you get a small toast and a
banner in the menu bar window: click **Install**, and Babel updates and restarts in a few
seconds. You can also check by hand (Babel › Check for Updates…, or Settings › Updates ›
Check now), or from Terminal: `bash ~/.babel/app/update.sh`.

Most updates only change `app/babel.py` and install in place. If one also changes the app
itself (`app/launcher.m`, the icon, the Info.plist in `install.sh`) or the speech engine
(`app/setup.sh`), Babel opens Terminal with the installer instead. A new app means turning
Accessibility on again; a new speech engine is downloaded again (about 2.2 GB).

**Trying a branch:** Babel follows whatever branch the clone is on.

```bash
cd ~/Developer/babel
git fetch && git switch some-branch && bash install.sh   # try it
git switch main && bash install.sh                       # back to main
```

Settings › Updates and the About line show the build, e.g. `3.5 (a1b2c3d on some-branch)`.

## Troubleshooting

- **Nothing gets typed:** check that Babel is on under Privacy & Security › Accessibility.
  After a reinstall that rebuilt the app, turn it off and on again.
- **The speech engine is broken or stuck:** Settings › Your data › Repair Babel…, or
  `bash install.sh --repair` in the clone (downloads the engine again).
- **Anything else:** Settings › Your data › Open log.
- **Uninstall:** `bash uninstall.sh` in the clone (this deletes your history too).

## How it's built

| Path | What it is |
| --- | --- |
| `install.sh` | Installer and updater entry point. Builds the app shell only when it changes, copies the code to `~/.babel/app`, sets up the speech engine on first run or when `setup.sh` changes. `--status` shows what a run would do, `--repair` downloads the engine again, `--code-only` is what in-app updates use. |
| `app/launcher.m` | The real executable of `Babel.app` (Objective-C). Loads the private Python and runs `~/.babel/app/babel.py`, or shows the first-run setup window. |
| `app/babel.py` | The whole app: hotkey, recording, transcription, typing, menu bar UI (HTML in WebKit), settings, updater. |
| `app/setup.sh` | Downloads uv, Python 3.11, PyTorch and friends, and the model into `~/.babel`. |
| `app/metal/` | The fast engine: `babel-metal`, a small Swift program on [cohere-metal](https://github.com/BradleyFarquharson/cohere-metal) (MIT, pinned in `REVISION`), which keeps the model on the GPU and answers Babel over a pipe. GitHub Actions builds it on a Mac for each release (`.github/workflows/metal-engine.yml`); a clone without it uses PyTorch. `export.py` (cohere-metal's, unchanged) prepares the model for it. Off under Settings › Advanced › Fast engine. |
| `app/update.sh` | Updates from the git checkout in `~/.babel/app/source-dir` (your Mac) or from a signed release feed (`~/.babel/app/feed.conf`), then runs `install.sh --code-only`. `--check` only looks. |
| `uninstall.sh` | Removes Babel and all its data. |
| `app/release-key.pub` | The public key Babel uses to check signed releases before it installs them. |
| `tests/` | Checks that run on Linux too: `static_checks.sh`, `updater_py_test.py`, `recovery_test.py` (the speech engine restarts itself when it hangs or breaks), `updater_test.sh` (git updates against a fake GitHub), `features_test.py` (hands-free, Esc, retry, the Dictionary and Snippets, the history store, kept recordings), `history_lib_test.js` (search, stats and the calendar maths, with a speed test on 100,000 dictations), `popover_smoke_test.js` (runs the menu bar window and the calendar window against a fake page), `metal_engine_test.py` (Babel's side of the fast engine against a stand-in `babel-metal`: falling back on PyTorch, preparing its model, switching over). |

The code lives outside the app bundle (in `~/.babel/app`) on purpose: the bundle's
signature stays the same, so macOS keeps Babel's Microphone and Accessibility permissions
across updates.

Data in `~/.babel`: `history.jsonl`, `config.json`, `audio/` (kept recordings), `babel.log`,
`model/`, `runtime/`, and `app/BUILD` (which commit is installed).

## Development

The app itself only runs on a Mac (it needs macOS, PyObjC and the model), but these checks
run anywhere, Linux included:

```bash
bash tests/static_checks.sh
python3 -I tests/updater_py_test.py
python3 -I tests/recovery_test.py
python3 -I tests/features_test.py
node tests/history_lib_test.js
node tests/popover_smoke_test.js
bash tests/updater_test.sh
```

## License

MIT. See [LICENSE](LICENSE).
