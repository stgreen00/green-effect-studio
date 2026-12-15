# Green Effect Studio — notes for Claude

Mac app for Stephen Green's solo video podcast, *The Green Effect* (Finance • Life • Business). It replaces Riverside: drop a recording on the desktop app and it produces a cleaned-up episode with captions, an MP3, an SRT, 5–10 vertical shorts and show notes. Everything runs on Stephen's Mac (Apple chip). Claude is used only to pick shorts and write show notes, through his Claude Code login on the Max plan, which keeps it free.

The owner is not a developer. He doesn't use Terminal and prefers short, point-form answers with clear steps.

## How changes reach his Mac
- **Pushing to `main` is a release.** `update.sh` runs each time he drops a video. It compares `VERSION` on GitHub with his local copy and, if they differ, downloads `main` and installs it. Test before pushing to `main`. Use a branch for anything risky and tell him how to try it.
- **Bump `VERSION`** (for example 1.2.0 → 1.2.1) on every change that should reach him. Without a bump, nothing updates.
- The updater replaces app files but never touches: `config.json` (his settings), `.venv`, `.python`, `bin/`, `logs/` or `.env`.
- New settings go in `config.default.json`. `studio.py` deep-merges his `config.json` over the defaults, so new keys get default values automatically. Never rename or remove a key without handling old configs.
- Retired keys, ignored on purpose because old configs still hold the old defaults: `shorts.count_max` (replaced by `shorts_cap` + `minutes_per_short`) and `episode.max_height` (replaced by `captioned_max_height`). To change a default that users' old `config.json` files already contain, introduce a new key instead.
- If `requirements.txt` changes, the updater runs `uv pip install -r requirements.txt`.
- If `droplet.applescript` changes, the updater rebuilds the app via `make_app.sh`. Since 1.7.1 that file is a fixed launcher: **don't change it**. Change `launcher.applescript` instead (read fresh on every launch).

## Hard rules
- **macOS ships bash 3.2.** No bash 4+ features: no associative arrays, `${var,,}`, `mapfile` or `&>>`. Always write `${var}` when a variable is followed by non-ASCII text (`"${tool}…"`). `$tool…` broke the installer once.
- **No Homebrew, no sudo and no typed Terminal commands for him.** ffmpeg and ffprobe are static Apple-chip builds in `~/GreenEffectStudio/bin`, downloaded by the installer from ffmpeg.martin-riedl.de. Python is a private uv-managed copy in `.venv`.
- **The repo is public.** Never commit keys, tokens, client data, videos or his personal `config.json`.
- Commit author: `Green Effect Studio <noreply@anthropic.com>`. Don't put his personal details in commits.

## Layout
| File | Role |
|---|---|
| `studio.py` | The pipeline: audio cleanup (arnndn + EQ + two-pass loudnorm to −16 LUFS) → mlx-whisper (or faster-whisper off-Mac) word timestamps → Claude plan (shorts, titles, chapters, corrections) → captioned episode + MP3 + SRT → face-tracked 9:16 shorts (YuNet) with pause trimming, hook and karaoke captions (ASS via libass). Caches steps in `<episode folder>/.work` (`<video> - Studio/.work` before 1.9). |
| `config.default.json` | Brand settings and defaults: lime `#a2e743`, yellow `#fdfd4f`, Anton and Montserrat, CTA "Text or call 519-500-1789". |
| `Install.command` | Double-click installer: copies the app to `~/GreenEffectStudio`, downloads ffmpeg and uv, sets up Python, downloads the whisper model, builds the desktop app, checks Claude. |
| `run.sh` | Run by the desktop app in the background: queue the videos, open the progress window, auto-update, then process each video, with notifications and an error dialog. |
| `progress.py` / `progress.html` | Progress window (1.5.0): stdlib web server on 127.0.0.1:8765 (next free port up to 8775, saved in `logs/status/server.port`). `studio.py` writes `logs/status/<id>.json` (`Status` class, `GES_STATUS`); the page polls `/api/runs`. Buttons: open folder/log, Try again. Stops itself after 45 idle minutes. |
| `lab.html` | Sound lab tab (1.7.0): live sliders over two tracks of one minute, saves his sound. See 1.7.0. AI toggle + third track since 1.8.0. |
| `library.py` | Episode library (1.9.0): one folder per episode, registry, one-time move of 1.8 folders, Trash. Stdlib only. See 1.9.0. |
| `episodes.html` | Episodes tab (1.9.0): year/month groups, keep, multi-select, Clean up, Delete, Remake. |
| `ai_sound.py` | AI cleanup (1.8.0): Sidon speech restoration (noise + room echo), installs torch/transformers on first use. See 1.8.0. |
| `update.sh` | Self-updater (see above). |
| `make_app.sh` / `droplet.applescript` | The app, in the Applications folder since 1.7.1 (never the Desktop). `droplet.applescript` is a fixed launcher that runs `launcher.applescript` with `run script`. See 1.7.1. |
| `launcher.applescript` | What the app does: the Show progress / Pick a video dialog, then `run.sh`. Plain ASCII. Updated like any other file. |
| `assets/` | Logo, OFL fonts, RNNoise model `sh.rnnn`, YuNet face model. |

