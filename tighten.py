"""Green Effect Studio 1.13: ums and long pauses in the full episode. Finds them, he ticks what goes, and the episode
is made again without them (studio.py --tighten).

- Normal speech-to-text leaves "um" out (0 of 67 in a test on real speech). So find() listens a second time, in
  pieces of under 30 s, each with a prompt full of ums (50 of 67 found, 46 of 48 right). It only runs when he asks.
- A cut is a time range of the recording [s, e]. Its edges sit at the quietest point next to the neighbouring words.
  An um said in one breath with a word gets `on: false`: listed, but not ticked.
- A pause is a stretch of real silence, never just a gap in the transcript, so a laugh or an untranscribed word stays.
- Studio data/tighten.json = {"cuts": [...], "applied": [[s, e], ...]}. `applied` is what the episode is made with;
  a remake uses it again. Shorts are not affected: they have their own trims.
- 1.14: an edit is (s, e, add, fix). A plain cut has add 0. For a line he recorded again (fixes.py) the range goes and
  `add` seconds of new recording go in at that point. build() makes the list; everything below it takes edits.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import wave
from pathlib import Path

NAME = "tighten.json"
SR = 16000
HOP = 160                       # 10 ms
UMS = {"um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "hmm", "mm"}
PROMPT = ("Um, uh, so, umm, let me think, like, uh, hmm... Okay, um, here's what I'm, uh, thinking. "
          "Er, yeah, uh, um.")
TAIL, LEAD = 0.20, 0.14         # silence kept after the word before a cut and before the word after it
FADE = 0.008


def norm(w: str) -> str:
    return re.sub(r"[^a-z']", "", w.lower())


# ───────────────────────── listening ─────────────────────────

def pcm16k(path, ffmpeg: str, limit: float | None = None):
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", *(["-t", str(limit)] if limit else []), "-i", str(path), "-vn",
                          "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def loudness(x):
    """dB per 10 ms (over 25 ms), and the level below which it counts as silence."""
    import numpy as np
    n = len(x) // HOP
    p = np.convolve(x.astype(np.float64) ** 2, np.ones(400) / 400, "same")[: n * HOP: HOP]
    db = 10 * np.log10(p + 1e-10)
    speech, floor = np.percentile(db, 80), np.percentile(db, 4)
    return db, float(max(speech - 32, min(floor + 0.35 * (speech - floor), speech - 18))), float(speech)


def pieces(x, db) -> list[tuple[int, int]]:
    """Split into pieces of 20-28 s at the quietest spot, so every piece gets the prompt."""
    import numpy as np
    out, a = [], 0
    while a < len(x):
        b = a + 28 * SR
        if b < len(x):
            lo = (a + 20 * SR) // HOP
            b = (lo + int(np.argmin(db[lo: b // HOP]))) * HOP
        out.append((a, min(b, len(x))))
        a = b
    return out


def listen(x, db, cfg: dict, progress=lambda f: None) -> list[dict]:
    """Words with the ums left in."""
    t, words = cfg["transcription"], []
    kw = dict(language=t["language"], word_timestamps=True, initial_prompt=PROMPT, condition_on_previous_text=False)
    try:
        import mlx_whisper

        def run(y):
            for seg in mlx_whisper.transcribe(y, path_or_hf_repo=t["mac_model"], verbose=None, **kw)["segments"]:
                yield from ((w["word"], w["start"], w["end"]) for w in seg.get("words", []))
    except ImportError:
        from faster_whisper import WhisperModel
        model = WhisperModel(t["other_model"], device="auto", compute_type="int8")

        def run(y):
            for seg in model.transcribe(y, beam_size=1, **kw)[0]:
                yield from ((w.word, w.start, w.end) for w in seg.words or [])
    todo = pieces(x, db)
    for n, (a, b) in enumerate(todo):
        length = (b - a) / SR
        for w, s, e in run(x[a:b]):
            if w.strip() and s < length:
                words.append({"w": w.strip(), "s": float(s) + a / SR, "e": min(float(e), length) + a / SR})
        progress((n + 1) / len(todo))
    return words


# ───────────────────────── finding ─────────────────────────

def find_cuts(db, quiet: float, speech: float, words: list[dict], pause: float = 1.2, keep: float = 0.5) -> list[dict]:
    """`words`: from listen(). Returns the cuts in order."""
    import numpy as np
    n, T = len(words), len(db) / 100
    at = lambda t: int(min(max(round(t * 100), 0), len(db) - 1))
    around = lambda i, j: (" ".join(w["w"] for w in words[max(0, i - 5): i]), " ".join(w["w"] for w in words[j: j + 5]))

    def dip(lo: float, hi: float) -> tuple[float, float]:
        """The quietest moment in a window, and how far below speech it is."""
        a, b = at(lo), max(at(hi), at(lo) + 1)
        k = a + int(np.argmin(db[a:b]))
        return k / 100, speech - float(db[k])

    cuts, i = [], 0
    while i < n:
        if norm(words[i]["w"]) not in UMS:
            i += 1
            continue
        j = i
        while j + 1 < n and norm(words[j + 1]["w"]) in UMS and words[j + 1]["s"] - words[j]["e"] < 1.0:
            j += 1
        s, e = words[i]["s"], words[j]["e"]
        before, after = words[i - 1]["e"] if i else 0.0, words[j + 1]["s"] if j + 1 < n else T
        said, i0, i = " ".join(norm(w["w"]) for w in words[i: j + 1]), i, j + 1
        if e - s < 0.06 or e - s > 4 or float(np.max(db[at(s): at(e) + 1])) < quiet:
            continue                                    # nothing audible there: a made-up um
        l, dl = dip(max(before - 0.10, s - 0.35), s + 0.08) if i0 else (0.0, 99.0)
        r, dr = dip(e - 0.08, min(after + 0.08, e + 0.35)) if j + 1 < n else (T, 99.0)
        # silence on either side of the um goes with it, down to a normal gap
        while l - 0.01 > before + TAIL and db[at(l - 0.01)] < quiet:
            l -= 0.01
        while r + 0.01 < after - LEAD and db[at(r + 0.01)] < quiet:
            r += 0.01
        if r - l < 0.08:
            continue
        b, a = around(i0, j + 1)
        cuts.append({"k": "um", "s": round(l, 3), "e": round(r, 3), "say": said, "before": b, "after": a,
                     "on": bool(min(dl, dr) >= 12), "close": bool(min(dl, dr) < 12)})

    silent, k = db < quiet, 0                           # long pauses: real silence only
    starts = [w["s"] for w in words]
    while k < len(db):
        if not silent[k]:
            k += 1
            continue
        k0 = k
        while k < len(db) and silent[k]:
            k += 1
        s, e = k0 / 100, k / 100
        if e - s < pause:
            continue
        if any(c["s"] < e and c["e"] > s and c["on"] for c in cuts):
            continue                                    # that um's cut already takes the silence around it
        j = next((q for q, t in enumerate(starts) if t >= e - 0.3), n)
        b, a = around(j, j)
        l, r = s + keep * 0.6, e - keep * 0.4
        if s < 0.05:
            l = 0.0                                     # the start and end of the recording
        if e > T - 0.05:
            r = T
        cuts.append({"k": "pause", "s": round(l, 3), "e": round(r, 3), "say": f"{e - s:.1f} s", "before": b, "after": a,
                     "on": True})
    cuts.sort(key=lambda c: c["s"])
    for q, c in enumerate(cuts):
        c["id"] = q
    return cuts


def words_in(words: list[dict], s: float, e: float) -> tuple[int, int] | None:
    """First and last word of a stretch of the recording."""
    inside = [i for i, w in enumerate(words) if s - 0.02 <= w["s"] and w["e"] <= e + 0.02]
    return (inside[0], inside[-1]) if inside else None


def edges(words: list[dict], p: int, q: int, quietest=None) -> tuple[float, float]:
    """The cut that takes out words p to q: from the middle of the gap before them to the middle of the gap after
    (as in trim.py). Where he runs the words together, quietest(lo, hi) finds the best moment in between."""
    left, right = 0.0, words[q]["e"] + 0.3
    if p:
        b, w = words[p - 1], words[p]
        left = min((b["e"] + w["s"]) / 2, b["e"] + TAIL + 0.05)
        if quietest and w["s"] - b["e"] < 0.3:
            left = quietest(max(b["e"] - 0.08, (b["s"] + b["e"]) / 2), min(w["s"] + 0.05, (w["s"] + w["e"]) / 2))
    if q + 1 < len(words):
        w, a = words[q], words[q + 1]
        right = max((w["e"] + a["s"]) / 2, a["s"] - LEAD - 0.01)
        if quietest and a["s"] - w["e"] < 0.3:
            right = quietest(max(w["e"] - 0.05, (w["s"] + w["e"]) / 2), min(a["s"] + 0.08, (a["s"] + a["e"]) / 2))
    return round(left, 3), round(right, 3)


def quiet_spot(path, ffmpeg: str):
    """quietest(lo, hi) for edges(), listening to this sound file."""
    import numpy as np

    def find(lo: float, hi: float) -> float:
        a = max(0.0, lo - 0.05)
        raw = subprocess.run([ffmpeg, "-v", "error", "-ss", f"{a:.3f}", "-t", f"{hi - a + 0.05:.3f}", "-i", str(path),
                              "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"], capture_output=True).stdout
        x = np.frombuffer(raw, np.float32).astype(np.float64)
        i, j = int((lo - a) * SR), int((hi - a) * SR)
        if hi <= lo or len(x) < j:
            return (lo + hi) / 2
        p = np.convolve(x ** 2, np.ones(320) / 320, "same")[i:j]
        return lo + int(np.argmin(p)) / SR
    return find


# ───────────────────────── applying ─────────────────────────

def load(work: Path) -> dict:
    try:
        d = json.loads((Path(work) / NAME).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save(path: Path, d: dict) -> None:
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def merge(ranges, end: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in sorted((max(0.0, float(a)), min(end, float(b))) for a, b in ranges):
        if e - s < 0.04:
            continue
        if out and s - out[-1][1] < 0.04:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def edit(x) -> tuple[float, float, float, str]:
    return float(x[0]), float(x[1]), float(x[2]) if len(x) > 2 else 0.0, str(x[3]) if len(x) > 3 else ""


def build(cuts, fixes, end: float) -> list[tuple[float, float, float, str]]:
    """Everything that changes in the episode, in order and never overlapping. fixes: (s, e, add, fix). A new
    recording of a line that's cut anyway isn't used."""
    cuts, use = merge(cuts, end), []
    for f in sorted(edit(x) for x in fixes):
        if not any(s <= f[0] + 0.05 and e >= f[1] - 0.05 for s, e in cuts) and (not use or f[0] >= use[-1][1]):
            use.append(f)
    out = list(use)
    for s, e in cuts:
        for fs, fe, *_ in use:                          # what's left of a cut around the fixes
            if fe <= s or fs >= e:                      # (and no sliver of a frame between the two)
                s, e = fe if 0 <= s - fe < 0.04 else s, fs if 0 <= fs - e < 0.04 else e
                continue
            if fs - s >= 0.04:
                out.append((s, fs, 0.0, ""))
            s = fe
        if e - s >= 0.04:
            out.append((s, e, 0.0, ""))
    return sorted(out)


def removed(cuts) -> float:
    """How much shorter the episode gets (below 0: longer)."""
    return sum(e - s - add for s, e, add, _ in map(edit, cuts))


def new_time(t: float, cuts) -> float:
    """Where a moment of the recording ends up. Inside a line that was recorded again: about the same spot in it."""
    out = t
    for s, e, add, _ in map(edit, cuts):
        if t >= e:
            out -= e - s - add
        elif t > s:
            out -= (t - s) * (1 - add / (e - s))
    return out


def old_time(t: float, cuts) -> float:
    """The other way: the moment of the recording that ends up at t."""
    at = 0.0                                            # t on the new timeline; walk the edits in order
    for s, e, add, _ in map(edit, cuts):
        start = s - at
        if t <= start:
            break
        if t < start + add:
            return s + (t - start) * (e - s) / add
        at += e - s - add
    return t + at


def retime(words: list[dict], cuts, said: dict | None = None) -> list[dict]:
    """The words left after the edits, on the new timeline (for captions, SRT, chapters). said: {fix: its words, from
    the start of the new recording}."""
    if not cuts:
        return words
    cuts, out = [edit(c) for c in cuts], []
    for w in words:
        # Speech-to-text stretches a word over the um next to it, so a word goes only if it's (nearly) all inside a cut.
        gone = [max(0.0, min(w["e"], e) - max(w["s"], s)) for s, e, _, _ in cuts]
        if sum(gone) > 0.8 * (w["e"] - w["s"]):
            continue
        s, e = w["s"], w["e"]
        for (cs, ce, add, _), g in zip(cuts, gone):
            if g and add:                               # a word that sticks out of a replaced line stays outside it
                s, e = (s, max(cs, s + 0.05)) if s < cs else (min(ce, e - 0.05), e)
        s, e = new_time(s, cuts), new_time(e, cuts)
        out.append({**w, "s": s, "e": max(e, s + 0.05)})
    for s, _, add, fix in cuts:
        at = new_time(s, cuts)
        out += [{**w, "s": at + w["s"], "e": at + min(w["e"], add)} for w in (said or {}).get(fix, [])]
    out.sort(key=lambda w: w["s"])
    return out


def video_filter(cuts) -> str:
    """Drops the frames inside the cuts and closes the gaps by exactly the same amount as cut_wav, so sound and
    picture can't drift apart, however many cuts there are. For a line recorded again it leaves a hole of just the
    right length (studio.edit_video fills it)."""
    cuts = [edit(c) for c in cuts]
    gone = "+".join(f"between(t,{s:.4f},{e:.4f})" for s, e, _, _ in cuts)
    shift = "+".join(f"gte(T,{e:.4f})*({e - s - add:.4f})" for s, e, add, _ in cuts)
    return f"select='not({gone})',setpts='PTS-({shift})/TB'"


def cut_wav(src: Path, dst: Path, cuts, clips: dict | None = None) -> Path:
    """clips: {fix: (its wav, where in it to start)}, in the same format as src."""
    import numpy as np
    clips = clips or {}
    with wave.open(str(src)) as r, wave.open(str(dst), "wb") as w:
        w.setparams(r.getparams())
        sr, ch, total = r.getframerate(), r.getnchannels(), r.getnframes()
        n = int(FADE * sr)
        ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]

        def copy(f, a: int, b: int, fade_in: bool, fade_out: bool) -> int:
            b = min(b, f.getnframes())
            if b <= a:
                return 0
            f.setpos(a)
            pos = a
            while pos < b:
                size = min(b - pos, sr * 30)
                if 0 < b - pos - size < n:
                    size = b - pos
                y = np.frombuffer(f.readframes(size), np.int16).reshape(-1, ch)
                if len(y) == 0:
                    break
                first, last = fade_in and pos == a, fade_out and pos + size >= b
                if len(y) >= n and (first or last):
                    y = y.astype(np.float32)
                    if first:
                        y[:n] *= ramp
                    if last:
                        y[-n:] *= ramp[::-1]
                    y = y.astype(np.int16)
                w.writeframes(y.tobytes())
                pos += size
            return pos - a

        at = 0
        for s, e, add, fix in map(edit, cuts):
            copy(r, at, round(s * sr), at > 0, True)
            at = round(e * sr)
            if add:
                f, start = clips[fix]
                want = round(add * sr)
                with wave.open(str(f)) as c:
                    if (c.getframerate(), c.getnchannels()) != (sr, ch):
                        raise ValueError(f"{f}: not the same kind of sound file as {src}")
                    got = copy(c, round(start * sr), round(start * sr) + want, True, True)
                w.writeframes(b"\0" * (want - got) * ch * 2)
        copy(r, at, total, at > 0, False)
    return dst


def chapters(chs: list[dict], cuts, end: float) -> list[dict]:
    """1.14: the chapters that still have something in them (YouTube wants at least 10 seconds each)."""
    chs = sorted(chs, key=lambda c: c["start"])
    if not cuts:
        return chs
    out = []
    for k, c in enumerate(chs):
        stop = chs[k + 1]["start"] if k + 1 < len(chs) else end
        left = new_time(stop, cuts) - new_time(c["start"] if k else 0.0, cuts)
        if left >= min(10.0, 0.9 * (stop - c["start"])):
            out.append(c)
    return out or chs[:1]
