"""Green Effect Studio 1.14: say a line again. He records one sentence, and it replaces the old one in the full episode
and in every short that has it.

- He picks the words to replace and a new recording (finish.py clip). The recording gets the same cleanup as the
  episode and the loudness of what's around it (sound()). Speech-to-text finds where he starts and stops talking, so
  the silence around it is left out; if he said it more than once, the last time counts. He can pick other words.
- Studio data/Fixes/fix-<id>.<ext>: the new recording as he made it. .work/fix-<id>.wav: its cleaned sound, made
  again whenever it's missing or his sound changed.
- fixes.json (.work and Studio data) = {"next", "items": [...], "applied": [...]}. An item: id, s and e (what it
  replaces, in the recording), old, file, heard (every word in the new recording), a and b (the first and last of them
  to use), in and len (the stretch used), on. `applied` is what the episode is made with, like in tighten.json.
- Everywhere else a fix is known by key(): it changes when another stretch of the same recording is used.
"""
from __future__ import annotations

import json
import shutil
from difflib import SequenceMatcher
from pathlib import Path

import library
import studio as S
import tighten

NAME = "fixes.json"
DIR = "Fixes"
MAX_SECONDS = 180


def key(it: dict) -> str:
    return f"{it['id']}:{it['in']:.3f}:{it['len']:.3f}"


def as_edit(it: dict) -> tuple:
    return it["s"], it["e"], it["len"], key(it)


def words_of(it: dict) -> list[dict]:
    """The words used, from the start of the stretch used. They start and end like the old ones, so the captions read
    on from the sentence before and into the one after."""
    out = [{"w": w["w"], "s": max(0.0, w["s"] - it["in"]), "e": max(0.05, w["e"] - it["in"])}
           for w in it["heard"][it["a"]: it["b"] + 1]]
    first, last = out[0]["w"], out[-1]["w"]
    if it["old"][:1].isupper():
        out[0]["w"] = first[:1].upper() + first[1:]
    end = it["old"].rstrip()[-1:]
    if end in ".?!," and last[-1:] not in ".?!":
        out[-1]["w"] = out[-1]["w"].rstrip(",") + end
    elif end not in ".?!,":
        out[-1]["w"] = out[-1]["w"].rstrip(".,")
    return out


def text_of(it: dict) -> str:
    return " ".join(w["w"] for w in words_of(it))


# ───────────────────────── sound ─────────────────────────

def _level(path, start: float | None = None, length: float | None = None) -> float | None:
    """How loud he talks, the way loudness is measured for broadcast (BS.1770): 0.4 s blocks, weighted like an ear
    hears it, leaving out the silences."""
    import numpy as np
    x = S._pcm(path, ["highpass=f=60", "highshelf=f=1500:g=4"], start, length).astype(np.float64)
    if len(x) < 24000:
        return None
    c = np.concatenate([[0.0], np.cumsum(x ** 2)])
    i = np.arange(0, len(x) - 19200 + 1, 4800)
    p = (c[i + 19200] - c[i]) / 19200 + 1e-12
    if not (p := p[p > 1e-7]).size:
        return None
    return float(10 * np.log10(p[p >= p.mean() / 10].mean()))


def sound(clip: Path, work: Path, cfg: dict, near: float, n: int, clean: Path | None = None, say=S.log) -> Path:
    """The new recording's sound, cleaned like the episode (same AI cleanup, same sliders) and as loud as he is
    around that spot in the episode."""
    clean, a = clean or work / "clean.wav", cfg["audio"]
    out, keyf = work / f"fix-{n}.wav", work / f"fix-{n}.key"
    sj = library.read_json(work / "sound.json")
    ck = (work / "clean.key").read_text() if (work / "clean.key").exists() else ""
    want = json.dumps([2, clip.stat().st_size, ck, sj.get("sound"), round(near, 2)])
    if out.exists() and keyf.exists() and keyf.read_text() == want:
        return out
    source, ai = clip, bool(sj.get("ai")) and S.ai_on(a)
    tmp, tmp2 = work / f"fix-{n}.ai.wav", work / f"fix-{n}.part.wav"
    try:
        if ai:
            try:
                import ai_sound
                say("Cleaning the sound of your new recording (AI cleanup)")
                ai_sound.install(S._BIN / "uv", say)
                ai_sound.restore(S.FFMPEG, clip, tmp, say=lambda *_: None)
                source = tmp
            except Exception as e:  # noqa: BLE001
                ai = False
                S.log(f"AI cleanup didn't work on your new recording ({str(e)[-200:]}); using your regular sound.")
        if a.get("profile") == "custom":
            chain = S.custom_chain(sj.get("sound") if ai or not sj.get("ai") else a.get("custom"),
                                   False if ai else a.get("noise_reduction", True))
        else:
            chain = S.audio_chain(a.get("profile", "classic"), a)
        say("Matching its sound to the episode")
        S._finish_audio(source, tmp2, chain, a, None, quiet=True)
        here, there = _level(tmp2), _level(clean, max(0.0, near - 30), 60.0)
        gain = max(-12.0, min(12.0, there - here)) if here is not None and there is not None else 0.0
        S.ff(["-i", tmp2, "-af", f"volume={gain:.2f}dB,alimiter=limit=0.95:level=false", "-ar", 48000, "-ac", 2,
              "-c:a", "pcm_s16le", tmp])
        tmp.replace(out)
        keyf.write_text(want)
    finally:
        for f in (tmp, tmp2):
            f.unlink(missing_ok=True)
    return out