## 1.4.0 (27 Nov 2026): clean shorts, transcripts, WorkDrive, crisp audio option
- **Shorts are clean by default** (`shorts.style: "clean"`): no burned-in captions or hook. Stephen adds text in his own tools so posts suit each platform. `"captioned"` restores the 1.3 look. (A motion overlay layer was built and dropped the same day: "not my style".)
- **One transcript per short**: `Shorts/NN - Title.txt` plus `Shorts/All shorts - transcripts.txt`. He pastes these into his social media generator (a Claude Cowork project), the way he used Riverside transcripts.
- **WorkDrive delivery**: `deliver()` copies shorts + transcripts through TrueSync into `<Videos To Be Posted - Shared With Amanda>/Green Effect - Shorts to review/<episode>/`, files named `GE - …` (the TFC Video Library's brand trigger files `GE -` under Green Effect). Searches `~/Library/CloudStorage/*WorkDrive*` and `~/Zoho WorkDrive*` to depth 4; `deliver.workdrive_folder` overrides. Never `Used - Post Amanda`. Nothing posts.
- **Audio**: `audio.profile` = `classic` (1.3 chain, default) or `crisp` (afftdn + full arnndn + gentle expander + warmth/presence/air EQ + de-ess + tighter compression + limiter; noise floor about -62 dB vs -44 dB on his test file). Switch the default only after he picks it by ear: change it with a NEW default, since his config.json may hold `profile`.
- **1.4.1 (27 Nov 2026): `crisp` is the default.** Stephen picked it by ear (A/B: as uploaded / classic / crisp). His config.json came from the 1.3 installer and has no `profile`, so the new default reaches him. `classic` stays available.
- A stronger AI cleaner (DeepFilterNet) would need a third-party binary or torch on his Mac: ask him before adding either.

## 1.5.0 (14 Dec 2026): progress window, ffmpeg fix
- **Bug fixed:** his first real run failed at Transcribe with `FileNotFoundError: 'ffmpeg'`. mlx-whisper's `load_audio` shells out to plain `ffmpeg`, which isn't on PATH on his Mac (ours is in `bin/`). Now `transcribe()` passes a float32 numpy array (mlx-whisper never calls ffmpeg then), `studio.py` prepends the `GES_FFMPEG` folder to PATH, and `run.sh` puts `$DEST/bin` first on PATH.
- **Progress window:** opens in his browser when he drops a video. Shows overall %, time left, the 5 steps with live bars, the error and log tail on failure, a queue, and history. Double-clicking the app now asks "Show progress" or "Pick a video…".
- `ff()` takes `total=` (seconds of output) + `span=` and reads `-progress pipe:1`. Transcription progress hooks mlx-whisper's own tqdm bar (`_watch_mlx_progress`, cosmetic, skipped if its layout changes).
- `run.sh` keeps the queue ids in `GES_IDS` across the post-update restart. The first 1.5.0 run starts from the old 1.4.1 `run.sh`, which execs the new one with `GES_UPDATED=1`.

## 1.6.0 (14 Dec 2026): sound test, natural/light profiles, frameless logo
- Stephen: the first real episode (QuickTime, 720p, home room) "sounds like I'm in a tunnel". Not fixed by guessing: he picks by ear.
- **Sound test:** `studio.py VIDEO --sound-test` (or **Test sound options** in the progress window, which spawns `run.sh` with `GES_STUDIO_ARGS=--sound-test`) writes `<video> - Studio/Sound test/` with the same 40 s (from 35% in) in each profile, all two-pass loudnormed to -16 LUFS: 1 As recorded (`original`), 2 Crisp, 3 Classic, 4 Natural, 5 Light touch, plus `Read me.txt`. About a minute.
- **Profiles** live in `AUDIO_PROFILES`. New `natural` (afftdn nr10 + arnndn mix 0.6 blended, -3.5 dB at 400 Hz, gentle 2.5:1 compression) and `light` (highpass, arnndn mix 0.4, small EQ, limiter). Both start with `volume=PREGAIN`: `_finish_audio` measures raw loudness and brings the voice to -23 LUFS first, so level-sensitive stages behave the same at any mic level. `crisp`'s gate and compressor are level-dependent (that's why it suited the Riverside test file but not a Mac recording); left unchanged because it's his current pick.
- Lab finding (synthetic echoey speech): no ffmpeg filter removes room echo; a downward expander moved the between-word echo by under 0.5 dB, so none was added. If all 5 versions sound like a tunnel, the fix is the mic (closer, or a USB/lav mic) and the room (soft furnishings), not the filters.
- Default stayed `crisp` until he picked by ear (see 1.6.1).
- **Logo:** the black box behind the logo on the captioned episode is gone. The logo PNG is transparent; it's overlaid at the same size and spot (`m + pad`).

