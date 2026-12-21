# Pitchline

A singing-practice app for the Mac, built around songs you already know and like. Pick a song and
Pitchline separates the singer from the music, maps the original melody note by note and times the
lyrics word by word. Then it listens while you sing and shows, live, how close you are to each note.
After every take you get a score, coaching notes and a plan for what to practise next.

Everything runs on your Mac. Your voice and recordings never leave it. There's also an experimental
[Windows version](#windows-experimental) that runs in your browser.

![Practice screen: your pitch line over the song's melody, with a live tuner and lyrics](docs/practice-screen.png)

## What it does

- **Prepares any song.** It separates the vocals with Mel-Band RoFormer (with Demucs as a
  fallback), traces the reference melody with RMVPE and CREPE, and detects the key and tempo.
  Lyrics come from LRCLIB and are timed word by word.
- **Follows your voice live.** You see your pitch drawn against the melody, with a tuner, synced
  lyrics, key and speed changes, a guide vocal and three display modes: Full, Notes only and Blind.
  You can hear yourself through your mic's jack or through the Mac's headphone jack, which adds
  only a few milliseconds of delay.
- **Scores every take.** Scores cover pitch, timing, steadiness, how much of the melody you covered
  and expression. You also get line-by-line results, a precise re-measure of your pitch, "Hear it
  in tune", places where you keep singing a different note from the original, and your progress
  over time.
- **Coaches you.** The Profile page shows your level, strengths, held notes, jumps and high notes,
  with a key ladder for each song. The Coach page has researched drills, a 5-minute Skill check,
  your weak spots on a spaced schedule and a singing-minutes tracker. **Today's session** walks you
  through a full routine.

## Requirements

- A Mac with Apple Silicon running macOS 26 (Tahoe) or later. It was built and tested on an M5 Pro.
  Older macOS versions may run it, but the speech-recognition and monitoring helpers need macOS 26.
- **Python 3.13 or newer**, tested with 3.14: `brew install python@3.14`
- **Node.js** to build the desktop app, tested with Node 26: `brew install node`
- **Xcode Command Line Tools** to build the two small Swift helpers: `xcode-select --install`
- **FFmpeg** to read MP3, M4A and other formats: `brew install ffmpeg`
- About **6 GB of free disk space**: 1.2 GB for the audio engine, about 4 GB of models, plus room
  for your songs.
- Headphones. The mic should hear only you, not the music.

## Run it

Get the code:

```bash
git clone https://github.com/rqcer/pitchline.git
cd pitchline
```

### Option 1: build the Mac app (recommended)

```bash
bash desktop/scripts/package.sh
open desktop/dist/Pitchline-darwin-arm64/Pitchline.app
```

`package.sh` does four things:
- installs Electron with npm the first time;
- builds the Swift helpers into `backend/bin`;
- packages the app;
- signs it locally, so macOS remembers its microphone permission.

To update the app later, quit Pitchline with **⌘Q**, pull the new code and run `package.sh` again.

The first launch sets up the audio engine:

1. It finds Python on your Mac.
2. It creates a private Python environment in `~/Library/Application Support/Pitchline/python`
   and installs the packages from `backend/requirements.txt`. This takes about 1.2 GB and a few
   minutes.
3. It starts the engine. Later launches take a few seconds, and quitting the app also stops the
   engine.

macOS asks for microphone access the first time you sing.

### Option 2: run it in your browser

```bash
./run.sh
```

The first run creates a Python environment in `.venv` inside the project folder, which takes a few
minutes. It then starts the engine at <http://127.0.0.1:8765> and opens your browser. To use a
particular Python, start it with `PYTHON=/path/to/python3 ./run.sh`.

The browser version uses the same library, settings and history as the desktop app, so run one or
the other, not both. The Swift helpers for lyric timing and live monitoring are built by
`package.sh`, so run that once even if you only use the browser.

### Your first song

The first song you prepare downloads the models Pitchline needs into
`~/Library/Application Support/Pitchline/data/models`. This happens once and totals about 4 GB:

- vocal separation (Mel-Band RoFormer, 0.9 GB);
- the melody tracker (RMVPE, 0.2 GB);
- Whisper, which hears the sung words (1.6 GB);
- a word aligner (MMS, 1.3 GB).

Preparing a song takes a few minutes, and the song's card shows the progress.

## Windows (experimental)

Pitchline runs on Windows in your browser. It hasn't been tested on a Windows PC yet, so expect rough
edges.

**You need:**
- Windows 10 or 11, 64-bit.
- **Python 3.13 or newer** from <https://www.python.org/downloads/windows/>. The installer's defaults
  are fine. They include the `py` launcher that `run.cmd` uses.
- **FFmpeg**, to read MP3 and M4A files: `winget install Gyan.FFmpeg`
- **Git**, to get the code: `winget install Git.Git`. You can also download the code as a ZIP from
  GitHub.
- About 8 GB of free disk space.
- Optionally, an **NVIDIA graphics card**, which makes preparing songs much faster. Keep its driver up
  to date, because the launcher installs PyTorch's CUDA 13.2 build for it.

**Run it:** double-click **`run.cmd`** in the project folder, or run `py run.py` in a terminal. The
first run creates a Python environment in `.venv` and installs the audio engine. That takes a few
minutes, or longer with an NVIDIA card, because its PyTorch build is about 3 GB. Then your browser
opens Pitchline. To stop it, close the black window or press Ctrl+C in it.

**Options** go after the command, for example `run.cmd --cpu`:
- `--cpu` skips the NVIDIA build;
- `--reinstall` sets the environment up again from scratch;
- `--port 8790` uses another port;
- `--dry-run` shows what would happen without changing anything.

To use another CUDA build of PyTorch, set `PITCHLINE_TORCH_INDEX` to its index URL.

**What's different on Windows:**
- There's no desktop app. Pitchline runs in Chrome or Edge.
- Lyrics are timed by Whisper and the word aligner, because Apple's on-device speech recognition is
  Mac-only.
- You hear yourself through your mic's own headphone jack. The low-latency "Mac's jack" monitor is
  Mac-only.
- YouTube import isn't supported.
- Without an NVIDIA card, the engine runs on the processor, so preparing a song takes much longer.
- Your library and settings live in `%LOCALAPPDATA%\Pitchline\data`.

## Connect Spotify (optional, about 2 minutes)

Spotify supplies your song list only. Its rules require **Spotify Premium** on the developer account
for personal apps.

1. Go to <https://developer.spotify.com/dashboard>, log in and click **Create app**. Any name and
   description work.
2. Under **Redirect URIs**, paste `http://127.0.0.1:8765/callback` and click **Add**. Pitchline's
   Settings page shows this address with a Copy button. If the form asks which APIs you'll use,
   tick **Web API**. Agree to the terms and click **Save**.
3. Copy the **Client ID** from your new app's page into **Pitchline → Settings → Spotify** and click
   **Save**. Don't copy the Client Secret. Then click **Connect Spotify** and approve in your
   browser.

No secret key is needed, because Pitchline uses Spotify's PKCE login for local apps. Spotify asks
you to sign in again every 6 months, and Pitchline shows a **Connect Spotify** button when that
happens.

**If something goes wrong:**
- *Invalid redirect URI*: the redirect URI wasn't saved exactly as above. Check it in your app's
  settings on the Spotify dashboard.
- *Invalid client*: the Client ID was mistyped. Copy it again.
- *Spotify denied access (403)*: the account that created the Spotify app needs Premium. Any other
  account you sign in with must be added under **User Management**.

## Add songs

- **Your own files:** drag audio files onto the window, or click **Add songs** (**⌘O**). The files
  stay where they are.
- **Your Spotify likes:** open **Library → Liked on Spotify**. Pitchline matches your liked songs to
  audio files in your Music folder, and macOS may ask whether it can read that folder. Click
  **Prepare** or **Prepare all**. To prepare matches automatically, turn on **Settings → Music folders
  → Prepare liked songs automatically**.
- **YouTube:** in **Library**, click **YouTube** to import a public recording by link or by search.
  Use recordings you have permission to download. This needs FFmpeg and yt-dlp; see
  [For developers](#for-developers).

Apple Music subscription downloads are copy-protected and can't be used. iTunes Store purchases can.

## Practise

| Key | Does |
|---|---|
| **Space** | play / pause |
| **← / →** | back / forward 5 seconds |
| **L** | loop the current line (each pass gets its own score) |
| **Esc** | stop looping |
| **R** | restart |
| **F** | finish and see your score |
| **B** | switch the display: Full, Notes only, Blind |
| **T** | fix the lyric timing |
| drag on the song strip | loop any section |

- **Pitch lanes:** grey bars are the notes, and the thin wavy line is how the original singer sang
  them. Your voice is the thick line:
  - **green**: spot on, within 25 cents;
  - **lime**: close;
  - **amber**: off;
  - **red**: way off.
- **Key:** use **−/+** to move the song into your range. Do the vocal range test once (**Settings → Your
  voice**) and each song suggests a key that fits you. Singing an octave lower or higher than the
  original is fine.
- **Speed:** slow a song to 90, 80 or 70% to learn fast passages. The pitch stays the same.
- **Guide vocal:** blend in the original singer at any volume.
- **Hearing yourself:** the Microphone card offers **Mic's jack** (for mics with their own headphone
  jack) or **Mac's jack** (a native low-latency monitor).
- If you use Bluetooth headphones, run **Settings → Calibrate latency** once, so timing scores stay
  fair.

### How you're scored

| Score | Weight | What it measures |
|---|---|---|
| **Pitch** | 45% | Distance from each note's target, after smoothing out vibrato. Full credit within 25 cents, none past 100. |
| **Timing** | 15% | How close your phrase entrances are to the original's. |
| **Steadiness** | 15% | Drift and wobble on long notes. |
| **Melody covered** | 15% | How much of the sung melody you actually sang. |
| **Expression** | 10% | Whether your loud and soft lines follow the original's, and vibrato where the singer uses it. |

## Your data

Your library, takes and settings live in `~/Library/Application Support/Pitchline`, or
`%LOCALAPPDATA%\Pitchline` on Windows. In the Mac app, choose **File → Show Data Folder** to open the
folder, or **File → Show Logs** to see the logs.

Pitchline goes online only for these things:
- downloading the models, once;
- looking up lyrics on LRCLIB;
- talking to Spotify, if you connect it;
- searching and downloading from YouTube, if you use that.

Microphone audio and take recordings stay on your Mac.

## For developers

```
run.sh               start the browser version on a Mac
run.cmd, run.py      start it on Windows (run.py also works on a Mac or Linux)
backend/pitchline/   the audio engine: Python, FastAPI on 127.0.0.1:8765
  pipeline.py        decode → separate → melody → lyrics and word timing → notes → key and tempo
  separation.py      Mel-Band RoFormer (roformer.py), with Demucs as a fallback
  pitch.py rmvpe.py notes.py           the reference melody and its notes
  lyrics.py align.py whisper_asr.py wordsync.py lyricfix.py   lyrics, timed word by word
  voice.py           the precise re-measure of your pitch after each take
  profile.py habits.py heldnotes.py jumps.py highnotes.py spots.py voiceload.py
                     the Profile, Coach and results features
  besttake.py selftune.py render.py    your best version, "hear it in tune", key and speed renders
  server.py          the REST API and web UI; spotify.py, library.py, youtube.py, monitor.py
backend/native/      Swift helpers: on-device speech recognition and the low-latency monitor
web/                 the UI: plain ES modules, no build step
  js/views/          one file per page
  js/audio/          live pitch tracking (YIN in an AudioWorklet) and playback
  js/scoring.js      scoring and coaching (pure functions)
desktop/             Electron shell: first-run setup, engine lifecycle, microphone permission
tests/               Node and Python tests
scripts/             synthetic test songs and accuracy benchmarks
```

Run the tests. The Python tests need the engine's environment: `.venv` from `run.sh`, or the
app's environment in `~/Library/Application Support/Pitchline/python`.

```bash
for t in tests/*.test.mjs; do node "$t" >/dev/null || echo "FAILED: $t"; done
for t in tests/*_test.py tests/library_scan.py; do PYTHONPATH=backend .venv/bin/python "$t" >/dev/null || echo "FAILED: $t"; done
```

`tests/separation_test.py` runs the real separation model, so it takes a while.

To develop with a synthetic test song and simulated singers instead of real music, run:

```bash
.venv/bin/python scripts/make_test_song.py .devdata/testsong
bash scripts/dev-server.sh
```

Then open `http://127.0.0.1:8765/?sim=/dev-files/take_flat_high.wav#/sing/<song-id>`. A simulated
singer stands in for the microphone, and this test data stays in `.devdata/`.

**yt-dlp** isn't included in this repository. The YouTube import looks for it in three places, in
this order:
1. `PITCHLINE_YTDLP`, if you set it to the executable's path;
2. `backend/bin/yt-dlp`. Running `bash desktop/scripts/bundle-ytdlp.sh <path to yt-dlp_macos>`
   checks the official 2026.12.12 macOS build against its SHA-256 and puts it there for
   `package.sh`;
3. `yt-dlp` on your PATH.

## Third-party code and models

- `backend/pitchline/roformer.py` adapts ZFTurbo's
  [Music-Source-Separation-Training](https://github.com/ZFTurbo/Music-Source-Separation-Training)
  (MIT License, © 2024 Roman Solovyev). That project builds on Phil Wang's
  [BS-RoFormer](https://github.com/lucidrains/BS-RoFormer) (MIT License).
- Models are downloaded on first use and aren't part of this repository:
  - the Mel-Band RoFormer vocal model by KimberleyJSN;
  - optional Karaoke and BS-RoFormer models from the UVR model repository;
  - RMVPE, from the RVC project;
  - Whisper large-v3-turbo (OpenAI, MIT);
  - the MMS forced aligner (Meta, CC-BY-NC 4.0, non-commercial use only);
  - CREPE, through torchcrepe;
  - Demucs (Meta), as a fallback.

  Each model has its own license, so check it before any use beyond personal practice.
- Lyrics come from [LRCLIB](https://lrclib.net).