def ready(items: list[dict], home: Path | None, work: Path, cfg: dict, say=S.log) -> dict:
    """{key: everything needed to put it in}. A fix that can't be used is left out: the old line stays."""
    out = {}
    for it in items:
        clip = Path(home) / library.DATA / DIR / it["file"] if home else Path("/nonexistent")
        try:
            if not clip.is_file():
                raise SystemExit("its recording isn't in Studio data, Fixes any more")
            info = S.probe(clip)
            out[key(it)] = {"s": it["s"], "e": it["e"], "in": it["in"], "len": it["len"], "words": words_of(it),
                            "video": clip, "wav": sound(clip, work, cfg, it["s"], it["id"], say=say),
                            "width": info["width"], "height": info["height"], "old": it["old"], "new": text_of(it)}
        except (Exception, SystemExit) as e:  # noqa: BLE001
            S.log(f"Couldn't use the line you recorded again at {S.mmss(it['s'])} ({str(e).strip()[-200:]}). "
                  "The old one stays in.")
    return out


# ───────────────────────── a new recording ─────────────────────────

def _norm(words) -> list[str]:
    return [x for x in (tighten.norm(w["w"]) or w["w"].strip(".,?!") for w in words) if x]


def _loud(wav: Path) -> tuple:
    """dB per 10 ms, and the level below which he isn't talking."""
    import numpy as np
    x = S._pcm(wav, [])
    n = len(x) // 480
    p = np.convolve(x.astype(np.float64) ** 2, np.ones(960) / 960, "same")[: n * 480: 480]
    db = 10 * np.log10(p + 1e-10)
    return db, float(np.percentile(db, 95)) - 32


def tidy(heard: list[dict], db, quiet: float) -> list[dict]:
    """Speech-to-text sometimes makes up a word in the silence at the end: leave those out."""
    at = lambda t: int(min(max(round(t * 100), 0), len(db) - 1))
    return [w for w in heard if (db[at(w["s"]): at(w["e"]) + 1] >= quiet).mean() >= 0.15]


def hear(wav: Path, tmp: Path, cfg: dict, db, quiet: float) -> list[list[dict]]:
    """What he said, one list of words per try. Tries are split at real silences and read one at a time: over a long
    silence, speech-to-text puts words in the wrong place and makes some up."""
    talk = [i for i in range(len(db)) if db[i] >= quiet]
    if not talk:
        return []
    gap, runs = 80, []                                    # 0.8 s; longer if he pauses a lot, so at most 8 tries
    while not runs or len(runs) > 8:
        runs = [[talk[0], talk[0]]]
        for i in talk:
            if i - runs[-1][1] > gap:
                runs.append([i, i])
            runs[-1][1] = i
        gap += 40
    out = []
    for k, (i, j) in enumerate(r for r in runs if r[1] - r[0] >= 20):      # under 0.2 s: a click, not a word
        s, d = max(0.0, i / 100 - 0.25), tmp / str(k)
        d.mkdir(parents=True)
        S.ff(["-ss", f"{s:.3f}", "-t", f"{j / 100 - s + 0.3:.3f}", "-i", wav, d / "try.wav"])
        words = [{"w": w["w"], "s": w["s"] + s, "e": min(w["e"] + s, len(db) / 100)} for w in S.transcribe(d / "try.wav", d, cfg)]
        if words := tidy(words, db, quiet):
            out.append(words)
    return out


def pick_take(tries: list[list[dict]], old: list[dict]) -> tuple[int, int]:
    """First and last word to use, counted over all tries. If he said the line more than once, the last time counts;
    otherwise the tries are one line with pauses in it, and all of it is used."""
    n = sum(len(t) for t in tries)
    if len(tries) > 1:
        o, last = _norm(old), _norm(tries[-1])
        like = lambda x, y: SequenceMatcher(None, x, y, autojunk=False).ratio()
        if like(last, o) >= 0.4 and max(max(like(_norm(t), o), like(_norm(t), last)) for t in tries[:-1]) >= 0.4:
            return n - len(tries[-1]), n - 1
    return 0, n - 1