## 1.6.1 (14 Dec 2026): light is the default, warmer versions, audio cache fix
- Round 1 sound test: Stephen picked **5 Light touch**, but "it sounds very light, almost no bass". Measured: `light` sits about 1 dB below his raw mic at 60-250 Hz and 2 dB below at 250-500 Hz.
- **Default is now `light`** (`config.default.json`; his config.json has no `profile`).
- New profiles `light_warm`, `light_warmer`, `light_full`: same light cleanup plus a peaking boost at 140-150 Hz (about +2.5 / +4 / +5.5 dB at 120-250 Hz vs `light`), with 400 Hz cut so 250-500 Hz (the boxy "tunnel" range) stays at or below the raw mic. `light_full` adds a softer top (highshelf 7 kHz -2.5) and very gentle 1.8:1 compression.
- **Sound test is now round 2:** 1 As recorded, 2 Light touch (his pick), 3 Light + warm, 4 Light + warmer, 5 Light + full. The labels go into the status file (`choices`) and the progress page lists them from there. When he picks, set `audio.profile` in `config.default.json` to that profile.
- **Bug fixed:** `clean_audio` reused `.work/clean.wav` even after the profile changed. It now writes `.work/clean.key` (profile, filter chain, loudness target, preview limit) and redoes the audio when the key differs or is missing.

## 1.6.2 (14 Dec 2026): deep profiles, sound test round 3
- Round 2: "they all kind of sound the same. I need a little bit more bass and it needs to be more deep." The 1.6.1 steps (+2.5 to +5.5 dB at 120-250 Hz) were too small to hear, especially on laptop speakers.
- New profiles `deep`, `deeper`, `deepest`, `radio` (light cleanup base: highpass 50, arnndn mix 0.4). Measured vs `light` at 60-120 Hz: about +6 / +10 / +14 dB; top end 1-2.5 dB darker; 250-500 Hz kept within about 1 dB of the raw mic. `radio` = deeper-style bass plus 3:1 compression (its consonants come forward).
- **Sound test round 3:** 1 Light touch (current default), 2 Deep, 3 Deeper, 4 Deepest, 5 Radio voice. The page and Read me now say to use headphones, not laptop speakers.
- Default is still `light`. When he picks, set `audio.profile` in `config.default.json`. If even `deepest` isn't deep enough, the mic is the limit (built-in mics pick up little below about 150 Hz): suggest a dynamic USB mic close to the mouth, or ask before trying pitch-shifting (it changes his voice).

