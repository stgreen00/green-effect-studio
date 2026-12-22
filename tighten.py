"""Green Effect Studio 1.13: ums and long pauses in the full episode. Finds them, he ticks what goes, and the episode
is made again without them (studio.py --tighten).

- Normal speech-to-text leaves "um" out (0 of 67 in a test on real speech). So find() listens a second time, in
  pieces of under 30 s, each with a prompt full of ums (50 of 67 found, 46 of 48 right). It only runs when he asks.
- A cut is a time range of the recording [s, e]. Its edges sit at the quietest point next to the neighbouring words.
  An um said in one breath with a word gets `on: false`: listed, but not ticked.
- A pause is a stretch of real silence, never just a gap in the transcript, so a laugh or an untranscribed word stays.
- Studio data/tighten.json = {"cuts": [...], "applied": [[s, e], ...]}. `applied` is what the episode is made with;
  a remake uses it again. Shorts are not affected: they have their own trims.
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


def line_cut(words: list[dict], s: float, e: float) -> tuple[float, float]:
    """A whole line, from the middle of the gap before it to the middle of the gap after it (as in trim.py)."""
    inside = [i for i, w in enumerate(words) if s - 0.02 <= w["s"] and w["e"] <= e + 0.02]
    if not inside:
        return s, e
    p, q = inside[0], inside[-1]
    left = min((words[p - 1]["e"] + words[p]["s"]) / 2, words[p - 1]["e"] + 0.25) if p else 0.0
    right = max((words[q]["e"] + words[q + 1]["s"]) / 2, words[q + 1]["s"] - 0.15) if q + 1 < len(words) \
        else words[q]["e"] + 0.3
    return round(left, 3), round(right, 3)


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


def removed(cuts) -> float:
    return sum(e - s for s, e in cuts)


def new_time(t: float, cuts) -> float:
    """Where a moment of the recording ends up once the cuts are out."""
    return t - sum(min(t, e) - s for s, e in cuts if t > s)


def retime(words: list[dict], cuts) -> list[dict]:
    """The words left after the cuts, on the new timeline (for captions, SRT, chapters)."""
    if not cuts:
        return words
    out = []
    for w in words:
        # Speech-to-text stretches a word over the um next to it, so a word goes only if it's (nearly) all inside a cut.
        inside = sum(max(0.0, min(w["e"], e) - max(w["s"], s)) for s, e in cuts)
        if inside > 0.8 * (w["e"] - w["s"]):
            continue
        s, e = new_time(w["s"], cuts), new_time(w["e"], cuts)
        out.append({**w, "s": s, "e": max(e, s + 0.05)})
    return out


def video_filter(cuts) -> str:
    """Drops the frames inside the cuts and closes the gaps by exactly the same amount as cut_wav, so sound and
    picture can't drift apart, however many cuts there are."""
    gone = "+".join(f"between(t,{s:.4f},{e:.4f})" for s, e in cuts)
    shift = "+".join(f"gte(T,{e:.4f})*{e - s:.4f}" for s, e in cuts)
    return f"select='not({gone})',setpts='PTS-({shift})/TB'"


def cut_wav(src: Path, dst: Path, cuts) -> Path:
    import numpy as np
    with wave.open(str(src)) as r, wave.open(str(dst), "wb") as w:
        w.setparams(r.getparams())
        sr, ch, total, at = r.getframerate(), r.getnchannels(), r.getnframes(), 0
        keep = []
        for s, e in cuts:
            keep.append((at, round(s * sr)))
            at = round(e * sr)
        keep.append((at, total))
        n = int(FADE * sr)
        ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
        for a, b in keep:
            b = min(b, total)
            if b <= a:
                continue
            r.setpos(a)
            pos = a
            while pos < b:
                size = min(b - pos, sr * 30)
                if 0 < b - pos - size < n:
                    size = b - pos
                y = np.frombuffer(r.readframes(size), np.int16).reshape(-1, ch)
                if len(y) == 0:
                    break
                if len(y) >= n and ((pos == a and a) or (pos + size >= b and b < total)):
                    y = y.astype(np.float32)
                    if pos == a and a:
                        y[:n] *= ramp
                    if pos + size >= b and b < total:
                        y[-n:] *= ramp[::-1]
                    y = y.astype(np.int16)
                w.writeframes(y.tobytes())
                pos += size
    return dst