def stretch(it: dict, wav: Path) -> None:
    """Sets in and len: from just before the first word used to just after the last one."""
    db, quiet = _loud(wav)
    h, a, b, n = it["heard"], it["a"], it["b"], len(db)
    mid = lambda w: (w["s"] + w["e"]) / 2
    at = lambda t: int(min(max(round(t * 100), 0), n - 1))
    lo = at(mid(h[a - 1])) if a else 0                    # never into the words he leaves out
    hi = at(mid(h[b + 1])) if b + 1 < len(h) else n - 1
    i, j = at(mid(h[a])), at(mid(h[b]))

    def edge(k: int, stop: int, step: int) -> int:
        """Walk away from the word until 150 ms of silence; if he never pauses, the quietest spot will do."""
        k0, run = k, 0
        while k != stop:
            run = run + 1 if db[k] < quiet else 0
            if run >= 15:
                return k - step * run
            k += step
        if stop in (0, n - 1):
            return stop
        span = range(min(k0, stop), max(k0, stop) + 1)
        return min(span, key=lambda x: db[x])
    s = max(lo / 100, edge(i, lo, -1) / 100 - tighten.LEAD)
    e = min(hi / 100, edge(j, hi, 1) / 100 + tighten.TAIL)
    it["in"], it["len"] = round(max(0.0, s), 3), round(max(0.3, e - s), 3)


