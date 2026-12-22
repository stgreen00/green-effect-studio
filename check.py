#!/usr/bin/env python3
"""Green Effect Studio 1.12: the recording check. Listens to the raw recording before anything else happens and
says, in plain words, whether it's good to publish or worth re-recording.

    check.py VIDEO [SECONDS]      print the result as JSON (for testing)

Checks: distorted (clipped), too quiet, background noise, electrical hum, room echo. The numbers were set with
real speech plus faults of known size (see "Testing" in CLAUDE.md), and lean towards saying nothing: a false
alarm costs him a re-recording.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

BLOCK = 60                       # seconds read at a time, so a long recording never fills the memory
CEILING = 0.985                  # a sample this close to full scale is at the recorder's limit
HOP = 0.01                       # envelope step, seconds


def _stream(ffprobe: str, src: str) -> tuple[int, int, float]:
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                        "stream=sample_rate,channels:format=duration", "-of", "json", str(src)],
                       capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)
    s = d["streams"][0]
    return int(s["sample_rate"]), int(s["channels"]), float(d["format"].get("duration") or 0)


def _clipped_seconds(x, rate: int):
    """Which seconds hit the ceiling again and again. One loud peak is fine; three separate ones aren't."""
    import numpy as np
    out = np.zeros(len(x) // rate + 1, bool)
    for ch in range(x.shape[1]):
        hot = np.abs(x[:, ch]) >= CEILING
        if not hot.any():
            continue
        d = np.diff(np.concatenate(([0], hot.astype(np.int8), [0])))
        a, b = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
        a = a[b - a >= 3]
        if len(a) > 1:                                        # one peak can touch the ceiling twice: count it once
            a = a[np.concatenate(([True], np.diff(a) > rate * 0.002))]
        n = np.bincount(a // rate, minlength=len(out))
        out |= n[: len(out)] >= 3
    return out


def measure(ffmpeg: str, ffprobe: str, src, limit: float | None = None, progress=None) -> dict:
    import numpy as np
    rate, chans, dur = _stream(ffprobe, src)
    dur = min(dur, limit) if limit else dur
    cmd = [ffmpeg, "-v", "error", *(["-t", str(limit)] if limit else []), "-i", str(src), "-map", "0:a:0",
           "-f", "f32le", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    hop, win = int(rate * HOP), int(rate * 0.02)
    f = np.fft.rfftfreq(win, 1 / rate)
    mid = (f >= 500) & (f <= 4000)
    f1 = np.fft.rfftfreq(rate, 1 / rate)[:600]                # 1 s windows: 1 Hz steps, for hum
    lev, env, low, clips, done = [], [], [], [], 0
    try:
        while True:
            raw = p.stdout.read(BLOCK * rate * chans * 4)
            if len(raw) < win * chans * 4:
                break
            x = np.frombuffer(raw[: len(raw) // (chans * 4) * chans * 4], np.float32).reshape(-1, chans)
            clips.append(_clipped_seconds(x, rate)[: max(1, round(len(x) / rate))])
            m = x[:, int(np.argmax((x ** 2).mean(0)))] if chans > 1 else x[:, 0]      # the louder channel
            fr = np.lib.stride_tricks.sliding_window_view(m, win)[::hop]
            lev.append((fr ** 2).mean(1))
            env.append((np.abs(np.fft.rfft(fr * np.hanning(win), axis=1)[:, mid]) ** 2).sum(1))
            for k in range(0, len(m) - rate + 1, rate // 2):
                w = m[k:k + rate]
                if np.abs(w).max() > 1e-5:                    # skip digital silence
                    low.append(np.abs(np.fft.rfft(w * np.hanning(rate))[:600]) ** 2 / (rate * 0.375) ** 2 * 2 / 3)
            done += len(x) / rate
            if progress and dur:
                progress(min(1.0, done / dur))
    finally:
        p.stdout.close()
        p.wait()
    if not lev:
        return {"seconds": 0}
    db = lambda v: 10 * np.log10(np.asarray(v, float) + 1e-12)
    L, E, clip = db(np.concatenate(lev)), db(np.concatenate(env)), np.concatenate(clips)
    top = float(np.percentile(L, 95))
    speech = L > top - 20
    voice = float(np.percentile(L[speech], 50))
    floor = float(np.percentile(L[L > -110], 10)) if (L > -110).any() else -120.0
    out = {"seconds": round(done, 1), "voice_db": round(voice, 1), "floor_db": round(floor, 1),
           "snr": round(voice - floor, 1), "clipped": [int(i) for i in np.flatnonzero(clip)],
           "talking_seconds": round(float(speech.sum()) * HOP, 1)}
    out.update(_hum(np.array(low), f1, voice), **_echo(E))
    return out


def _hum(P, f, voice: float) -> dict:
    """A steady tone at 60 Hz (or 50) and its multiples that never goes away, even between words."""
    import numpy as np
    if len(P) < 20:
        return {"hum_db": None}
    q = np.percentile(P, 10, axis=0)
    best = {"hum_db": None}
    for base in (60, 50):
        found, power = 0, 0.0
        for k in range(1, 6):
            c = base * k
            peak = q[c - 1:c + 2].sum()
            near = np.median(np.concatenate((q[c - 14:c - 4], q[c + 5:c + 15]))) * 3
            if 10 * np.log10((peak + 1e-14) / (near + 1e-14)) >= 12:
                found, power = found + 1, power + peak
        if found >= 2:
            h = round(float(10 * np.log10(power + 1e-14)) - voice, 1)
            if best["hum_db"] is None or h > best["hum_db"]:
                best = {"hum_db": h, "hum_hz": base}
    return best


def _echo(E) -> dict:
    """How fast the sound dies when he stops talking. In a dry room it drops off a cliff; echo makes a tail."""
    import numpy as np
    top = np.percentile(E, 95)
    floor = np.percentile(E, 5)
    S = np.convolve(E, np.ones(3) / 3, "same")
    drops = []
    i, n = 5, len(S) - 30
    while i < n:
        # a word ending: loud now, then falling without coming back up for 200 ms
        if S[i] > top - 12 and S[i] >= S[i + 1] and S[i + 1:i + 21].max() <= S[i] and S[i + 20] < S[i] - 12:
            seg = S[i:i + 25]
            if S[i] - floor > 25:
                a = np.flatnonzero(seg <= S[i] - 5)
                b = np.flatnonzero(seg <= S[i] - 20)
                if len(a):
                    drops.append((b[0] - a[0]) * HOP if len(b) else 0.25)
            i += 20
        else:
            i += 1
    if len(drops) < 12:
        return {"tail_ms": None, "endings": len(drops)}
    return {"tail_ms": round(float(np.percentile(drops, 25)) * 1000), "tail_med": round(float(np.median(drops)) * 1000),
            "endings": len(drops)}


def _at(sec: list, offset: float = 0.0, most: int = 5) -> str:
    """12, 13, 14, 95 → "0:12, 1:35" (seconds in a row count once)."""
    starts = [s for i, s in enumerate(sec) if i == 0 or s - sec[i - 1] > 3]
    t = [f"{int(s + offset) // 60}:{int(s + offset) % 60:02d}" for s in starts[:most]]
    return ", ".join(t) + (f" and {len(starts) - most} more" if len(starts) > most else "")


def judge(m: dict, ai: bool) -> dict:
    """What to tell him. level: ok (good to go), note (usable, worth knowing), redo (re-record if he can)."""
    items = []
    add = lambda level, title, text: items.append({"level": level, "title": title, "text": text})
    if m.get("seconds", 0) < 5 or m.get("talking_seconds", 0) < 3:
        return {"level": "ok", "items": [], "measured": m}
    if m["voice_db"] < -75:
        add("redo", "Almost no sound", "The recording is close to silent. Check that the right microphone was picked.")
        return {"level": "redo", "items": items, "measured": m}
    clips = m.get("clipped") or []
    if len(clips) >= 2:
        many = len(clips) >= 10 or len(clips) > 0.03 * m["talking_seconds"]
        where = "through most of the recording" if len(clips) > 0.5 * m["talking_seconds"] else f"at {_at(clips)}"
        add("redo" if many else "note", "Too loud: the sound is distorted" if many else "A few distorted spots",
            f"Your voice hit the microphone's limit {where}. No cleanup fully repairs that. "
            "Turn the mic level down, or sit a little further back.")
    if m["voice_db"] < -60:
        add("redo", "Very quiet", "Turning it up this much also turns up the hiss. Move the mic closer or raise its level.")
    elif m["voice_db"] < -45:
        add("note", "Quiet recording", "The app turns it up for you. Next time, move the mic closer or raise its level.")
    fixed = "The AI cleanup takes most of this out, so listen to the finished episode before deciding. " if ai else ""
    soft = "note" if ai else "redo"
    if m["snr"] < 9:
        add(soft, "A lot of background noise", fixed + "Next time, turn off fans and heating, and move the mic closer.")
    elif m["snr"] < 16:
        add("note", "Some background noise", fixed + "Next time, turn off fans and heating, and move the mic closer.")
    hum = m.get("hum_db")
    if hum is not None and hum > -35:
        add(soft if hum > -18 else "note", "Electrical hum",
            fixed + "Next time, plug the mic and laptop into another outlet, or run the laptop on battery.")
    tail = m.get("tail_ms")
    if tail is not None and tail >= 80:
        add(soft if tail >= 150 else "note", "Strong room echo" if tail >= 150 else "Some room echo",
            fixed + "Next time, move the mic closer and add soft things to the room (curtains, a rug, cushions).")
    items.sort(key=lambda i: i["level"] != "redo")
    level = "redo" if any(i["level"] == "redo" for i in items) else "note" if items else "ok"
    return {"level": level, "items": items, "measured": m}


if __name__ == "__main__":
    print(json.dumps(measure(os.environ.get("GES_FFMPEG", "ffmpeg"), os.environ.get("GES_FFPROBE", "ffprobe"), sys.argv[1],
                             float(sys.argv[2]) if len(sys.argv) > 2 else None)))