## 1.6.3 (14 Dec 2026): deepest is the default, sound test round 4
- Round 3: "Option 4 definitely sounds better. We still need a little bit more bass." **Default is now `deepest`** (`config.default.json`).
- New profiles `deepest_3`, `deepest_6`, `deepest_9` (about +2.5 / +5.5 / +9 dB at 60-120 Hz on top of `deepest`, with a deeper 400 Hz cut so the boxy range grows by at most about 2 dB) and `deepest_low` (extra bass at 90 Hz, "chest", less at 120-250). They start with `volume=-6dB` after PREGAIN: with +18-21 dB shelves the pre-limiter peaks reached 0 dBFS, so the headroom keeps the limiter from pumping. Loudnorm sets the level afterwards.
- **Sound test round 4:** 1 Deepest (current), 2 Deepest + a little, 3 Deepest + more, 4 Deepest + most, 5 Deepest + chest. He expects this to be the last round. When he picks, set `audio.profile` in `config.default.json` and give the Sound test a final list (or leave round 4).

## 1.6.4 (14 Dec 2026): chest is the default, sound test round 5 (voice forward)
- Round 4: he picked **5 Deepest + chest** (`deepest_low`): "the bass is definitely better, but my voice has to come out more. It still sounds like my voice is in a tunnel." **Default is now `deepest_low`.**
- Echo lab (`scratchpad/lab/lab.py` style: synthetic dry voice + room IR): `deepest_low`'s 4-8 kHz is about 9 dB darker than a clean voice (-21 vs -11.8 dB), so it's muffled. Raw mic -18.3.
- New profiles, all with `deepest_low`'s bass: `chest_clear` (-3 dB at 700 Hz, +3 dB at 3 kHz, highshelf 6 kHz -1.5), `chest_clearer` (-4.5 at 700, +5 at 3 kHz, highshelf 7 kHz +1, de-ess), `chest_forward` (clearer + 2.5:1 compression; lifts between-word echo about 2 dB), `chest_forward_room` (forward + arnndn mix 0.7 + soft agate; wins back about 1.3 dB of that echo).
- **Sound test round 5:** 1 Deepest + chest (current), 2 Chest + clear, 3 Chest + clearer, 4 Chest + forward, 5 Chest + forward, less room.
- If he still hears a tunnel after this, it's the room echo in the recording. Filters can't remove it: suggest a mic closer to his mouth (USB dynamic or lav) and soft furnishings, or ask before adding an AI de-reverb tool.