def add(ep, q: dict, say) -> dict:
    """q: the words to replace (a, b) and the recording he picked (path, name)."""
    clip = Path(q["path"])
    a, b = sorted((int(q["a"]), int(q["b"])))
    if not 0 <= a <= b < len(ep.words):
        raise SystemExit("Pick the words to replace first.")
    try:
        info = S.probe(clip)
    except SystemExit:
        raise SystemExit("That file has no picture or no sound. Record a video of yourself saying the line.")
    except Exception:  # noqa: BLE001
        raise SystemExit("That isn't a video this app can read. Record it in QuickTime, like your episodes.")
    if info["duration"] > MAX_SECONDS:
        raise SystemExit("That recording is over 3 minutes. Record just the line you want to replace.")
    if not (ep.work / "clean.wav").exists():
        say(0.05, "Cleaning the episode's sound first (its working files were cleaned up)")
        S.clean_audio(ep.need_video(), ep.work, ep.cfg, ep.limit, ep.duration)
    n = int(ep.read(NAME).get("next", 1))
    s, e = tighten.edges(ep.words, a, b, tighten.quiet_spot(ep.work / "clean.wav", S.FFMPEG))
    say(0.2, "Cleaning the sound of your new recording")
    wav = sound(clip, ep.work, ep.cfg, s, n, say=lambda m: say(0.3, m))
    say(0.7, "Reading what you said")
    tmp = ep.work / f"fix-{n}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    db, quiet = _loud(wav)
    try:
        tries = [S.apply_corrections(t, ep.plan.get("corrections", [])) for t in hear(wav, tmp, ep.cfg, db, quiet)]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tries = [t for t in tries if t]
    heard = [w for t in tries for w in t]
    if not heard:
        raise SystemExit("No words heard in that recording. Check that the right microphone was on.")
    say(0.95, "Fitting it in")
    old = ep.words[a: b + 1]
    first, last = pick_take(tries, old)
    ext = "".join(c for c in Path(str(q.get("name", ""))).suffix.lower() if c.isalnum() or c == ".")[:6] or ".mov"
    it = {"id": n, "s": s, "e": min(e, ep.duration), "old": " ".join(w["w"] for w in old), "file": f"fix-{n}{ext}",
          "heard": [{"w": w["w"], "s": round(w["s"], 3), "e": round(w["e"], 3)} for w in heard],
          "a": first, "b": last, "on": False}
    stretch(it, wav)
    dest = library.data_dir(ep.folder) / DIR / it["file"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    library.remove(dest)
    library.move(clip, dest)
    d = ep.read(NAME)
    d.update(next=n + 1, items=[*d.get("items", []), it])
    ep.write(NAME, d)
    return {"ok": True, "id": n}


def change(ep, q: dict) -> dict:
    """{"id", "on"} use it or not, {"id", "a", "b"} use these words of it, {"id", "delete"}."""
    d = ep.read(NAME)
    it = next((x for x in d.get("items", []) if x["id"] == q.get("id")), None)
    if not it:
        raise SystemExit("That recording isn't there any more.")
    if q.get("delete"):
        if any(x["id"] == it["id"] for x in d.get("applied", [])):
            raise SystemExit("It's in your episode. Take it out first and make the episode again.")
        d["items"].remove(it)
        library.remove(library.data_dir(ep.folder) / DIR / it["file"])
        for f in ep.work.glob(f"fix-{it['id']}.*"):
            f.unlink(missing_ok=True)
    elif "a" in q:
        a, b = sorted((int(q["a"]), int(q["b"])))
        if not 0 <= a <= b < len(it["heard"]):
            raise SystemExit("Pick the words to use first.")
        it.update(a=a, b=b)
        stretch(it, sound(library.data_dir(ep.folder) / DIR / it["file"], ep.work, ep.cfg, it["s"], it["id"],
                          say=lambda *_: None))
    if "on" in q:
        it["on"] = bool(q["on"])
        for x in d["items"]:                              # one new recording per spot
            if it["on"] and x is not it and x["s"] < it["e"] and x["e"] > it["s"]:
                x["on"] = False
    ep.write(NAME, d)
    return {"ok": True, "on": [x["id"] for x in d["items"] if x["on"]]}


# ───────────────────────── the shorts ─────────────────────────

def _plan_of(name: str, data: dict, mine: list[dict], st: dict, cfg: dict, duration: float) -> dict:
    """What Claude (or he) asked for when this short was made."""
    picks = sorted(data.get("shorts", []), key=lambda x: -int(x.get("score", 0)))
    picks = [p for p in picks if float(p["start"]) < duration][: S.shorts_target(cfg, duration)]
    for n, sh in enumerate(picks, 1):
        if S.short_name(n, sh) == name:
            return dict(sh)
    own = next((o for o in mine if o.get("file") == name), None)
    if own:
        return dict(own)
    raw = st.get("raw") or [0, 0]
    return {"title": st.get("title") or name[5:-4], "start": raw[0] + 0.12, "end": raw[1] - 0.35}


def stale_shorts(home: Path, words: list[dict], data: dict, mine: list[dict], cfg: dict, duration: float, vid: float,
                 fixes: dict) -> list[tuple[str, dict]]:
    """The shorts whose words change: a line in them was recorded again, or put back."""
    import trim
    sdir, out = Path(home) / "Shorts", []
    if not sdir.is_dir():
        return out
    trim.info(Path(home))                                  # shorts from before 1.10 get their words worked out
    for name in trim.short_files(sdir):
        st = trim.load_state(sdir, name)
        sh = _plan_of(name, data, mine, st, cfg, duration)
        if float(sh["end"]) - float(sh["start"]) < 1:
            continue
        tl = S.short_timeline(sh, words, vid, cfg, fixes)
        want = list(dict.fromkeys(f for f, _, _ in tl["pieces"] if f)) if tl else []
        if tl and want != (st.get("fixes") or []):
            out.append((name, sh))
    return out


def carry_trim(old: dict, new: dict) -> set[int] | None:
    """His trim on a short whose words changed a little: the same words go. None if there's nothing left to do."""
    import trim
    gone = trim.removed_words(old, old.get("cut", []), old.get("a", 0), old.get("b", 10 ** 6))
    x, y = [w["w"] for w in old["words"]], [w["w"] for w in new["words"]]
    out: set[int] = set()
    for op, i1, i2, j1, j2 in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if op == "equal":
            out |= {j1 + i - i1 for i in range(i1, i2) if i in gone}
        elif i2 > i1 and all(i in gone for i in range(i1, i2)):
            out |= set(range(j1, j2))
    return out if out and len(out) < len(y) else None


def redo_shorts(todo: list[tuple[str, dict]], home: Path, out: Path, words: list[dict], src: Path, info: dict,
                clean: Path, work: Path, cfg: dict, cuts: list, fixes: dict) -> dict:
    """Make these shorts again, in place, with his trims carried over. Returns {name: (length, trimmed)}."""
    import own
    import trim
    sdir, done = Path(home) / "Shorts", {}
    for k, (name, sh) in enumerate(todo, 1):
        before = trim.load_state(sdir, name)
        tmp = own.scratch_shorts(out)
        try:
            # render_short reports as short k of len(todo); the file keeps its own name
            if not S.render_short(k, sh, words, src, info, clean, work, tmp, cfg, of=len(todo), cuts=cuts, fixes=fixes,
                                  name=name):
                continue
            own.place(tmp, sdir, name)
        finally:
            shutil.rmtree(tmp.parent, ignore_errors=True)
        done[name] = (sh["_length"], False)
        if before.get("edited"):
            gone = carry_trim(before, trim.load_state(sdir, name))
            r = trim.save(Path(home), name, sorted(gone), 0, 10 ** 6) if gone else {}
            if r.get("ok"):
                done[name] = (r["length"], True)
                S.log(f"  ✓ Kept your trim on {name}")
        try:
            trim.refresh_workdrive(Path(home), sdir, name)
        except OSError:
            pass
    if done:
        trim.refresh_all_txt(sdir)
    return done
