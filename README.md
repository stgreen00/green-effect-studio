# Green Effect Studio

Drop in a podcast recording and get back a finished episode, captions, podcast audio, 5–15 shorts (about 1 per 3 minutes) and show notes. Everything runs on your Mac. It's free and there's nothing to type.

## Install (once, about 15 minutes)
1. Unzip `GreenEffectStudio.zip`.
2. Open the `GreenEffectStudio` folder and **double-click `Install.command`**.
3. If your Mac says it **"can't verify"** the file (normal for apps that don't come from the App Store):
   1. Click **Done**.
   2. Open  → **System Settings** → **Privacy & Security**.
   3. Scroll down and click **Open Anyway** next to "Install.command".
   4. Click **Open Anyway** again, and enter your Mac password if asked.
4. Wait while it installs. A window shows progress, but you don't need to type anything.
5. If it asks you to **sign in to Claude**:
   1. Click the button. A Claude window opens.
   2. Press **Return** to accept each choice.
   3. Sign in on the web page that opens.
   4. Close that window when it says you're signed in.

## Every episode
1. Record with **QuickTime** (File → New Movie Recording) or **OBS**, in 4K if your camera supports it.
2. **Drag the video** onto **Green Effect Studio** (in your Applications folder, or your Dock), or click the app and choose **Pick a video...**.
3. A **progress window** opens in your browser: percent done, time left, and each step as it happens. Keep your Mac open and plugged in; it won't go to sleep while working.
   - To bring it back later, double-click **Green Effect Studio** and choose **Show progress**.
   - If something goes wrong, it shows what happened and a **Try again** button.
4. When it's done (about 5–10 minutes), the episode's folder opens. Each episode gets **one folder in WorkDrive** (**Videos To Be Posted - Shared With Amanda › Green Effect - Green Effect Studio**), and your recording is moved inside it.
   - The heavy work happens on your Mac; the finished files move to WorkDrive in one go at the end.
   - If WorkDrive isn't found (TrueSync not running), the episode is saved on your Mac for now and moves to WorkDrive by itself later.

**WorkDrive and a new laptop**
- The app finds its WorkDrive folder by the **_Green Effect Studio settings** folder inside it. You can rename or move the folders around it: nothing breaks. Don't delete that settings folder.
- Your settings (your sound, brand) are copied there after every episode.
- On a new Mac: sign in to WorkDrive TrueSync, then run the installer. The app puts your settings back and lists your past episodes. Remake and Trim work too.

**Episodes tab** (in the progress window): every recording you've dropped, by year and month.
- Open the folder, full episode, MP3, show notes or shorts with one click.
- **★ Keep** the ones that matter. **Clean up…** frees space on your Mac: it moves old tests and leftover files (sound tests, Sound lab tracks, working files) from the others to the Trash. Your episodes, MP3s, shorts, trims and show notes stay. Best once you're finished with an episode's sound: afterwards a Remake or the Sound lab redoes the sound once.
- Tick several to keep, clean, remake with your sound, or delete them at once.
- Everything goes to your Mac's **Trash**, never deleted for good. **Undo** works for a few seconds.
- **Rename…** gives an episode a new name: its WorkDrive folder, the files named after it and the recording. Shorts, trims, sound and transcript stay as they are.
- Since 1.11.1 a **copy** of your recording goes into the episode folder and your original stays where it was. Delete the original yourself once you've checked the episode (the Done card has **Show the original**).
- Episodes from before 1.11 (on the Mac only) show **On this Mac**, with a **Delete them…** button. To keep one, Remake it: it moves to WorkDrive first.

**Finish tab:** the last touches before you post (also a button on the Done card).
- **Before you post:** lines worth a second look: promised rates or savings, client details, numbers that don't add up. For each one: hear it, mark it **Fine as it is**, or cut it from the episode. It's a second pair of eyes, not legal or compliance advice.
- **Thumbnails:** 3 YouTube thumbnails to pick from. Change the words, the coloured word or the photo.
- **Cut or fix a part:** take out any part of the full episode, or say one line again.
  - To cut: click the first and last word in the transcript, then **Cut it**. Or tell Claude what to cut ("the part where I lost my place") and hear it first.
  - To say a line again: pick the words, press **Say it again**, record just that line in QuickTime (same spot, same mic, same shirt) and choose the file. **Hear it in place**, then **Use it**. Shorts with that line are made again too.
  - The bar at the bottom shows what will change. Press **Make the episode again** when you're ready. Any of it can be put back later.
  - The show notes and content pack are corrected to match.
- **Ums and long pauses:** press **Find ums and long pauses**, listen to any of them before and after, untick what you want to keep, then **Make the episode again**. Untick something and press it again to put it back. Your recording and your shorts aren't touched.
- **Make your own short:** type what you want ("the part about renewals, about 30 seconds"), pick a match, and it's made in every size.
- **Posted:** tick where the episode and each short have gone. It only keeps track: nothing is posted from here.

**Trim shorts tab:** cut words out of a short, or make it start later or end sooner.
- Click a word, then another, to select everything between them (or drag across). Press **Cut selected** or the Delete key.
- Filler words like "um" are underlined. **Start at / End after** trim the ends.
- **Play with cuts** plays the short as it will be saved. **Undo**, **Put back** and **Undo all cuts** fix mistakes.
- **Save this short** makes the new version in under a minute. It updates the short's transcript and show notes length.
- The original is always kept: **Undo all cuts**, then **Save**, brings it back. **Remake** keeps your cuts when a short's words haven't changed.

The first time, macOS may ask to allow notifications or file access. Click **Allow**.

**AI cleanup** (like Riverside's Magic Audio) removes background noise and room echo. It's on by default and runs on your Mac.
- The first episode with it downloads the AI tools once (about 1.3 GB), so give that one extra time.
- It adds time to each episode (roughly 10–25 minutes for a 30-minute episode).
- Turn it on or off, and tune the cleaned voice, in the **Sound lab** tab of the progress window. If it ever fails, your episode still gets made with your regular sound.

## What you get
| File | Use it for |
|---|---|
| `Full Episode (captions).mp4` | YouTube, with captions, logo and the mortgage call-to-action (1080p) |
| `Full Episode (no captions).mp4` | Your original video at full quality (4K if you recorded 4K) with the cleaned-up audio |
| `Podcast Audio.mp3` | Apple Podcasts and Spotify |
| `Captions.srt` | Upload to YouTube as closed captions |
| `Shorts/` | Vertical clips, about 1 per 3 minutes of episode (5–15), best first |
| `Shorts/Portrait 4x5/`, `Shorts/Square 1x1/` | The same shorts, reframed for Instagram, Facebook and LinkedIn feeds |
| `Content Pack.html` | A blog post, a newsletter blurb and an email about the episode, each with a **Copy** button |
| `Thumbnail 1.jpg`, `2`, `3` | YouTube thumbnails (1280x720): pick one |
| `Show Notes.md` | Titles, description, chapters, tags, a post caption for each short, and the transcript |

## Updates
- **Updates install themselves.** Each time you drop a video, the app checks GitHub for a newer version, installs it and then runs your episode. When that happens you'll see a notification saying "Updated to version …".
- **What stays untouched:** your settings (`config.json`), your Claude sign-in, your logs and your videos.
- **1.14:** cut any part of the full episode, say a line again, and a checklist of where each short is posted.
- **1.13:** the Finish tab: a before-you-post check, 3 YouTube thumbnails, ums and long pauses out of the full episode, and shorts you ask for.
- **1.12:** a recording check (warns you early about distorted, noisy or echoey sound), shorts in three sizes, a content pack, and an intro and outro with music on the full episode and the MP3.
- **1.9:** the first video after this update moves your older `<video name> - Studio` folders (and their recordings) into Movies › Green Effect Episodes.
- **1.11.1:** episodes keep the recording's real name, a Rename… button in the Episodes tab, your original recording stays where it was, and the Progress page's Earlier list has an × on each row and **Clear history**.
- **1.11:** new episodes go to WorkDrive. The separate "Green Effect - Shorts to review" copy stopped (everything is in the episode folder now); delete that old folder in WorkDrive whenever you like.
- **If you're offline:** it skips the check and uses the version you have.
- **Code:** https://github.com/stgreen00/green-effect-studio

## If something goes wrong
- A box will pop up. Click **Show Details** and send that file to Claude.
- All logs are saved in `GreenEffectStudio/logs` in your home folder.

## Change the look
Open `config.json` in the `GreenEffectStudio` folder in your home folder with TextEdit. Your changes are kept through updates. New settings added by an update use their default values until you change them (the defaults live in `config.default.json`). You can change:
- Caption colours and sizes
- The number and length of shorts
- The logo
- The call-to-action text and phone number

## New laptop
1. Copy two things to iCloud or Google Drive:
   - `GreenEffectStudio.zip`
   - `GreenEffectStudio/config.json` from your home folder
2. On the new Mac, double-click `Install.command`.
3. Put your saved `config.json` back into the `GreenEffectStudio` folder in your home folder.