## 1.7.0 (14 Dec 2026): Sound lab + recommended sound per recording
- Stephen asked for "an app with an audio equalizer" to play with bass, treble, voice vs background, and for the app to "recommend the audio changes as soon as I import the clip" while he can still hear the original.
- **`custom` profile is the default** (`config.default.json` → `audio.profile: "custom"`, `audio.custom` = 8 sliders). `custom_chain()` in `studio.py`: PREGAIN, highpass 50, arnndn mix = 1 - `bg`, -6 dB headroom, peaking 90 Hz (`deep`), lowshelf 220 S=1 (`bass`), peaking 400 Q1.4 (`boxy`), 700 Q1.2 (`cupped`), 3 kHz Q1.2 (`presence`), highshelf 7 kHz S=1 (`treble`), acompressor ratio 1+3·`level` (only if > 0), limiter. Default sliders were fitted with the matcher to `deepest_low` (his round-4 pick) within 0.5 dB.
- **Sound lab** (`lab.html`, tab in the progress window, `/lab?id=<run>`): `studio.py VIDEO --sound-lab` writes `<Studio>/Sound lab/original.wav` (arnndn mix 0) and `voice.wav` (mix 1), one minute from 35%, plus `lab.json` (recommended, notes, presets, ranges). arnndn's mix is exactly m·voice + (1-m)·original (checked: zero error), so the page blends the two tracks live. The Web Audio chain matches ffmpeg within 0.1 dB per band (Playwright test: `window.__render(settings)` vs ffmpeg on the same tracks; only a 6 ms compressor lookahead). Levelling uses DynamicsCompressor, so it's close rather than exact. Original / Recommended / My settings are all played at -20 LUFS (offline render + BS.1770 K-weighting in JS) so louder never wins.
- **Save** (`/api/savesound` → `studio.py VIDEO --save-sound JSON`): writes his `config.json` `audio.profile="custom"`, `custom`, `target` (band levels vs 1-2 kHz of his sound on that clip) and `ref_noise`. Backs up to `config.before-sound-lab.json` once. **Remake** (`/api/remake`) reruns the video normally (transcript and plan are reused; the audio cache key changes).
- **Recommendation** (`recommend_sound`): with a saved `target`, each new recording is measured and the EQ sliders are moved (4 damped iterations, at most ±6 dB from his saved sliders) until its bands match; noise removal follows the noise floor (±0.3 at most). Without a target it just uses his sliders. Runs in step 1 of every episode; notes go to the log, `.work/sound.json` and the status (`sound`, `sound_notes`, shown on the Done card).
- Round-5 sound test (chest_clear… profiles) still exists; the lab supersedes it.

## 1.7.1 (14 Dec 2026): app lives in Applications, never rebuilt
- Found: double-clicking his app went straight to the file picker (the 1.2 behaviour), so no Show progress. He keeps the app in Applications and on his Dock, not the Desktop. Each droplet change made `make_app.sh` build a new copy on the Desktop, which he never used.
- **`droplet.applescript` is now a fixed launcher**: `on run`/`on open` call `run script (POSIX file "~/GreenEffectStudio/launcher.applescript") with parameters {files}`. Error -128 (Cancel) is ignored; any other error falls back to `run.sh` with the files (no files = progress window). Dialogs run inside the app, so they come to the front.
- **`make_app.sh`** compiles to a temp folder, then refreshes every existing copy in `/Applications` and `~/Applications` in place (`rsync --delete` into the same folder, so Dock icons keep working). If there is none, it creates one in `/Applications` (or `~/Applications` if that isn't writable). It removes an old copy from `~/Desktop` (only if it is an osacompile applet), prints the path, and logs to `logs/app.log`.
- Rollout: his 1.7.0 updater sees `droplet.applescript` change and runs the new `make_app.sh` in the background. If macOS blocks changing an app in Applications (App Management), he runs `~/GreenEffectStudio/Install.command` once. From Terminal, macOS asks to allow it.
- Untested on a real Mac from here (there's no osacompile on Linux). `make_app.sh` was tested with stub osacompile/sips/iconutil in a fake HOME.

## 1.8.0 (14 Dec 2026): AI cleanup, like Riverside's Magic Audio
- Stephen: the app "doesn't sound as good as… Riverside… magic audio". Research: Riverside doesn't publish what Magic Audio uses. Free option tested: **Sidon** (`sarulab-speech/sidon-v0.1`, MIT): w2v-BERT 2.0 features + vocoder, 48 kHz out, resynthesizes the voice (removes noise and room echo, rebuilds the top end). On his short 01 of S6 EP23 he heard 1 current / 2 AI / 3 AI + warmth / 4 AI + chest and clarity and said **"AI version is better"** (he didn't say which of 2-4).
- **`audio.ai_cleanup: true` is the default** (new key; his config.json has none). Only with `profile: "custom"`. `ai_voice()` runs `ai_sound.restore()` on the whole recording into `.work/ai_voice.wav` (key: model id, source size/mtime, preview limit), then the usual `custom_chain(s, nr=False)` + two-pass loudnorm runs on that. Sliders in AI mode are `audio.ai_custom` (default = "AI + warmth"), matched to `ai_target` (only used if `ai_target_model` equals `ai_sound.MODEL_ID`). His 1.7 `custom`/`target` stay for AI off.
- **Never loses an episode:** any AI error (no internet for the first download, install failure) logs it and falls back to his regular sound, with a note on the Done card.
- **First use downloads** torch + transformers into `.venv` with `bin/uv` (about 300 MB on a Mac) and the model (about 960 MB, Hugging Face cache). Not in `requirements.txt` on purpose, so updates stay quick and the progress window shows the download.
- **Chunks:** equal chunks of at most 30 s (the demo uses 96 s). Measured: 96 s chunks peaked near 10 GB of memory and a short last chunk came out 6-7 dB louder (an audible jump). 30 s: about 3.4 GB, level steady within about 0.9 dB, no sync drift (length equal, envelope offset 0 ms at 5/35/65/95 s), tone within 0.7 dB per band of the clip he approved.
- **Speed:** about 0.65-0.75x real time on 4 CPU threads here. Not measured on his Mac (estimate: 10-25 extra minutes for a 30-minute episode). Step 1 gets a bigger share of the progress bar (`weights` in the status; `Status.span` maps AI 0-80% and finishing 80-100% of step 1).
- **Sound lab:** AI cleanup On/Off at the top. On: only `ai.wav` plays (Web Audio input `gA`), the noise slider is hidden, AI presets (`AI_PRESETS`). `/api/labai` → `studio.py --sound-lab-ai` makes `Sound lab/ai_source.wav` (raw AI output; cut from `.work/ai_voice.wav` when it covers the minute, else the AI runs on that minute, about 1 minute) and `ai.wav` (pregain, highpass 50, -6 dB). Browser vs ffmpeg on ai.wav: within 0.06 dB per band. Save sends `ai: true/false` (`--save-sound JSON --ai on|off`): on writes `ai_cleanup`, `ai_custom`, `ai_target`, `ai_target_model`; off writes `custom`, `target`, `ref_noise` and `ai_cleanup: false`.
- Untested on a real Mac: the TorchScript `_cpu.pt` files load on Linux x86; the fallback covers a Mac failure. If the default preset is wrong for him, change `ai_custom` in `config.default.json` only while his config.json has no `ai_custom` (it gets one when he saves in the lab).

## 1.9.0 (15 Dec 2026): Episodes library, one folder per episode
- Stephen: keep all past episodes "with proper links back to the folder", delete old sound tests in the app, "one folder per episode that has the shorts and everything in it", "move the recording", year → month collapsible groups, multi-select. Mockup approved first (claude.ai artifact 1bj7eyGSbKVcYzkNYaNRuW, also has the 1.10 Trim shorts tab).
- **Layout:** `library.folder` (default `~/Movies/Green Effect Episodes`, new key) holds `<video stem>/` per recording: the recording, the outputs (same names as before), `Shorts/`, `Sound test/`, `Sound lab/`, `.work/` and `.episode.json` (name, video, recorded, duration, preview, finished, shorts, workdrive, kept). `logs/library.json` (registry) remembers every folder, so a moved folder shows as "Folder not found" (Locate… / Remove from list).
- **`library.adopt()`** runs in `studio.py` when there's no `--out`: makes the folder (`<stem> (2)` on a clash), renames an old `<stem> - Studio` next to the video into it (keeps the caches: keys use size + mtime, never paths), then moves the recording in with `os.rename` only. It never copies: recordings on another disk or under `~/Library/CloudStorage` / `Mobile Documents` (WorkDrive, iCloud) stay put and the episode links to them. `library.move_recording: false` keeps every recording in place. Any error falls back to the 1.8 `<stem> - Studio` folder. A recording already in a folder whose `.episode.json` names it (a remake) stays there, even after the library folder changes. `studio.py` then sets `video`/`out` in the status, so Try again and the Sound lab follow the move.
- **One-time migration** (`library.migrate()`, marker `logs/library.migrated` with a report): `<name> - Studio` folders from status files plus `~/Desktop` and `~/Movies` (depth 2; not Documents/Downloads, which would trigger a macOS permission prompt) move into the library with their recordings (same rules), status files are rewritten to the new paths. Runs at the start of the first 1.9 video, or when the Episodes tab opens while nothing is running. File lock `logs/library.lock`.
- **Episodes tab** (`/episodes`, nav in all three pages): `GET /api/library` (scan: registry + library subfolders, sizes, kind = episode if a Full Episode exists and it wasn't a preview, else test; `run` = newest status id for the Sound lab link; `making` while queued/running). POST `/api/library/keep|open|trash|undo|remake|forget|locate|where` (all need `X-GES: 1`). The client sends `{id, k}` only; the server maps parts to paths from a fresh scan (never client paths). Parts: rec, cap, raw, mp3, srt, notes, shorts, test, lab, work (= files over 1 MB in `.work`; transcript.json, plan.json, sound.json stay for remakes and the 1.10 trimmer). All parts ticked = the whole folder.
- **Trash, never rm:** `/api/library/trash` waits 12 s (Undo cancels), then `library.to_trash()`: JXA `NSFileManager trashItemAtURL` (no permission prompt), Finder `delete` as a fallback (macOS may ask once). Anything still there is reported on the page (`trash_errors`). Pending deletions are flushed when the server stops. A recording in WorkDrive/iCloud is never trashed unless ticked on its own (unticked by default). Running/queued episodes can't be deleted.
- **Change…** (`/api/library/where`) saves `library.folder` in his config.json: new episodes only; existing ones stay and stay listed.
- Untested on a real Mac: JXA trash, Finder fallback, `choose folder`, `st_birthtime`. Tested here in a fake HOME (migration of status + Desktop/Documents folders, cloud folder left in place, adopt + full run, trash/undo/forget/locate/where/keep/remake, Playwright on `/episodes`).
- **Next (1.10.0):** Trim shorts tab from the mockup.

## Testing (Linux container)
- Use `faster-whisper` and `opencv-python-headless` from pip, and the system ffmpeg. libass and arnndn are required.
- Run `python3 studio.py VIDEO --preview 150` for a quick end-to-end check. Use `--shorts-only` or `--episode-only` to re-render one part.
- Check the bash files with `bash -n` and make sure there are no `$var` + non-ASCII sequences.
- Sound test: `python3 studio.py VIDEO --sound-test`; check each WAV is about -16 LUFS with `ffmpeg -af ebur128`.
- AI cleanup: `pip install --index-url https://download.pytorch.org/whl/cpu torch` then `pip install transformers` (plain `pip install torch` pulls several GB of CUDA). `--preview 60` runs it; `--sound-lab-ai` makes the lab's AI track.
- Sound lab: `python3 studio.py VIDEO --sound-lab`, then serve `progress.py` from a fake-HOME copy and drive `/lab?id=` with Playwright; compare `window.__render(s)` with ffmpeg (amerge + pan blend of the two tracks + the EQ part of `custom_chain`).
- Episodes (1.9): fake HOME with old `<name> - Studio` folders + status files, then `HOME=… python3 -c "import library; library.migrate()"`. Stub `osascript`: for `-l JavaScript` move the args into `$HOME/.Trash` (rename on clash); for `choose folder` print a path. Drive `/episodes` with Playwright.
- In a fake-HOME test, replace `update.sh` with `exit 0`: buttons in the progress window start `run.sh` without `GES_UPDATED`.
- `run.sh` + the progress window can be tested against a fake HOME, with stub `caffeinate`, `osascript` and `open` on PATH and `GES_UPDATED=1` (otherwise the updater installs `main` over the test copy). Screenshot the page with Playwright.
- The updater can be tested against a fake HOME. Keep its offline behaviour intact: no network means a silent no-op.

## Related
- Support page (installer, steps, troubleshooting, change history): https://claude.ai/artifact/G36zG5Sc6H5YHyAw6L3SQD. Update its Changes table when you ship.
- Brand kit: https://claude.ai/artifact/EDYojzvfx22UWNdTDQz8f5
- Original build chat: https://claude.ai/code/session_013rTcgLsKaUMt7QTNTJutyq
