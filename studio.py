#!/usr/bin/env python3
"""Green Effect Studio: drop in a podcast recording, get a finished episode + shorts.

Usage:
    studio.py VIDEO [--out FOLDER] [--episode-only | --shorts-only] [--replan] [--preview SECONDS]
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import library
import tighten

APP = Path(__file__).resolve().parent
ASSETS = APP / "assets"
FONTS = ASSETS / "fonts"
MODELS = ASSETS / "models"
_BIN = APP / "bin"
FFMPEG = os.environ.get("GES_FFMPEG") or (str(_BIN / "ffmpeg") if (_BIN / "ffmpeg").exists() else "ffmpeg")
FFPROBE = os.environ.get("GES_FFPROBE") or (str(_BIN / "ffprobe") if (_BIN / "ffprobe").exists() else "ffprobe")
IS_MAC = platform.system() == "Darwin"
# 1.5.0: libraries that call plain "ffmpeg" (mlx-whisper did) must find the app's own copy in bin/.
for _tool in (FFMPEG, FFPROBE):
    if os.path.isabs(_tool) and os.path.dirname(_tool) not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = os.path.dirname(_tool) + os.pathsep + os.environ.get("PATH", "")


# ───────────────────────── progress (read by progress.py) ─────────────────────────

STEPS = ["Clean up audio", "Transcribe", "Pick shorts + show notes", "Full episode", "Shorts"]


class Status:
    """Writes a small JSON file that the progress window polls. A no-op unless GES_STATUS is set."""

    def __init__(self) -> None:
        p = os.environ.get("GES_STATUS")
        self.path = Path(p) if p else None
        self.d: dict = {}
        self._last = 0.0
        self.span = (0.0, 1.0)     # part of the current step that progress() fills (1.8: AI cleanup + finishing)
        if self.path and self.path.exists():
            try:
                self.d = json.loads(self.path.read_text())
            except ValueError:
                self.d = {}

    def set(self, force: bool = True, **kw) -> None:
        self.d.update(kw)
        if not self.path:
            return
        now = time.time()
        if not force and now - self._last < 1.0:
            return
        self._last = now
        self.d["updated"] = now
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.d))
            tmp.replace(self.path)
        except OSError:
            pass  # progress is nice to have; never let it stop a render

    def step(self, n: int, detail: str = "") -> None:
        done = self.d.get("step_times", {})
        done[str(n)] = time.time()
        self.span = (0.0, 1.0)
        self.set(step=n, step_name=(self.d.get("steps") or STEPS)[n - 1], progress=0.0, detail=detail, step_times=done)

    def progress(self, frac: float, detail: str | None = None) -> None:
        lo, hi = self.span
        kw = {"progress": round(min(max(lo + (hi - lo) * frac, 0.0), 1.0), 4)}
        if detail is not None:
            kw["detail"] = detail
        self.set(force=detail is not None, **kw)


STATUS = Status()


# ───────────────────────── helpers ─────────────────────────

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    if msg.startswith("━━") and IS_MAC and os.environ.get("GES_NOTIFY"):
        text = msg.strip("━ ").replace('"', "'")
        subprocess.run(["osascript", "-e", f'display notification "{text}" with title "Green Effect Studio"'],
                       capture_output=True)


def ff(args: list, cwd: Path | None = None, capture: bool = False, total: float | None = None,
       span: tuple[float, float] = (0.0, 1.0)) -> str:
    """Run ffmpeg. With total (seconds of output), report progress into span of the current step."""
    cmd = [FFMPEG, "-hide_banner", "-y"]
    cmd += ["-loglevel", "info"] if capture else ["-loglevel", "error", "-stats"]
    if total:
        cmd += ["-progress", "pipe:1"]
    cmd += [str(a) for a in args]
    err = tempfile.TemporaryFile(mode="w+") if capture else None
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE if total else None, stderr=err, text=True)
    if total:
        lo, hi = span
        for line in p.stdout:
            if line.startswith("out_time_us="):
                try:
                    STATUS.progress(lo + (hi - lo) * int(line.split("=", 1)[1]) / 1e6 / total)
                except ValueError:
                    pass  # "N/A" before the first frame
    rc = p.wait()
    text = ""
    if err:
        err.seek(0)
        text = err.read()
        err.close()
    if rc:
        raise SystemExit(f"\nffmpeg failed ({rc}).\n{text[-1500:]}\nCommand: {' '.join(cmd)[:800]}")
    if total:
        STATUS.progress(span[1])
    return text


def probe(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise SystemExit("That file has no video track.")
    if not any(s["codec_type"] == "audio" for s in d["streams"]):
        raise SystemExit("That file has no audio track.")
    num, den = (v.get("r_frame_rate") or "30/1").split("/")
    return {"duration": float(d["format"]["duration"]), "width": int(v["width"]),
            "height": int(v["height"]), "fps": float(num) / float(den or 1),
            "rate": v.get("r_frame_rate") or "30/1", "vcodec": v.get("codec_name", "")}


_ENCODERS: str | None = None


def venc(height: int) -> list:
    """Hardware H.264 on a Mac, x264 elsewhere."""
    global _ENCODERS
    if _ENCODERS is None:
        _ENCODERS = subprocess.run([FFMPEG, "-hide_banner", "-encoders"],
                                   capture_output=True, text=True).stdout
    if IS_MAC and "h264_videotoolbox" in _ENCODERS:
        rate = "40M" if height > 1440 else "14M" if height > 720 else "6M"
        return ["-c:v", "h264_videotoolbox", "-b:v", rate, "-profile:v", "high", "-allow_sw", "1"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]


def ass_color(hex_color: str, opacity: float = 1.0) -> str:
    h = hex_color.lstrip("#")
    alpha = round((1 - opacity) * 255)
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper().replace("&H", "&H")


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def mmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"


def ass_escape(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r"[^\w\s\-'&,!?]", "", text).strip()
    return re.sub(r"\s+", " ", text)[:limit].strip() or "Short"


# ───────────────────────── 1. audio ─────────────────────────

# Audio profiles. "PREGAIN" is replaced with the gain that brings the raw voice to -23 LUFS first, so the
# level-sensitive stages (noise removal, compression) behave the same whatever the mic level (1.6.0).
AUDIO_PROFILES = {
    "classic": lambda nr: ["highpass=f=70"] + (["arnndn=m=sh.rnnn:mix=0.85"] if nr else []) + [
        "equalizer=f=220:t=q:w=1.0:g=-2",                   # less boxy/muddy
        "equalizer=f=3200:t=q:w=1.4:g=2",                   # presence / clarity
        "treble=g=1.5:f=9000",                              # a little air
        "deesser=i=0.3",
        "acompressor=threshold=-20dB:ratio=3:attack=10:release=150:makeup=2"],
    # 1.4.0: closer to Riverside Magic Audio. Strong: on a distant mic it can sound processed or "tunnel"-like.
    "crisp": lambda nr: ["highpass=f=80:poles=2"] + ([
        "afftdn=nr=12:nf=-42:tn=1",                         # steady room noise, tracked
        "arnndn=m=sh.rnnn:mix=1.0",                         # speech-trained noise removal
        "agate=threshold=0.012:ratio=2.5:attack=4:release=180:range=0.25:knee=4"] if nr else []) + [
        "equalizer=f=120:t=q:w=1.0:g=1.5",                  # warmth
        "equalizer=f=300:t=q:w=1.2:g=-3",                   # less boxy
        "equalizer=f=4500:t=q:w=1.2:g=3",                   # presence, clarity
        "highshelf=f=10000:g=2.5",                          # air
        "deesser=i=0.45:f=0.55",
        "acompressor=threshold=-24dB:ratio=4:attack=5:release=120:knee=4:makeup=3",
        "alimiter=limit=0.9:attack=3:release=50"],
    # 1.6.0: lighter noise removal blended with the real voice (no underwater sound), less boxiness,
    # gentle compression that doesn't lift the room echo between words.
    "natural": lambda nr: ["volume=PREGAIN", "highpass=f=80:poles=2"] + ([
        "afftdn=nr=10:nf=-50:tn=1",
        "arnndn=m=sh.rnnn:mix=0.6"] if nr else []) + [
        "equalizer=f=180:t=q:w=1.0:g=1",                    # body
        "equalizer=f=400:t=q:w=1.0:g=-3.5",                 # the boxy "tunnel" range
        "equalizer=f=3000:t=q:w=1.2:g=2.5",                 # clarity
        "highshelf=f=8000:g=2",                             # air
        "deesser=i=0.3:f=0.5",
        "acompressor=threshold=-26dB:ratio=2.5:attack=15:release=200:knee=6:makeup=2",
        "alimiter=limit=0.95:attack=5:release=80"],
    # 1.6.0: the least processing: rumble filter, a little noise removal, a touch of clarity.
    "light": lambda nr: ["volume=PREGAIN", "highpass=f=70"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "equalizer=f=400:t=q:w=1.0:g=-2",
        "equalizer=f=3000:t=q:w=1.2:g=1.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    # 1.6.1: Stephen picked "light" but found it had almost no bass. Same light cleanup plus more warmth
    # (100-250 Hz), with the boxy 400 Hz range held at or below the raw mic. About +2.5 / +4 / +5.5 dB.
    "light_warm": lambda nr: ["volume=PREGAIN", "highpass=f=60"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "equalizer=f=150:t=q:w=0.9:g=3.5",
        "equalizer=f=400:t=q:w=1.2:g=-2",
        "equalizer=f=3000:t=q:w=1.2:g=1.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "light_warmer": lambda nr: ["volume=PREGAIN", "highpass=f=55"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "equalizer=f=150:t=q:w=0.9:g=6",
        "equalizer=f=400:t=q:w=1.2:g=-2.5",
        "equalizer=f=3000:t=q:w=1.2:g=1.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "light_full": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "equalizer=f=140:t=q:w=0.9:g=8",
        "equalizer=f=400:t=q:w=1.2:g=-3",
        "equalizer=f=3000:t=q:w=1.2:g=1",
        "highshelf=f=7000:g=-2.5",                          # softer top
        "acompressor=threshold=-30dB:ratio=1.8:attack=20:release=250:knee=8:makeup=1.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    # 1.6.2: round 2 "all sound the same, needs more bass and more deep". Big steps vs light:
    # about +6 / +10 / +14 dB at 60-120 Hz, a darker top end, 400 Hz cut so 250-500 Hz stays within
    # about 1 dB of the raw mic (the boxy "tunnel" range).
    "deep": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "lowshelf=f=220:g=7",
        "equalizer=f=400:t=q:w=1.2:g=-3.5",
        "highshelf=f=5000:g=-2.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "deeper": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "lowshelf=f=200:g=9",
        "equalizer=f=100:t=q:w=1:g=2",
        "equalizer=f=400:t=q:w=1.2:g=-4",
        "highshelf=f=5000:g=-3.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "deepest": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "lowshelf=f=220:g=12",
        "equalizer=f=100:t=q:w=1:g=3",
        "equalizer=f=400:t=q:w=1.4:g=-6",
        "highshelf=f=4500:g=-5",
        "alimiter=limit=0.95:attack=5:release=80"],
    # 1.6.3: round 3 he picked "deepest", "still a little bit more bass". On top of deepest, measured at
    # 60-120 Hz: about +2.5 / +5.5 / +9 dB; deepest_low puts the extra lower (90 Hz, chest) and less at 120-250.
    "deepest_3": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",                                      # headroom for the bass boost (loudnorm restores the level)
        "lowshelf=f=220:g=15",
        "equalizer=f=100:t=q:w=1:g=3",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "highshelf=f=4500:g=-5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "deepest_6": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",                                      # headroom for the bass boost (loudnorm restores the level)
        "lowshelf=f=220:g=18",
        "equalizer=f=100:t=q:w=1:g=4",
        "equalizer=f=400:t=q:w=1.4:g=-8",
        "highshelf=f=4500:g=-5.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "deepest_9": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",                                      # headroom for the bass boost (loudnorm restores the level)
        "lowshelf=f=220:g=21",
        "equalizer=f=100:t=q:w=1:g=5",
        "equalizer=f=400:t=q:w=1.4:g=-9.5",
        "highshelf=f=4500:g=-6",
        "alimiter=limit=0.95:attack=5:release=80"],
    "deepest_low": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",                                      # headroom for the bass boost (loudnorm restores the level)
        "lowshelf=f=220:g=14",
        "equalizer=f=90:t=q:w=1:g=7",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "highshelf=f=4500:g=-5",
        "alimiter=limit=0.95:attack=5:release=80"],
    # 1.6.4: round 4 he picked deepest_low ("bass is definitely better") but "my voice has to come out more,
    # still sounds like a tunnel". deepest_low's top end is about 9 dB darker than a clean voice (echo lab),
    # so these keep its bass and restore clarity: cut 700 Hz (cupped/boxy), lift 3 kHz (presence).
    # The forward ones add gentle 2.5:1 levelling, which lifts room echo about 2 dB; _room wins most of it
    # back with stronger noise removal and a soft gate.
    "chest_clear": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",
        "lowshelf=f=220:g=14",
        "equalizer=f=90:t=q:w=1:g=7",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "equalizer=f=700:t=q:w=1.2:g=-3",
        "equalizer=f=3000:t=q:w=1.2:g=3",
        "highshelf=f=6000:g=-1.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "chest_clearer": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",
        "lowshelf=f=220:g=14",
        "equalizer=f=90:t=q:w=1:g=7",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "equalizer=f=700:t=q:w=1.2:g=-4.5",
        "equalizer=f=3000:t=q:w=1.2:g=5",
        "highshelf=f=7000:g=1",
        "deesser=i=0.3:f=0.5",
        "alimiter=limit=0.95:attack=5:release=80"],
    "chest_forward": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "volume=-6dB",
        "lowshelf=f=220:g=14",
        "equalizer=f=90:t=q:w=1:g=7",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "equalizer=f=700:t=q:w=1.2:g=-4.5",
        "equalizer=f=3000:t=q:w=1.2:g=5",
        "highshelf=f=7000:g=1",
        "deesser=i=0.3:f=0.5",
        "acompressor=threshold=-26dB:ratio=2.5:attack=10:release=150:knee=6:makeup=2",
        "alimiter=limit=0.95:attack=5:release=80"],
    "chest_forward_room": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.7"] + ["agate=threshold=0.02:ratio=2:attack=5:release=150:range=0.4:knee=6"] if nr else []) + [
        "volume=-6dB",
        "lowshelf=f=220:g=14",
        "equalizer=f=90:t=q:w=1:g=7",
        "equalizer=f=400:t=q:w=1.4:g=-6.5",
        "equalizer=f=700:t=q:w=1.2:g=-4.5",
        "equalizer=f=3000:t=q:w=1.2:g=5",
        "highshelf=f=7000:g=1",
        "deesser=i=0.3:f=0.5",
        "acompressor=threshold=-26dB:ratio=2.5:attack=10:release=150:knee=6:makeup=2",
        "alimiter=limit=0.95:attack=5:release=80"],
    # Deep plus radio-style levelling: fuller and more even, consonants a bit more forward.
    "radio": lambda nr: ["volume=PREGAIN", "highpass=f=50"] + (["arnndn=m=sh.rnnn:mix=0.4"] if nr else []) + [
        "lowshelf=f=200:g=9",
        "equalizer=f=400:t=q:w=1.2:g=-4",
        "equalizer=f=2500:t=q:w=1.2:g=1",
        "highshelf=f=6000:g=-4",
        "acompressor=threshold=-28dB:ratio=3:attack=15:release=200:knee=6:makeup=2",
        "alimiter=limit=0.95:attack=5:release=80"],
    "original": lambda nr: [],
}


def audio_chain(profile: str, a: dict) -> list:
    make = AUDIO_PROFILES.get(profile) or AUDIO_PROFILES["classic"]
    return make(a.get("noise_reduction", True))


def raw_loudness(src: Path, limit: float | None, dur: float | None, span=(0.0, 0.2)) -> float:
    lim = ["-t", limit] if limit else []
    err = ff(lim + ["-i", src, "-vn", "-af", "loudnorm=print_format=json", "-f", "null", "-"],
             capture=True, total=dur, span=span)
    v = float(json.loads(err[err.rfind("{"): err.rfind("}") + 1])["input_i"])
    return v if v > -70 else -23.0      # silence: no gain


def clean_audio(src: Path, work: Path, cfg: dict, limit: float | None, dur: float | None = None) -> Path:
    out, keyf = work / "clean.wav", work / "clean.key"
    a = cfg["audio"]
    source, ai_key = src, None
    if a.get("profile") == "custom":
        use_ai, ai_fail = ai_on(a), ""
        if use_ai:
            STATUS.span = (0.0, 0.8)
            try:
                source = ai_voice(src, work, limit, dur)
                ai_key = AI_MODEL
            except Exception as e:          # never lose the episode over it: fall back to the regular sound
                use_ai, ai_fail, source = False, str(e)[-200:], src
                log(f"AI cleanup didn't work ({ai_fail}) — using your regular sound.")
            STATUS.span = (0.8, 1.0)
        STATUS.progress(0.0, "Checking this recording and picking the sound")
        info = probe(src)
        win = _lab_window({"duration": min(info["duration"], limit or info["duration"])}) if use_ai else None
        rec, notes = recommend_sound(src, info, a, ai=use_ai, asrc=source if use_ai else None, window=win)
        if use_ai:
            notes.insert(0, "AI cleanup: background noise and room echo removed.")
        if ai_fail:
            notes.insert(0, "AI cleanup didn't work this time, so your regular sound was used.")
        for n in notes:
            log(f"Sound: {n}")
        (work / "sound.json").write_text(json.dumps({"sound": rec, "notes": notes, "ai": use_ai}))
        STATUS.set(sound=rec, sound_notes=notes, ai=use_ai)
        chain = custom_chain(rec, False if use_ai else a.get("noise_reduction", True))
    else:
        chain = audio_chain(a.get("profile", "classic"), a)
    # 1.6.1: reuse only if made with the same settings (before, a new profile kept the old cached sound).
    key = json.dumps({"profile": a.get("profile", "classic"), "chain": chain, "lufs": a["target_lufs"],
                      "tp": a["true_peak"], "limit": limit, "ai": ai_key}, sort_keys=True)
    if out.exists() and keyf.exists() and keyf.read_text() == key:
        log("Audio already cleaned with these settings — reusing.")
        STATUS.span = (0.0, 1.0)
        return out
    if out.exists():
        log("Sound settings changed — cleaning the audio again.")
    log(f"Audio profile: {a.get('profile', 'classic')}{' + AI cleanup' if ai_key else ''}")
    keyf.unlink(missing_ok=True)
    _finish_audio(source, out, chain, a, limit, dur)
    STATUS.span = (0.0, 1.0)
    keyf.write_text(key)
    return out


def _finish_audio(src: Path, out: Path, chain: list, a: dict, limit: float | None,
                  dur: float | None = None, quiet: bool = False) -> Path:
    lim = ["-t", limit] if limit else []
    target = f"I={a['target_lufs']}:TP={a['true_peak']}:LRA=11"
    p0 = 0.0
    if any("PREGAIN" in c for c in chain):
        if not quiet:
            STATUS.progress(0.0, "Checking your mic level")
        gain = max(-30.0, min(30.0, -23.0 - raw_loudness(src, limit, dur)))
        chain = [c.replace("PREGAIN", f"{gain:.1f}dB") for c in chain]
        p0 = 0.2
    if not quiet:
        log("Cleaning audio (noise removal, EQ, compression) — measuring loudness…")
        STATUS.progress(p0, "Measuring loudness")
    err = ff(lim + ["-i", src, "-vn", "-af", ",".join(chain + [f"loudnorm={target}:print_format=json"]),
                    "-f", "null", "-"], cwd=MODELS, capture=True, total=None if quiet else dur,
             span=(p0, p0 + (1 - p0) / 2))
    m = json.loads(err[err.rfind("{"): err.rfind("}") + 1])
    norm = (f"loudnorm={target}:measured_I={m['input_i']}:measured_TP={m['input_tp']}"
            f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
            f":offset={m['target_offset']}:linear=true")
    if not quiet:
        log(f"Loudness was {m['input_i']} LUFS → setting to {a['target_lufs']} LUFS.")
        STATUS.progress(p0 + (1 - p0) / 2, "Removing noise and setting loudness")
    ff(lim + ["-i", src, "-vn", "-af", ",".join(chain + [norm]),
              "-ar", 48000, "-ac", 2, "-c:a", "pcm_s16le", out], cwd=MODELS,
       total=None if quiet else dur, span=(p0 + (1 - p0) / 2, 1.0))
    return out


# Round 1 (1.6.0) light beat crisp/classic/natural. Round 2 (1.6.1) light_warm/warmer/full "all the same".
# Round 3 (1.6.2) deepest. Round 4 (1.6.3) deepest_low (chest). Round 5 (1.6.4): same bass, voice forward.
SOUND_TEST = [("1 - Deepest + chest (what you have now)", "deepest_low", "Your current sound, for comparison."),
              ("2 - Chest + clear", "chest_clear", "Same bass, a clearer voice: less boxy, more presence."),
              ("3 - Chest + clearer", "chest_clearer", "Same bass, much clearer voice."),
              ("4 - Chest + forward", "chest_forward", "Clearer, plus gentle levelling that brings your voice up front."),
              ("5 - Chest + forward, less room", "chest_forward_room", "Like 4, with a bit more room sound removed between words.")]


def sound_test(src: Path, info: dict, out: Path, work: Path, cfg: dict, seconds: float = 40.0) -> Path:
    """Same stretch of the episode in each audio profile, all at the same loudness, to pick by ear."""
    dur = info["duration"]
    length = min(seconds, dur)
    start = max(0.0, min(dur * 0.35, dur - length))
    tdir = out / "Sound test"
    tdir.mkdir(exist_ok=True)
    for old in tdir.glob("*.wav"):
        old.unlink()
    clip = work / "soundtest_src.wav"
    STATUS.progress(0.02, "Cutting 40 seconds from the middle of the episode")
    ff(["-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", src, "-vn", "-ac", 2, "-ar", 48000,
        "-c:a", "pcm_s16le", clip])
    a = cfg["audio"]
    for i, (label, prof, _) in enumerate(SOUND_TEST):
        STATUS.progress(0.05 + 0.95 * i / len(SOUND_TEST), f"Making “{label[4:]}”")
        log(f"Sound test: {label}")
        _finish_audio(clip, tdir / f"{label}.wav", audio_chain(prof, a), a, None, length, quiet=True)
    clip.unlink(missing_ok=True)
    (tdir / "Read me.txt").write_text(
        f"Sound test for {src.name}\n"
        f"The same {length:.0f} seconds (from {mmss(start)}) in {len(SOUND_TEST)} versions, all at the same volume.\n\n"
        "Listen with headphones, not laptop speakers (they can't play bass). Select a file and press the space bar to play it.\n\n"
        + "\n".join(f"{l}: {d}" for l, _, d in SOUND_TEST)
        + "\n\nTell Claude which number sounds best.\n")
    return tdir


# ───────────────────────── sound lab (1.7.0) ─────────────────────────
# "custom" profile: one fixed chain driven by 8 sliders. The Sound lab page (lab.html) runs the very same
# chain live in the browser (Web Audio biquads use the same formulas as ffmpeg's), so what he hears there is
# what the episode gets. Background noise is a blend of two tracks: arnndn's mix=m output is exactly
# m*voice + (1-m)*original, so bg = 1 - mix.
SLIDERS = {"bg": (0.0, 1.0), "deep": (-6.0, 15.0), "bass": (-6.0, 18.0), "boxy": (-12.0, 6.0),
           "cupped": (-12.0, 6.0), "presence": (-6.0, 12.0), "treble": (-10.0, 10.0), "level": (0.0, 1.0)}
# Band each EQ slider mostly moves, for matching a new recording to his saved sound (dB vs 1-2 kHz).
MATCH_BANDS = [("deep", 60, 120), ("bass", 120, 250), ("boxy", 250, 500), ("cupped", 500, 1000),
               ("presence", 2000, 5000), ("treble", 5000, 10000)]
MATCH_RANGE = 6.0      # recommendations stay within ±6 dB of his saved sliders
LAB_SECONDS = 60.0
SOUND_PRESETS = {      # starting points on the lab page; chest fitted to deepest_low within 0.5 dB (matcher)
    "Deepest + chest": {"bg": 0.6, "deep": 5.5, "bass": 13.5, "boxy": -4.7, "cupped": 1, "presence": -1.1, "treble": -6.7, "level": 0},
    "Chest + clear": {"bg": 0.6, "deep": 5.5, "bass": 13.5, "boxy": -4.7, "cupped": -2, "presence": 1.9, "treble": -3.2, "level": 0},
    "Chest + clearer": {"bg": 0.6, "deep": 5.5, "bass": 13.5, "boxy": -4.7, "cupped": -3.5, "presence": 3.9, "treble": -0.7, "level": 0},
    "Chest + forward": {"bg": 0.6, "deep": 5.5, "bass": 13.5, "boxy": -4.7, "cupped": -3.5, "presence": 3.9, "treble": -0.7, "level": 0.5},
    "Light touch": {"bg": 0.6, "deep": 0, "bass": 0, "boxy": -2, "cupped": 0, "presence": 1.5, "treble": 0, "level": 0},
}


# 1.8.0 AI cleanup (ai_sound.py, Sidon): removes noise and room echo, which no slider can. When it's on, the
# sliders shape the AI voice instead of the raw mic (no RNNoise: bg is unused), saved as ai_custom / ai_target.
from ai_sound import MODEL_ID as AI_MODEL   # in the cache keys (light import: torch loads only when used)
AI_PRESETS = {         # the 3 AI versions Stephen heard on 14 Dec 2026 (short 01 of S6 EP23); he picked "AI"
    "AI only": {"bg": 1, "deep": 0, "bass": 0, "boxy": 0, "cupped": 0, "presence": 0, "treble": 0, "level": 0},
    "AI + warmth": {"bg": 1, "deep": 2, "bass": 5, "boxy": 0, "cupped": 0, "presence": 4, "treble": 2, "level": 0},
    "AI + chest and clarity": {"bg": 1, "deep": 3, "bass": 8, "boxy": -2, "cupped": 0, "presence": 7, "treble": 3, "level": 0.33},
}


def ai_on(a: dict) -> bool:
    return a.get("profile") == "custom" and bool(a.get("ai_cleanup", True))


def ai_voice(src: Path, work: Path, limit: float | None, dur: float | None = None) -> Path:
    """The whole recording through the AI cleanup, cached in .work (it's the slow part: about real time)."""
    import ai_sound
    out, keyf = work / "ai_voice.wav", work / "ai_voice.key"
    key = json.dumps({"model": AI_MODEL, "src": [src.stat().st_size, round(src.stat().st_mtime)], "limit": limit})
    if out.exists() and keyf.exists() and keyf.read_text() == key:
        log("AI cleanup already done for this recording — reusing.")
        return out
    keyf.unlink(missing_ok=True)
    say = lambda m: (log(m), STATUS.progress(0.0, m))
    ai_sound.install(_BIN / "uv", say)

    def prog(frac: float, done: float, total: float) -> None:
        STATUS.progress(frac, f"AI cleanup: {done / 60:.0f} of {total / 60:.0f} min (noise and room echo)")
    ai_sound.restore(FFMPEG, src, out, None, limit, progress=prog, say=say)
    keyf.write_text(key)
    return out


def clamp_sound(s: dict | None, around: dict | None = None) -> dict:
    s = s or {}
    out = {}
    for k, (lo, hi) in SLIDERS.items():
        try:
            v = float(s.get(k, 0.6 if k == "bg" else 0.0))
        except (TypeError, ValueError):
            v = 0.0
        if around is not None and k in dict((b[0], 1) for b in MATCH_BANDS):
            v = max(around[k] - MATCH_RANGE, min(around[k] + MATCH_RANGE, v))
        out[k] = round(max(lo, min(hi, v)), 2)
    return out


def custom_chain(s: dict, nr: bool = True) -> list:
    s = clamp_sound(s)
    ch = ["volume=PREGAIN", "highpass=f=50"]
    if nr:
        ch.append(f"arnndn=m=sh.rnnn:mix={1 - s['bg']:.3f}")
    ch += ["volume=-6dB",                                   # headroom for bass boosts
           f"equalizer=f=90:t=q:w=1:g={s['deep']}",
           f"lowshelf=f=220:t=s:w=1:g={s['bass']}",
           f"equalizer=f=400:t=q:w=1.4:g={s['boxy']}",
           f"equalizer=f=700:t=q:w=1.2:g={s['cupped']}",
           f"equalizer=f=3000:t=q:w=1.2:g={s['presence']}",
           f"highshelf=f=7000:t=s:w=1:g={s['treble']}"]
    if s["level"] > 0.005:
        ch.append(f"acompressor=threshold=-26dB:ratio={1 + 3 * s['level']:.2f}:attack=10:release=150:knee=6")
    return ch + ["alimiter=limit=0.95:attack=5:release=80"]


def _pcm(src: Path, chain: list, start: float | None = None, length: float | None = None) -> "np.ndarray":
    import numpy as np
    cut = (["-ss", f"{start:.2f}"] if start is not None else []) + (["-t", f"{length:.2f}"] if length else [])
    r = subprocess.run([FFMPEG, "-v", "error", *cut, "-i", str(src), "-vn", "-ac", "1", "-ar", "48000",
                        *(["-af", ",".join(chain)] if chain else []), "-f", "f32le", "-"],
                       cwd=MODELS, capture_output=True)
    if r.returncode:
        raise SystemExit(f"ffmpeg failed: {r.stderr.decode(errors='replace')[-400:]}")
    return np.frombuffer(r.stdout, np.float32)


def _analyse(x) -> tuple[list, float]:
    """Speech spectrum (dB per match band vs 1-2 kHz) and the noise floor (quiet frames vs speech, dB)."""
    import numpy as np
    F = 2048
    n = len(x) // F
    if n < 8:
        return [0.0] * len(MATCH_BANDS), -60.0
    fr = x[: n * F].reshape(n, F)
    lev = 10 * np.log10((fr ** 2).mean(1) + 1e-12)
    loud = lev > np.percentile(lev, 95) - 20
    P = (np.abs(np.fft.rfft(fr[loud] * np.hanning(F), axis=1)) ** 2).mean(0)
    f = np.fft.rfftfreq(F, 1 / 48000)
    band = lambda a, b: 10 * np.log10(P[(f >= a) & (f < b)].sum() + 1e-12)
    ref = band(1000, 2000)
    noise = float(np.percentile(lev, 10) - np.percentile(lev[loud], 50))
    return [round(float(band(a, b) - ref), 2) for _, a, b in MATCH_BANDS], round(noise, 2)


def _lab_window(info: dict) -> tuple[float, float]:
    dur = info["duration"]
    length = min(LAB_SECONDS, dur)
    return max(0.0, min(dur * 0.35, dur - length)), length


def _pregain_cut(src: Path, start: float, length: float) -> str:
    err = ff(["-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", src, "-vn", "-af", "loudnorm=print_format=json",
              "-f", "null", "-"], capture=True)
    v = float(json.loads(err[err.rfind("{"): err.rfind("}") + 1])["input_i"])
    v = v if v > -70 else -23.0
    return f"{max(-30.0, min(30.0, -23.0 - v)):.1f}dB"


def recommend_sound(src: Path, info: dict, a: dict, ai: bool = False, asrc: Path | None = None,
                    window: tuple[float, float] | None = None) -> tuple[dict, list]:
    """His saved sliders, adjusted so this recording comes out like the one he tuned them on.
    ai: use the AI-cleanup sliders and measure the AI voice (asrc) instead of the raw recording."""
    if ai:
        base = clamp_sound(a.get("ai_custom") or AI_PRESETS["AI + warmth"])
        # a target measured on another model's output would pull the sliders the wrong way
        target = a.get("ai_target") if a.get("ai_target_model") == AI_MODEL else None
        ref_noise, nr = None, False
    else:
        base = clamp_sound(a.get("custom"))
        target, ref_noise = a.get("target"), a.get("ref_noise")
        nr = a.get("noise_reduction", True)
    if not (target or ref_noise is not None):
        return base, ["Your current sound. Save your own in the Sound lab and every new recording gets checked and matched to it."]
    src = asrc or src
    start, length = window or _lab_window(info)
    pg = _pregain_cut(src, start, length)
    sub = lambda ch: [c.replace("PREGAIN", pg) for c in ch]
    s, notes = dict(base), []
    _, noise = _analyse(_pcm(src, sub(["volume=PREGAIN", "highpass=f=50"]), start, length))
    if nr and ref_noise is not None:
        want = base["bg"] * 10 ** ((float(ref_noise) - noise) / 20)       # same leftover noise as his reference
        s["bg"] = round(min(1.0, max(0.0, base["bg"] - 0.3, min(base["bg"] + 0.3, want))), 2)   # ±0.3 at most
        if abs(s["bg"] - base["bg"]) >= 0.05:
            notes.append(f"Background noise {'louder' if noise > ref_noise else 'quieter'} than your reference "
                         f"recording: {'removing more' if s['bg'] < base['bg'] else 'removing less'}.")
    if target and a.get("auto_match", True) and len(target) == len(MATCH_BANDS):
        for _ in range(4):
            bands, _ = _analyse(_pcm(src, sub(custom_chain(s, nr)), start, length))
            d = [float(t) - b for t, b in zip(target, bands)]
            if max(abs(v) for v in d) < 0.5:
                break
            for (k, _, _), dv in zip(MATCH_BANDS, d):
                s[k] = s[k] + 0.8 * dv
            s = clamp_sound(s, around=base)
        names = {"deep": "deep bass", "bass": "bass", "boxy": "boxiness", "cupped": "tunnel sound",
                 "presence": "clarity", "treble": "treble"}
        for k, nm in names.items():
            if abs(s[k] - base[k]) >= 1.0:
                notes.append(f"{nm.capitalize()} {s[k] - base[k]:+.1f} dB to match your saved sound.")
    return s, notes or ["This recording already matches your saved sound."]


def sound_lab(src: Path, info: dict, out: Path, cfg: dict) -> Path:
    """Two tracks of the same minute (original and voice only) + the recommendation, for lab.html."""
    a = cfg["audio"]
    ldir = out / "Sound lab"
    ldir.mkdir(parents=True, exist_ok=True)
    start, length = _lab_window(info)
    key = f"{src.stat().st_size}:{src.stat().st_mtime:.0f}:{start:.2f}:{length:.2f}"
    meta = ldir / "tracks.key"
    if not (meta.exists() and meta.read_text() == key and (ldir / "original.wav").exists() and (ldir / "voice.wav").exists()):
        pg = _pregain_cut(src, start, length)
        for name, mix in (("original", 0), ("voice", 1)):
            ff(["-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", src, "-vn", "-ac", 1, "-ar", 48000, "-af",
                f"volume={pg},highpass=f=50,arnndn=m=sh.rnnn:mix={mix},volume=-6dB", "-c:a", "pcm_s16le",
                ldir / f"{name}.wav"], cwd=MODELS)
        meta.write_text(key)
    rec, notes = recommend_sound(src, info, a)
    lab = {"video": str(src), "name": src.name, "start": start, "length": length,
           "recommended": rec, "notes": notes, "saved": clamp_sound(a.get("custom")),
           "profile": a.get("profile"), "has_target": bool(a.get("target")),
           "presets": SOUND_PRESETS, "ranges": SLIDERS,
           "ai_on": ai_on(a), "ai_saved": clamp_sound(a.get("ai_custom") or AI_PRESETS["AI + warmth"]),
           "ai_has_target": bool(a.get("ai_target")) and a.get("ai_target_model") == AI_MODEL, "ai_presets": AI_PRESETS, "ai_ready": False}
    if _lab_ai_ready(ldir, key):
        rec, notes = recommend_sound(src, info, a, ai=True, asrc=ldir / "ai_source.wav", window=(0.0, length))
        lab.update(ai_ready=True, ai_recommended=rec, ai_notes=notes)
    (ldir / "lab.json").write_text(json.dumps(lab))
    return ldir


def _lab_ai_ready(ldir: Path, key: str) -> bool:
    k = ldir / "ai.key"
    return (ldir / "ai.wav").exists() and (ldir / "ai_source.wav").exists() and k.exists() and \
        k.read_text() == f"{key}:{AI_MODEL}"


def sound_lab_ai(src: Path, info: dict, out: Path, work: Path, cfg: dict) -> Path:
    """The AI version of the Sound lab minute (ai.wav), then lab.json again with the AI recommendation.
    Cut from the episode's AI audio when it's there; otherwise the AI cleans just this minute (about a minute)."""
    import ai_sound
    ldir = sound_lab(src, info, out, cfg)
    start, length = _lab_window(info)
    key = (ldir / "tracks.key").read_text()
    if not _lab_ai_ready(ldir, key):
        raw = ldir / "ai_source.wav"
        whole, wkey = work / "ai_voice.wav", work / "ai_voice.key"
        made = False
        if whole.exists() and wkey.exists():
            try:
                k = json.loads(wkey.read_text())
                if k.get("model") == AI_MODEL and k.get("src") == [src.stat().st_size, round(src.stat().st_mtime)] \
                        and (not k.get("limit") or k["limit"] >= start + length):
                    ff(["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", whole, "-c:a", "pcm_s16le", raw])
                    made = True
            except (ValueError, OSError):
                pass
        if not made:
            ai_sound.install(_BIN / "uv", log)
            ai_sound.restore(FFMPEG, src, raw, start, length, say=log)
        pg = _pregain_cut(raw, 0.0, length)
        ff(["-i", raw, "-ac", 1, "-ar", 48000, "-af", f"volume={pg},highpass=f=50,volume=-6dB",
            "-c:a", "pcm_s16le", ldir / "ai.wav"])
        (ldir / "ai.key").write_text(f"{key}:{AI_MODEL}")
    return sound_lab(src, info, out, cfg)


def save_sound(src: Path, info: dict, s: dict, ai: bool | None = None, out: Path | None = None) -> dict:
    """Make these sliders his sound: write them, plus how they sound on this recording, to config.json.
    ai True: AI cleanup on, sliders saved for the AI voice. False: AI off, regular sliders. None: as before (1.7)."""
    s = clamp_sound(s)
    start, length = _lab_window(info)
    if ai:
        asrc = (out / "Sound lab" / "ai_source.wav") if out else None
        if not (asrc and asrc.exists()):
            raise SystemExit("The AI version of this minute isn't ready yet. Open the Sound lab again.")
        pg = _pregain_cut(asrc, 0.0, length)
        target, _ = _analyse(_pcm(asrc, [c.replace("PREGAIN", pg) for c in custom_chain(s, False)], 0.0, length))
        upd = {"profile": "custom", "ai_cleanup": True, "ai_custom": s, "ai_target": target, "ai_target_model": AI_MODEL}
    else:
        pg = _pregain_cut(src, start, length)
        sub = lambda ch: [c.replace("PREGAIN", pg) for c in ch]
        target, _ = _analyse(_pcm(src, sub(custom_chain(s)), start, length))
        _, noise = _analyse(_pcm(src, sub(["volume=PREGAIN", "highpass=f=50"]), start, length))
        upd = {"profile": "custom", "custom": s, "target": target, "ref_noise": noise}
        if ai is False:
            upd["ai_cleanup"] = False
    user = APP / "config.json"
    data = {}
    if user.exists():
        data = json.loads(user.read_text())
        backup = APP / "config.before-sound-lab.json"
        if not backup.exists():
            shutil.copy2(user, backup)
    au = data.setdefault("audio", {})
    au.update(upd)
    tmp = user.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(user)
    log(f"Saved your sound{' (AI cleanup on)' if ai else ''}: {s} (reference: {src.name})")
    return s


# ───────────────────────── 2. transcript ─────────────────────────

def _watch_mlx_progress() -> None:
    """Report mlx-whisper's own progress bar to the progress window. Cosmetic: skipped if its layout changes."""
    try:
        import tqdm as _tqdm
        mod = sys.modules.get("mlx_whisper.transcribe")
        if mod is None or getattr(mod, "tqdm", None) is not _tqdm:
            return

        class _Bar(_tqdm.tqdm):
            def update(self, n=1):
                r = super().update(n)
                if self.total:
                    STATUS.progress(self.n / self.total)
                return r

        class _Shim:
            tqdm = _Bar

        mod.tqdm = _Shim
    except Exception:  # noqa: BLE001
        pass


def transcribe(clean: Path, work: Path, cfg: dict) -> list[dict]:
    tj = work / "transcript.json"
    if tj.exists():
        log("Transcript already done — reusing.")
        return json.loads(tj.read_text())["words"]
    wav16 = work / "speech16k.wav"
    STATUS.progress(0.0, "Preparing the audio")
    ff(["-i", clean, "-ac", 1, "-ar", 16000, wav16])
    # Hand the whisper libraries the samples directly, so they never need to find ffmpeg themselves.
    import wave
    import numpy as np
    with wave.open(str(wav16)) as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), np.int16).astype(np.float32) / 32768
    secs = max(len(pcm) / 16000, 1.0)
    t = cfg["transcription"]
    words: list[dict] = []
    try:
        import mlx_whisper  # Apple Silicon
        log(f"Transcribing on the Mac's GPU ({t['mac_model']})…")
        STATUS.progress(0.0, "Turning speech into text")
        _watch_mlx_progress()
        res = mlx_whisper.transcribe(pcm, path_or_hf_repo=t["mac_model"], word_timestamps=True,
                                     language=t["language"], initial_prompt=cfg["vocabulary"],
                                     condition_on_previous_text=False, verbose=False)
        for seg in res["segments"]:
            for w in seg.get("words", []):
                words.append({"w": w["word"].strip(), "s": float(w["start"]), "e": float(w["end"])})
    except ImportError:
        from faster_whisper import WhisperModel
        log(f"Transcribing ({t['other_model']})…")
        STATUS.progress(0.0, "Turning speech into text")
        model = WhisperModel(t["other_model"], device="auto", compute_type="int8")
        segs, _ = model.transcribe(pcm, language=t["language"], word_timestamps=True,
                                   vad_filter=True, initial_prompt=cfg["vocabulary"],
                                   condition_on_previous_text=False)
        for seg in segs:
            STATUS.progress(float(seg.end) / secs)
            for w in seg.words or []:
                words.append({"w": w.word.strip(), "s": float(w.start), "e": float(w.end)})
    words = [w for w in words if w["w"]]
    for i, w in enumerate(words):  # keep times sane and in order
        if i and w["s"] < words[i - 1]["e"]:
            w["s"] = words[i - 1]["e"]
        w["e"] = max(w["e"], w["s"] + 0.05)
    wav16.unlink(missing_ok=True)
    tj.write_text(json.dumps({"words": words}))
    log(f"Transcript: {len(words)} words.")
    return words


def sentences(words: list[dict]) -> list[dict]:
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end = w["w"][-1:] in ".?!" or nxt is None or nxt["s"] - w["e"] > 1.2 or len(cur) > 45
        if end:
            out.append({"s": cur[0]["s"], "e": cur[-1]["e"], "text": " ".join(x["w"] for x in cur), "n": len(cur)})
            cur = []
    return out


def apply_corrections(words: list[dict], fixes: list[dict]) -> list[dict]:
    norm = lambda s: re.sub(r"[^\w.]", "", s.lower()).strip(".")
    for fx in fixes or []:
        wrong = [norm(x) for x in fx.get("wrong", "").split() if norm(x)]
        right = fx.get("right", "").strip()
        if not wrong or not right:
            continue
        n, i = len(wrong), 0
        while i <= len(words) - n:
            if [norm(words[i + k]["w"]) for k in range(n)] == wrong:
                trail = re.search(r"[.,?!]+$", words[i + n - 1]["w"])
                lead_cap = words[i]["w"][:1].isupper() and not right[:1].isupper() and not right[:1].isdigit()
                text = (right[:1].upper() + right[1:]) if lead_cap else right
                words[i] = {"w": text + (trail.group(0) if trail else ""), "s": words[i]["s"],
                            "e": words[i + n - 1]["e"]}
                del words[i + 1:i + n]
            i += 1
    return words


# ───────────────────────── 3. plan with Claude ─────────────────────────

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "shorts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "start": {"type": "number"}, "end": {"type": "number"},
                "title": {"type": "string"}, "hook": {"type": "string"},
                "highlight": {"type": "string"}, "caption": {"type": "string"},
                "score": {"type": "integer"},
            },
            "required": ["start", "end", "title", "hook", "highlight", "caption", "score"],
            "additionalProperties": False}},
        "episode": {
            "type": "object",
            "properties": {
                "titles": {"type": "array", "items": {"type": "string"}},
                "description": {"type": "string"},
                "chapters": {"type": "array", "items": {
                    "type": "object",
                    "properties": {"start": {"type": "number"}, "title": {"type": "string"}},
                    "required": ["start", "title"], "additionalProperties": False}},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["titles", "description", "chapters", "tags"],
            "additionalProperties": False},
        "corrections": {"type": "array", "items": {
            "type": "object",
            "properties": {"wrong": {"type": "string"}, "right": {"type": "string"}},
            "required": ["wrong", "right"], "additionalProperties": False}},
    },
    "required": ["shorts", "episode", "corrections"],
    "additionalProperties": False,
}


def shorts_target(cfg: dict, duration: float) -> int:
    """About one short per N minutes of episode, between count_min and shorts_cap."""
    s = cfg["shorts"]
    want = round(duration / 60 / max(1.0, float(s.get("minutes_per_short", 3))))
    return int(min(max(want, s.get("count_min", 5)), s.get("shorts_cap", 15)))


def build_prompt(cfg: dict, sents: list[dict], duration: float) -> str:
    s = cfg["shorts"]
    target = shorts_target(cfg, duration)
    lines = "\n".join(f"[{x['s']:.1f}-{x['e']:.1f}] {x['text']}" for x in sents)
    return f"""You are the producer of {cfg['show_name']}, a solo video podcast by {cfg['host']} ({cfg['tagline']}).
Brand voice: casual and direct, like talking to a friend; short punchy lines. Money topics stay educational: never promise rates or returns.

Below is the full transcript of one episode ({duration / 60:.0f} minutes). Each line is one sentence, prefixed with [start-end] in seconds.

Do three jobs.

1. SHORTS. Pick up to {target} (at least {min(s['count_min'], target)}) of the strongest standalone moments for vertical short-form video (YouTube Shorts, Instagram Reels, TikTok).
Rules for every short:
- {s['min_seconds']} to {s['max_seconds']} seconds long.
- `start` = the start time of the sentence it opens on; `end` = the end time of the sentence it closes on (copy the numbers from the transcript).
- The first sentence must hook a scroller within 2 seconds. Skip warm-up lines like "so anyway" or "okay".
- It must make complete sense to someone who never saw the episode, and end on a finished thought (a takeaway, punchline or strong opinion).
- No overlaps between shorts. Prefer strong opinions, surprising numbers, clear advice, humour and quotable lines. Avoid intros, outros, housekeeping and anything that depends on what is on screen.
For each short give: `title` (file name, max 8 words), `hook` (on-screen headline, ALL CAPS, max 6 words, true to what is said), `highlight` (the single most important word of the hook), `caption` (social post: 1-3 short lines in the brand voice, then 3-5 hashtags), `score` (1-10, how likely it is to perform). Order shorts best first.

2. EPISODE. `titles`: 5 title options, max 70 characters each. `description`: two short paragraphs, then a line "In this episode:" followed by 4-6 bullet lines starting with "- ". `chapters`: 4-10 chapters, first at 0, each a start time in seconds (copy from the transcript) and a short title. `tags`: 10-15 keywords.

3. CORRECTIONS. Speech-to-text gets names, brands and web addresses wrong. List only confident fixes as {{"wrong": exact words as they appear in the transcript, "right": correct spelling}}. Known correct spellings: {cfg['vocabulary']}.

TRANSCRIPT
{lines}
"""


def parse_json_loose(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    return json.loads(text[text.find("{"): text.rfind("}") + 1])


def find_claude_cli() -> str | None:
    for c in [shutil.which("claude"), Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude",
              "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]:
        if c and Path(c).exists():
            return str(c)
    return None


def ask_claude(prompt: str, cfg: dict, work: Path, schema: dict | None = None, quiet: bool = False) -> dict:
    """quiet (1.12): runs beside another step, so it leaves the progress window alone."""
    c, schema = cfg["claude"], schema or PLAN_SCHEMA
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        if not quiet:
            log(f"Asking Claude ({c['model']}) to pick shorts and write show notes…")
            STATUS.progress(0.0, "Claude is reading the transcript (usually 1–4 minutes)")
        client = anthropic.Anthropic()
        with client.messages.stream(
            model=c["model"], max_tokens=32000,
            output_config={"effort": c.get("effort", "high"),
                           "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason == "refusal":
            raise SystemExit("Claude declined this transcript. Try again with --replan.")
        if msg.stop_reason == "max_tokens":
            raise SystemExit("Claude's answer was cut off. Try again with --replan.")
        return json.loads(next(b.text for b in msg.content if b.type == "text"))
    cli = find_claude_cli()
    if cli:
        if not quiet:
            log("Asking Claude (via your Claude Code login) to pick shorts and write show notes…")
            STATUS.progress(0.0, "Claude is reading the transcript (usually 1–4 minutes)")
        full = (prompt + "\n\nDo not use any tools. Reply with ONLY one JSON object (no prose, no code fences) "
                "that matches this JSON Schema:\n" + json.dumps(schema))
        r = subprocess.run([cli, "-p", "--output-format", "json"], input=full, capture_output=True,
                           text=True, cwd=work, timeout=1800)
        if r.returncode:
            raise SystemExit(f"Claude Code failed: {r.stderr[-800:] or r.stdout[-800:]}")
        return parse_json_loose(json.loads(r.stdout).get("result", ""))
    raise SystemExit("No Claude access. Either sign in to Claude Code (`claude`), or put ANTHROPIC_API_KEY=... "
                     f"in {APP / '.env'}.")


def plan(words: list[dict], work: Path, cfg: dict, duration: float, replan: bool) -> dict:
    pj = work / "plan.json"
    if pj.exists() and not replan:
        log("Shorts plan already made — reusing (use --replan for a fresh pick).")
        return json.loads(pj.read_text())
    data = ask_claude(build_prompt(cfg, sentences(words), duration), cfg, work)
    pj.write_text(json.dumps(data, indent=2))
    return data


# ───────────────────────── captions ─────────────────────────

def chunk_words(words: list[dict], max_chars: int, max_words: int = 99, max_dur: float = 4.0) -> list[list[dict]]:
    chunks, cur = [], []
    for w in words:
        if cur:
            text_len = len(" ".join(x["w"] for x in cur + [w]))
            brk = (text_len > max_chars or len(cur) >= max_words or w["s"] - cur[-1]["e"] > 0.6
                   or w["e"] - cur[0]["s"] > max_dur
                   or cur[-1]["w"][-1:] in ".?!"
                   or (cur[-1]["w"][-1:] in ",;:" and text_len > max_chars * 0.6))
            if brk:
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def chunk_windows(chunks: list[list[dict]]) -> list[tuple[float, float]]:
    wins = []
    for i, c in enumerate(chunks):
        s, e = c[0]["s"], c[-1]["e"]
        nxt = chunks[i + 1][0]["s"] if i + 1 < len(chunks) else e + 0.5
        e = nxt if nxt - e < 0.7 else e + 0.35
        wins.append((s, e))
    return wins


def karaoke_events(chunks, style, base_c, active_c, upper=False, pop=False) -> list[str]:
    ev = []
    for c, (cs, ce) in zip(chunks, chunk_windows(chunks)):
        texts = [ass_escape(w["w"].upper() if upper else w["w"]) for w in c]
        for i, w in enumerate(c):
            t0 = cs if i == 0 else w["s"]
            t1 = c[i + 1]["s"] if i + 1 < len(c) else ce
            if t1 - t0 < 0.02:
                continue
            on = rf"{{\1c{active_c}" + (r"\fscx108\fscy108" if pop else "") + "}"
            off = rf"{{\1c{base_c}" + (r"\fscx100\fscy100" if pop else "") + "}"
            line = " ".join(on + t + off if k == i else t for k, t in enumerate(texts))
            ev.append(f"Dialogue: 0,{ass_time(t0)},{ass_time(t1)},{style},,0,0,0,,{line}")
    return ev


def ass_file(w: int, h: int, styles: list[str], events: list[str], wrap: int) -> str:
    fmt = ("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
           "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
           "Alignment, MarginL, MarginR, MarginV, Encoding")
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", f"WrapStyle: {wrap}",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]", fmt, *styles, "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text", *events, ""])


def style(name, font, size, primary, outline_c, back_c, border_style, outline, shadow, align, ml, mr, mv,
          spacing=0) -> str:
    return (f"Style: {name},{font},{size},{primary},{primary},{outline_c},{back_c},0,0,0,0,100,100,{spacing},0,"
            f"{border_style},{outline},{shadow},{align},{ml},{mr},{mv},1")


def write_srt(words: list[dict], path: Path, offset: float = 0.0) -> None:
    chunks = chunk_words(words, 42, max_dur=5.0)
    out = []
    for n, (c, (s, e)) in enumerate(zip(chunks, chunk_windows(chunks)), 1):
        out.append(f"{n}\n{srt_time(s + offset)} --> {srt_time(e + offset)}\n{' '.join(x['w'] for x in c)}\n")
    path.write_text("\n".join(out))


# ───────────────────────── 4. full episode ─────────────────────────

def bookends(cfg: dict) -> dict | None:
    """1.12: the branded intro and outro (assets/intro/<style>/), or None when they're off."""
    d = ASSETS / "intro" / str(cfg.get("intro", {}).get("style") or "none")
    if not all((d / n).exists() for n in ("info.json", "intro.mp4", "intro.flac", "outro.mp4", "outro.flac")):
        return None
    return {**json.loads((d / "info.json").read_text()), "dir": d}


def intro_len(cfg: dict) -> float:
    """Seconds the intro adds before the recording starts: captions, chapters and times in the notes move by this."""
    b = bookends(cfg)
    return float(b["intro"]) if b else 0.0


def episode_audio(clean: Path, work: Path, b: dict, length: float) -> Path:
    """The cleaned voice with the intro and outro music. The music runs on a little under his first words and
    comes in under his last ones; the voice itself isn't touched."""
    out = work / "episode.wav"
    i, o = float(b["intro"]), float(b["outro"])
    ff(["-i", clean, "-i", b["dir"] / "intro.flac", "-i", b["dir"] / "outro.flac", "-filter_complex",
        f"[0:a]atrim=end={length:.3f},adelay={round(i * 1000)}:all=1[v];"
        f"[2:a]adelay={round(max(0, i + length - float(b['lead'])) * 1000)}:all=1[o];"
        f"[v][1:a][o]amix=inputs=3:normalize=0:duration=longest,alimiter=limit=0.92:level=false,apad[a]",
        "-map", "[a]", "-t", f"{i + length + o:.3f}", "-ar", 48000, "-ac", 2, "-c:a", "pcm_s16le", out])
    return out


def bookend_video(b: dict, first_input: int, W: int, H: int, info: dict) -> tuple[list, str]:
    """ffmpeg inputs and the filter that puts the intro and outro around the picture labelled [epi], giving [v]."""
    rate = info["rate"] if 10 <= info["fps"] <= 121 else "30"
    fit = (f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:-1:-1,setsar=1,"
           f"fps={rate},format=yuv420p")
    n = first_input
    return (["-i", b["dir"] / "intro.mp4", "-i", b["dir"] / "outro.mp4"],
            f"[{n}:v]{fit}[bi];[{n + 1}:v]{fit}[bo];[bi][epi][bo]concat=n=3:v=1:a=0[v]")


def edit_video(cuts: list, fixes: dict, first_input: int, W: int, H: int, rate: str, to: str) -> tuple[list, str]:
    """1.14: the picture of input 0 with the edits made (tighten.build), at W x H, labelled [to]. Returns the extra
    ffmpeg inputs and the filter. A line recorded again goes over the hole that tighten.video_filter leaves for it."""
    last = f"setsar=1,format=yuv420p"
    use = [c for c in map(tighten.edit, cuts or []) if c[2]]
    if not cuts:
        return [], f"[0:v]scale={W}:{H}:flags=lanczos,{last}[{to}]"
    fc = f"[0:v]{tighten.video_filter(cuts)},fps={rate}:start_time=0,scale={W}:{H}:flags=lanczos,{last}"
    if not use:
        return [], f"{fc}[{to}]"
    num, _, den = rate.partition("/")
    half = 0.5 * float(den or 1) / float(num)
    inputs, fc = [], f"{fc},tpad=stop_mode=clone:stop_duration={use[-1][2] + 1:.3f}[e0]"
    for k, (s, _, add, fix) in enumerate(use):
        f, at, nxt = fixes[fix], tighten.new_time(s, cuts), to if k == len(use) - 1 else f"e{k + 1}"
        inputs += ["-ss", f"{f['in']:.3f}", "-t", f"{add + 0.2:.3f}", "-i", f["video"]]
        fc += (f";[{first_input + k}:v]setpts=PTS-STARTPTS+{at:.4f}/TB,fps={rate},scale={W}:{H}:"
               f"force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},{last}[x{k}]"
               f";[e{k}][x{k}]overlay=eof_action=repeat:"
               f"enable='between(t,{at - half:.4f},{at + add - half:.4f})'[{nxt}]")
    return inputs, fc


def render_episode(src: Path, info: dict, clean: Path, words: list[dict], work: Path, out: Path,
                   cfg: dict, limit: float | None, stem: str, cuts: list | None = None,
                   fixes: dict | None = None) -> list[Path]:
    """cuts (1.13): what to leave out of the recording, and since 1.14 what to put in instead (tighten.build, with
    `fixes` from fixes.ready). `words` are already on the new timeline; the sound and the picture are cut here, by the
    same amounts."""
    made = []
    lim = ["-t", limit] if limit else []
    e = cfg["episode"]

    # a) Clean version: original picture untouched (no re-encode) + cleaned audio.
    # With an intro (1.12) the picture is re-encoded, so both versions, the MP3, the captions file and the
    # chapters all share one timeline. The untouched recording is in the episode folder either way.
    b = bookends(cfg)
    ext = ".mp4" if b or cuts or info["vcodec"] in ("h264", "hevc") else ".mov"
    clean_vid = out / f"{stem} - Full Episode (no captions){ext}"
    log("Full episode, no captions (original video + cleaned audio)…")
    end_t = limit or info["duration"]
    STATUS.progress(0.0, "Episode without captions")
    offset, p1 = 0.0, 0.08
    rate = info["rate"] if 10 <= info["fps"] <= 121 else "30"
    if cuts:
        new = sum(1 for c in cuts if tighten.edit(c)[2])
        clean = tighten.cut_wav(clean, work / "tight.wav", cuts,
                                {k: (f["wav"], f["in"]) for k, f in (fixes or {}).items()})
        end_t -= tighten.removed(cuts)
        if len(cuts) > new:
            log(f"Leaving out {len(cuts) - new} ums, pauses and parts you ticked…")
        if new:
            log(f"Putting in {new} line{'s' if new > 1 else ''} you recorded again…")
    whole = end_t
    if b:
        offset, p1 = float(b["intro"]), 0.35
        whole = offset + end_t + float(b["outro"])
        log(f"Adding your intro and outro ({cfg['intro']['style']})…")
        clean = episode_audio(clean, work, b, end_t)
        W0, H0 = info["width"] // 2 * 2, info["height"] // 2 * 2
        more, pic = edit_video(cuts, fixes, 2, W0, H0, rate, "epi")
        extra, join = bookend_video(b, 2 + more.count("-i"), W0, H0, info)
        ff(lim + ["-i", src, "-i", clean, *more, *extra, "-filter_complex",
                  f"{pic};{join}", "-map", "[v]", "-map", "1:a:0",
                  *venc(max(H0, 1080)), "-c:a", "aac", "-b:a", "192k", "-t", f"{whole:.3f}",
                  "-movflags", "+faststart", clean_vid], total=whole, span=(0.0, p1))
    elif cuts:
        p1 = 0.35
        W0, H0 = info["width"] // 2 * 2, info["height"] // 2 * 2
        more, pic = edit_video(cuts, fixes, 2, W0, H0, rate, "v")
        ff(lim + ["-i", src, "-i", clean, *more, "-filter_complex", pic, "-map", "[v]", "-map", "1:a:0", *venc(max(H0, 1080)), "-c:a", "aac", "-b:a", "192k",
                  "-t", f"{whole:.3f}", "-movflags", "+faststart", clean_vid], total=whole, span=(0.0, p1))
    else:
        ff(lim + ["-i", src, "-i", clean, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                  "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", clean_vid],
           total=end_t, span=(0.0, p1))
    made.append(clean_vid)

    # b) Podcast audio for Apple/Spotify.
    mp3 = out / f"{stem} - Podcast Audio.mp3"
    STATUS.progress(p1, "Podcast MP3")
    ff(["-i", clean, "-c:a", "libmp3lame", "-b:a", cfg["audio"]["mp3_bitrate"],
        "-metadata", f"artist={cfg['host']}", "-metadata", f"album={cfg['show_name']}",
        "-metadata", f"title={stem}", mp3], total=whole, span=(p1, p1 + 0.07))
    made.append(mp3)

    # c) Captions file for YouTube.
    srt = out / f"{stem} - Captions.srt"
    write_srt(words, srt, offset)
    made.append(srt)

    if not e.get("make_captioned_version", True):
        return made

    # d) Captioned version with logo + call-to-action.
    H = min(info["height"], e.get("captioned_max_height", 1080))
    H -= H % 2
    W = int(round(info["width"] * H / info["height"] / 2) * 2)
    c = e["captions"]
    size = round(H * c["size_pct"] / 100)
    styles = [style("Cap", c["font"], size, ass_color(c["text_color"]), ass_color(c["box_color"], c["box_opacity"]),
                    ass_color(c["box_color"], c["box_opacity"]), 3, round(size * 0.28), 0, 2,
                    round(W * 0.1), round(W * 0.1), round(H * c["bottom_margin_pct"] / 100))]
    events = karaoke_events(chunk_words(words, c["max_chars"]), "Cap", ass_color(c["text_color"]),
                            ass_color(c["active_word_color"]))
    cta = e.get("cta", {})
    if cta.get("show"):
        cs = round(H * 0.032)
        styles.append(style("CTA", "Montserrat ExtraBold", cs, ass_color("#ffffff"), ass_color("#000000"),
                            ass_color("#000000"), 3, round(cs * 0.45), 0, 9, 0, round(W * 0.025),
                            round(H * 0.035)))
        events.insert(0, f"Dialogue: 1,{ass_time(0)},{ass_time(end_t)},CTA,,0,0,0,,"
                         f"{ass_escape(cta['line1'])}\\N{{\\1c{ass_color(cta['highlight_color'])}}}"
                         f"{ass_escape(cta['line2'])}")
    (work / "episode.ass").write_text(ass_file(W, H, styles, events, wrap=2))

    lg = e.get("logo", {})
    more, pic = edit_video(cuts, fixes, 2, W, H, rate, "base")
    inputs, n_in = lim + ["-i", src, "-i", clean, *more], 2 + more.count("-i")
    vf = f"{pic};"
    if lg.get("show") and (ASSETS / "logo.png").exists():
        lh = round(H * lg["height_pct"] / 100)
        pad = round(lh * 0.08)
        m = round(H * 0.03)
        inputs += ["-loop", 1, "-i", ASSETS / "logo.png"]
        # 1.6.0: the logo alone on its transparent background (no black box behind it), same size and spot as before.
        vf += (f"[{n_in}:v]scale=-2:{lh - 2 * pad},format=rgba[lg];"
               f"[base][lg]overlay={m + pad}:{m + pad}:shortest=1:format=auto[ov];[ov]")
        n_in += 1
    else:
        vf += "[base]"
    vf += "subtitles=episode.ass:fontsdir=fonts,format=yuv420p"
    if b:
        extra, join = bookend_video(b, n_in, W, H, info)
        inputs += extra
        vf += f",setsar=1[epi];{join}"
    else:
        vf += "[v]"
    cap_vid = out / f"{stem} - Full Episode (captions).mp4"
    log(f"Full episode with captions, logo and call-to-action ({W}x{H}) — the longest step…")
    STATUS.progress(p1 + 0.07, "Episode with captions, logo and call-to-action")
    ff(inputs + ["-filter_complex", vf, "-map", "[v]", "-map", "1:a:0", *venc(H),
                 "-c:a", "aac", "-b:a", "192k", "-t", f"{whole:.3f}", "-movflags", "+faststart", cap_vid], cwd=work,
       total=whole, span=(p1 + 0.07, 1.0))
    made.insert(0, cap_vid)
    return made


# ───────────────────────── 5. shorts ─────────────────────────

def face_x(src: Path, start: float, dur: float, W: int, H: int) -> float:
    """Median horizontal position of the main face (0-1) across a clip."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return 0.5
    sw = 640
    sh = int(round(H * sw / W / 2) * 2)
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src),
                          "-vf", f"fps=1,scale={sw}:{sh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         capture_output=True).stdout
    fsize = sw * sh * 3
    n = len(raw) // fsize
    if not n:
        return 0.5
    frames = np.frombuffer(raw[: n * fsize], np.uint8).reshape(n, sh, sw, 3)
    xs = []
    try:
        det = cv2.FaceDetectorYN.create(str(MODELS / "yunet.onnx"), "", (sw, sh), 0.7)
        for f in frames:
            _, faces = det.detect(np.ascontiguousarray(f))
            if faces is not None and len(faces):
                x, y, w, h = max(faces[:, :4].tolist(), key=lambda r: r[2] * r[3])
                xs.append((x + w / 2) / sw)
    except Exception as exc:  # never let face-finding stop a render
        log(f"  (face finder unavailable: {exc}; centring)")
    return statistics.median(xs) if xs else 0.5


def snap_clip(words: list[dict], start: float, end: float) -> tuple[int, int] | None:
    i = next((k for k, w in enumerate(words) if w["s"] >= start - 0.3), None)
    j = max((k for k, w in enumerate(words) if w["e"] <= end + 0.3), default=None)
    if i is None or j is None or j <= i:
        return None
    return i, j


def keep_segments(words: list[dict], i: int, j: int, s0: float, s1: float, tighten: bool, max_pause: float):
    if not tighten:
        return [(s0, s1)]
    segs, cur = [], s0
    for k in range(i, j):
        gap = words[k + 1]["s"] - words[k]["e"]
        if gap > max_pause:
            segs.append((cur, words[k]["e"] + 0.12))
            cur = words[k + 1]["s"] - 0.10
    segs.append((cur, s1))
    return segs


def short_timeline(sh: dict, words: list[dict], video_duration: float, cfg: dict,
                   fixes: dict | None = None) -> dict | None:
    """Where a short comes from in the episode and its words on the short's own (pause-tightened) timeline.
    1.10: also used by trim.py to rebuild the words of shorts made before the trimmer existed.
    1.14: `pieces` = [(fix or "", from, to)]: what to join up. With a line that was recorded again (fixes) in it,
    everything is worked out on the recording with that line put in; s0 and s1 are still in the recording's time."""
    a, b = float(sh["start"]), float(sh["end"])
    for f in (fixes or {}).values():               # a short never starts or stops halfway through a new line:
        half = (f["s"] + f["e"]) / 2               # all of it when most of it was in, else none of it
        a = (f["s"] if a < half else f["e"]) if f["s"] < a < f["e"] else a
        b = (f["e"] if b > half else f["s"]) if f["s"] < b < f["e"] else b
    ed = tighten.build([], [(f["s"], f["e"], f["len"], k) for k, f in (fixes or {}).items()
                            if f["s"] < b - 0.05 and f["e"] > a + 0.05], video_duration)
    if ed:
        tl = short_timeline({"start": tighten.new_time(a, ed), "end": tighten.new_time(b, ed)},
                            tighten.retime(words, ed, {k: f["words"] for k, f in fixes.items()}),
                            tighten.new_time(video_duration, ed), cfg)
        if not tl:
            return None
        spots = [(tighten.new_time(s, ed), add, fix) for s, _, add, fix in ed]
        pieces = []
        for _, x, y in tl["pieces"]:
            for at, add, fix in spots:
                if at + add <= x or at >= y:
                    continue
                if at - x > 0.02:
                    pieces.append(("", tighten.old_time(x, ed), tighten.old_time(at - 1e-6, ed)))
                pieces.append((fix, max(x, at) - at, min(y, at + add) - at))
                x = at + add
            if y - x > 0.02:
                pieces.append(("", tighten.old_time(x + 1e-6, ed), tighten.old_time(y, ed)))
        return {**tl, "s0": tighten.old_time(tl["s0"], ed), "s1": tighten.old_time(tl["s1"], ed), "pieces": pieces}
    s = cfg["shorts"]
    snapped = snap_clip(words, float(sh["start"]), float(sh["end"]))
    if not snapped:
        return None
    i, j = snapped
    s0 = max(0.0, words[i]["s"] - 0.12)
    s1 = min(video_duration, words[j]["e"] + 0.35)
    if j + 1 < len(words):
        s1 = min(s1, words[j + 1]["s"] - 0.02)
    segs = keep_segments(words, i, j, s0, s1, s.get("tighten_pauses", True), s.get("max_pause_seconds", 0.45))
    clip_words, off = [], 0.0
    for a, b in segs:
        for w in words[i:j + 1]:
            if a - 0.01 <= w["s"] < b:
                clip_words.append({"w": w["w"], "s": off + w["s"] - a, "e": off + min(w["e"], b) - a})
        off += b - a
    return {"i": i, "j": j, "s0": s0, "s1": s1, "pieces": [("", a, b) for a, b in segs], "words": clip_words, "total": off}


def short_name(n: int, sh: dict) -> str:
    return f"{n:02d} - {safe_name(sh.get('title', 'Short'))}.mp4"


# 1.12: the same short for other feeds, re-cropped from the recording (so more of the picture shows). Each goes in
# its own folder inside Shorts, under the same file name; trim.py trims them together.
SIZES = {"feed": ("Portrait 4x5", 1080, 1350), "square": ("Square 1x1", 1080, 1080)}


def crop_to(W: int, H: int, OW: int, OH: int, cx: float) -> str:
    """The biggest OW:OH window in the picture, centred on the face (cx, 0-1)."""
    if W / H > OW / OH:
        ch = H - H % 2
        cw = int(ch * OW / OH) // 2 * 2
        return f"crop={cw}:{ch}:{int(min(max(cx * W - cw / 2, 0), W - cw)) // 2 * 2}:0"
    cw = W - W % 2
    ch = min(int(cw * OH / OW) // 2 * 2, H - H % 2)
    # upright recordings: a face sits above the middle
    return f"crop={cw}:{ch}:0:{int((H - ch) * (0.5 if OH / OW > 1.5 else 0.3)) // 2 * 2}"


def short_ass(path: Path, sh: dict, clip_words: list[dict], total: float, s: dict, OW: int, OH: int) -> None:
    """Captions + hook headline for shorts.style "captioned"."""
    c, hk = s["captions"], s["hook"]
    styles = [style("Cap", c["font"], c["size"], ass_color(c["text_color"]), ass_color(c["outline_color"]),
                    ass_color("#000000", 0.5), 1, c["outline"], 2, 2, 70, 70,
                    round(OH * c["position_from_bottom_pct"] / 100))]
    events = karaoke_events(chunk_words(clip_words, 18, max_words=c["words_per_line"], max_dur=2.5), "Cap",
                            ass_color(c["text_color"]), ass_color(c["active_word_color"]),
                            upper=c.get("uppercase", True), pop=True)
    if hk.get("show") and sh.get("hook"):
        styles.append(style("Hook", hk["font"], hk["size"], ass_color(hk["text_color"]), ass_color(hk["box_color"]),
                            ass_color(hk["box_color"]), 3, 22, 0, 8, 90, 90, round(OH * hk["top_margin_pct"] / 100),
                            spacing=1))
        hl = (sh.get("highlight") or "").strip().upper()
        hook_words = []
        for wd in ass_escape(sh["hook"].upper()).split():
            if hl and re.sub(r"\W", "", wd) == re.sub(r"\W", "", hl):
                wd = rf"{{\1c{ass_color(hk['highlight_color'])}}}{wd}{{\1c{ass_color(hk['text_color'])}}}"
            hook_words.append(wd)
        events.insert(0, f"Dialogue: 1,{ass_time(0)},{ass_time(total)},Hook,,0,0,0,,{' '.join(hook_words)}")
    path.write_text(ass_file(OW, OH, styles, events, wrap=0))


def render_short(n: int, sh: dict, words: list[dict], src: Path, info: dict, clean: Path, work: Path,
                 outdir: Path, cfg: dict, of: int = 1, cuts: list | None = None, fixes: dict | None = None,
                 name: str = "") -> Path | None:
    s = cfg["shorts"]
    tl = short_timeline(sh, words, info["duration"], cfg, fixes)
    if not tl:
        log(f"  Short {n}: couldn't line up with the transcript — skipped.")
        return None
    s0, s1, pieces, clip_words, total = tl["s0"], tl["s1"], tl["pieces"], tl["words"], tl["total"]

    W, H = info["width"], info["height"]
    burn = s.get("style", "clean") == "captioned"   # 1.4.0: clean by default; Stephen adds text in his own tools
    cx = face_x(src, s0, s1 - s0, W, H) if W / H > 9 / 16 else 0.5
    outs = [("", 1080, 1920)] + [SIZES[k] for k in s.get("extra_sizes", []) if k in SIZES]

    # Trim pieces, join, crop, caption.
    A = max(0.0, s0 - 1.0)
    D = s1 - A + 0.5
    parts, labels, more, at = [], [], [], 0.0
    used = list(dict.fromkeys(f for f, _, _ in pieces if f))
    n_of = {f: 2 + 2 * k for k, f in enumerate(used)}
    if used:                                       # 1.14: a line recorded again, brought to the recording's size
        rate = info["rate"] if 10 <= info["fps"] <= 121 else "30"
        for f in used:
            x = fixes[f]
            more += ["-ss", f"{x['in']:.3f}", "-t", f"{x['len'] + 0.2:.3f}", "-i", x["video"],
                     "-ss", f"{x['in']:.3f}", "-t", f"{x['len'] + 0.2:.3f}", "-i", x["wav"]]
        fcx = {f: face_x(fixes[f]["video"], fixes[f]["in"], fixes[f]["len"], fixes[f]["width"], fixes[f]["height"])
               if W / H > 9 / 16 else 0.5 for f in used}
        for f in used:                             # its edges are cropped off if its shape is another one
            fcx[f] = min(max(0.5 + (fcx[f] - 0.5) * max(1.0, fixes[f]["width"] / fixes[f]["height"] / (W / H)), 0), 1)
    faces = []                                     # (from, to, face) on the short's timeline, for the crop
    for k, (f, a, b) in enumerate(pieces):
        v, au, off = (f"{n_of[f]}:v", f"{n_of[f] + 1}:a", 0.0) if f else ("0:v", "1:a", A)
        same = (f",fps={rate},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
                "setsar=1,format=yuv420p") if used else ""
        fade = f",afade=t=in:d=0.008,afade=t=out:st={max(0, b - a - 0.008):.3f}:d=0.008" if used else ""
        parts.append(f"[{v}]trim=start={a - off:.3f}:end={b - off:.3f},setpts=PTS-STARTPTS{same}[v{k}]")
        parts.append(f"[{au}]atrim=start={a - off:.3f}:end={b - off:.3f},asetpts=PTS-STARTPTS{fade}[a{k}]")
        labels.append(f"[v{k}][a{k}]")
        if f:
            faces.append((at, at + b - a, fcx[f]))
        at += b - a

    def crop(OW: int, OH: int) -> str:
        c = crop_to(W, H, OW, OH, cx)
        head, x, y = c.rsplit(":", 2)
        for p, q, face in faces:                   # the crop follows him if he sat somewhere else
            x = f"if(between(t,{p - 0.01:.3f},{q - 0.01:.3f}),{crop_to(W, H, OW, OH, face).rsplit(':', 2)[1]},{x})"
        return f"{head}:x='{x}':y={y}" if faces else c
    fc = ";".join(parts) + f";{''.join(labels)}concat=n={len(pieces)}:v=1:a=1[vc][ac];"
    name = name or short_name(n, sh)
    fc += f"[ac]afade=t=in:d=0.04,afade=t=out:st={max(0, total - 0.2):.3f}:d=0.2,asplit={len(outs)}" + \
        "".join(f"[a_{k}]" for k in range(len(outs)))
    fc += f";[vc]split={len(outs)}" + "".join(f"[c{k}]" for k in range(len(outs)))
    maps = []
    for k, (sub, OW, OH) in enumerate(outs):
        subs = ""
        if burn:
            ass_name = f"short{n:02d}-{OH}.ass"
            short_ass(work / ass_name, sh, clip_words, total, s, OW, OH)
            subs = f",subtitles={ass_name}:fontsdir=fonts"
        fc += (f";[c{k}]{crop(OW, OH)},scale={OW}:{OH}:flags=lanczos,setsar=1{subs},"
               f"format=yuv420p[v_{k}]")
        (outdir / sub).mkdir(exist_ok=True)
        maps += ["-map", f"[v_{k}]", "-map", f"[a_{k}]", *venc(OH), "-r", round(info["fps"]) or 30,
                 "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", outdir / sub / name]
    dest = outdir / name
    STATUS.progress((n - 1) / of, f"Short {n} of {of}: {sh.get('title', '')}".strip(": "))
    ff(["-ss", f"{A:.3f}", "-t", f"{D:.3f}", "-i", src, "-ss", f"{A:.3f}", "-t", f"{D:.3f}", "-i", clean,
        *more, "-filter_complex", fc, *maps], cwd=work, total=total, span=((n - 1) / of, n / of))
    raw = [round(s0, 3), round(s1, 3)]
    off = intro_len(cfg)                           # 1.12: times as they are in the finished episode
    s0, s1 = (tighten.new_time(t, cuts or []) + off for t in (s0, s1))
    sh["_file"], sh["_length"], sh["_from"], sh["_to"] = name, total, s0, s1
    sh["_text"] = " ".join(w["w"] for w in clip_words).strip()
    (outdir / f"{name[:-4]}.txt").write_text(short_text(sh) + "\n")
    import trim                                    # 1.10: what the Trim shorts tab works from
    trim.write_state(outdir, name, title=sh.get("title", ""), words=clip_words, length=total, frm=s0, to=s1, raw=raw,
                     fixes=used)
    log(f"  ✓ {name} ({total:.0f}s)")
    return dest


def short_text(sh: dict) -> str:
    """What Stephen pastes into his social media generator: the words of the short, nothing added."""
    return (f"{sh['_file'][:-4]}\nLength: {sh['_length']:.0f}s (from {mmss(sh['_from'])} to {mmss(sh['_to'])} in the episode)\n\n"
            f"Transcript:\n{sh['_text']}")


def find_workdrive(cfg: dict) -> Path | None:
    """The Amanda folder in WorkDrive TrueSync on this Mac, or None. deliver.workdrive_folder skips the search."""
    d = cfg.get("deliver", {})
    if d.get("workdrive_folder"):
        p = Path(d["workdrive_folder"]).expanduser()
        return p if p.is_dir() else None
    target = d.get("folder_name", "Videos To Be Posted - Shared With Amanda")
    roots = sorted((Path.home() / "Library/CloudStorage").glob("*WorkDrive*")) + sorted(Path.home().glob("Zoho WorkDrive*"))
    for root in roots:
        for dirpath, dirnames, _ in os.walk(root):
            if Path(dirpath).name == target:
                return Path(dirpath)
            if len(Path(dirpath).relative_to(root).parts) >= 4:
                dirnames[:] = []
            else:
                dirnames[:] = [x for x in dirnames if not x.startswith(".")]
    return None


def deliver(shorts: list[dict], sdir: Path, stem: str, cfg: dict) -> Path | None:
    """1.4's extra copy of the shorts for Amanda's review. Off since 1.11 (deliver.shorts_review_copy): the
    whole episode is in WorkDrive now."""
    d = cfg.get("deliver", {})
    if not d.get("shorts_review_copy", False) or not d.get("copy_to_workdrive", True) or not shorts:
        return None
    base = find_workdrive(cfg)
    if base is None:
        log("WorkDrive folder not found on this Mac, so the shorts stay in the Studio folder only. "
            "(Is TrueSync running? Or set deliver.workdrive_folder in config.json.)")
        return None
    dest = base / d.get("subfolder", "Green Effect - Shorts to review") / safe_name(stem, 60)
    dest.mkdir(parents=True, exist_ok=True)
    for sh in shorts:
        stem_s = sh["_file"][:-4]
        shutil.copy2(sdir / sh["_file"], dest / f"GE - {stem_s}.mp4")   # GE - : the Video Library files it under Green Effect
        if (sdir / f"{stem_s}.txt").exists():
            shutil.copy2(sdir / f"{stem_s}.txt", dest / f"GE - {stem_s}.txt")
    all_txt = sdir / "All shorts - transcripts.txt"
    if all_txt.exists():
        shutil.copy2(all_txt, dest / all_txt.name)
    log(f"Copied {len(shorts)} shorts and their transcripts to WorkDrive: {dest}")
    return dest


# ───────────────────────── 6. notes ─────────────────────────

def short_notes(sh: dict) -> list[str]:
    score = "your pick" if sh.get("own") else f"score {sh.get('score', '?')}/10"
    return [f"### {sh['_file'][:-4]}",
            f"- Length: {sh['_length']:.0f}s · from {mmss(sh['_from'])} to {mmss(sh['_to'])} in the episode · {score}",
            f"- On-screen hook: {sh.get('hook', '')}", "", "Caption:", "", sh.get("caption", ""), ""]


def write_notes(path: Path, stem: str, data: dict, shorts: list[dict], sents: list[dict],
                offset: float = 0.0, cuts: list | None = None, keep_shorts: str = "", end: float = 0.0) -> None:
    """sents are on the finished timeline; chapters are still in recording time, so `cuts` moves them (1.13).
    keep_shorts: the notes' shorts section from before, for a run that didn't make the shorts."""
    ep = data.get("episode", {})
    L = [f"# {stem}", ""]
    if ep.get("titles"):
        L += ["## Title options", *[f"{i}. {t}" for i, t in enumerate(ep["titles"], 1)], ""]
    if ep.get("description"):
        L += ["## Description", ep["description"], ""]
    if ep.get("chapters"):
        L += ["## Chapters (paste into the YouTube description)"]
        chs = tighten.chapters(ep["chapters"], cuts, end or max(c["start"] for c in ep["chapters"]) + 60)
        L += [f"{mmss(tighten.new_time(c['start'], cuts or []) + offset if k else 0)} {c['title']}" for k, c in enumerate(chs)] + [""]
    if ep.get("tags"):
        L += ["## Tags", ", ".join(ep["tags"]), ""]
    if shorts:
        L += ["## Shorts (best first)", ""]
        for sh in shorts:
            L += short_notes(sh)
    elif keep_shorts:
        L += [keep_shorts.strip(), ""]
    L += ["## Transcript", "", *[f"[{mmss(x['s'] + offset)}] {x['text']}" for x in sents], ""]
    path.write_text("\n".join(L))


# ───────────────────────── main ─────────────────────────

def load_config() -> dict:
    """Defaults from config.default.json (updated with the app), overlaid with your config.json."""
    def merge(base: dict, over: dict) -> dict:
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                merge(base[k], v)
            else:
                base[k] = v
        return base
    cfg = json.loads((APP / "config.default.json").read_text())
    user = APP / "config.json"
    if user.exists():
        try:
            merge(cfg, json.loads(user.read_text()))
        except json.JSONDecodeError as e:
            raise SystemExit(f"config.json has a typo near line {e.lineno} (a missing quote or comma). "
                             "Fix it, or copy config.backup.json over it.")
    return cfg


def load_env() -> None:
    env = APP / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def recording_check(src: Path, work: Path, cfg: dict, limit: float | None, ai: bool, first: bool = True) -> None:
    """1.12: tell him right away if the recording itself has a problem (check.py). Never stops the episode."""
    if not cfg.get("recording_check", True):
        return
    try:
        import check
        keyf = work / "check.json"
        st = src.stat()
        key = [st.st_size, round(st.st_mtime), limit]
        saved = library.read_json(keyf)
        if saved.get("key") != key:
            STATUS.progress(0.0, "Checking the recording")
            saved = {"key": key, "m": check.measure(FFMPEG, FFPROBE, src, limit)}
            keyf.write_text(json.dumps(saved))
        r = check.judge(saved["m"], ai)
        STATUS.set(check={"level": r["level"], "items": r["items"]})
        if not first:
            return
        if r["level"] == "ok":
            log("Recording check: sounds good.")
        for i in r["items"]:
            log(f"Recording check: {i['title']}. {i['text']}")
        if r["level"] == "redo":
            log(f"━━ Check your recording: {r['items'][0]['title']}")    # also a Mac notification
    except Exception as e:  # noqa: BLE001
        log(f"Couldn't check the recording ({e}).")


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser(description="Green Effect Studio")
    ap.add_argument("video", type=Path)
    ap.add_argument("--out", type=Path, help="output folder (default: next to the video)")
    ap.add_argument("--episode-only", action="store_true")
    ap.add_argument("--shorts-only", action="store_true")
    ap.add_argument("--replan", action="store_true", help="ask Claude for a fresh pick of shorts")
    ap.add_argument("--preview", type=float, help="only process the first N seconds (for testing)")
    ap.add_argument("--tighten", action="store_true", help="make the full episode again with the cuts he ticked")
    ap.add_argument("--sound-test", action="store_true", help="make short clips in each audio profile to compare")
    ap.add_argument("--sound-lab", action="store_true", help="make the two tracks and recommendation for the Sound lab")
    ap.add_argument("--save-sound", metavar="JSON", help="make these slider settings your sound (Sound lab)")
    ap.add_argument("--sound-lab-ai", action="store_true", help="add the AI-cleanup track to the Sound lab")
    ap.add_argument("--ai", choices=["on", "off"], help="with --save-sound: AI cleanup on or off")
    args = ap.parse_args()

    try:
        library.restore_settings(log)      # 1.11: a new Mac gets his settings back from WorkDrive
    except Exception as e:  # noqa: BLE001
        log(f"Couldn't check WorkDrive for saved settings ({e}).")
    cfg = load_config()
    given = args.video.expanduser()
    src = library.real_path(given) if given.exists() else given.resolve()
    if not src.exists():
        raise SystemExit(f"Can't find {src}")
    log(f"Recording: {src}" + (f"\n  (macOS passed it as {given})" if str(given) != str(src) else ""))
    stem = src.stem
    # 1.11: the episode folder ("home") is in WorkDrive; everything is made in its scratch folder on the Mac
    # ("out") and the finished files move into the episode folder at the end (library.publish).
    if args.out:
        out = args.out.expanduser().resolve()
        home = out if library.is_home(out) else None
    else:
        # 1.9: one folder per episode, with the recording moved inside
        try:
            library.migrate(cfg, log)
        except Exception as e:  # noqa: BLE001  tidying old episodes must never stop a new one
            log(f"Couldn't move older episodes into the library ({e}).")
        try:
            library.sync_pending(cfg, log)
        except Exception as e:  # noqa: BLE001
            log(f"Couldn't move earlier episodes to WorkDrive yet ({e}).")
        src, home = library.adopt(src, cfg, log)
        home = home.resolve()
    if home:
        home.mkdir(parents=True, exist_ok=True)
        out = library.settle(home, log)
        try:
            library.clean_stages(keep={out.name})
        except OSError:
            pass
    shown = home or out
    if not args.out:
        orig = library.meta(home).get("source") if home else None
        STATUS.set(video=str(src), name=src.name, out=str(shown), stage=str(out),
                   where=library.where(shown, library.studio_home(cfg, search=False)),
                   original=orig if orig and orig != str(src) and os.path.exists(orig) else "")
    work = out / ".work"
    work.mkdir(parents=True, exist_ok=True)
    fonts_link = work / "fonts"
    if not fonts_link.exists():
        fonts_link.symlink_to(FONTS, target_is_directory=True)

    info = probe(src)
    if args.tighten:                       # 1.13: only the full episode; the shorts stay as they are
        args.episode_only = True
        args.preview = args.preview or (float(library.meta(home).get("preview") or 0) or None if home else None)
    limit = args.preview
    duration = min(info["duration"], limit) if limit else info["duration"]
    if home:
        library.write_meta(home, name=stem, video=str(src), recorded=library.meta(home).get("recorded") or library.recorded(src),
                           duration=round(info["duration"], 1), preview=limit or 0)
    log(f"{src.name}: {info['width']}x{info['height']}, {duration / 60:.1f} min")
    if info["height"] < 2000 and not (args.episode_only or args.sound_test or args.sound_lab or args.save_sound or args.sound_lab_ai):
        log("Tip: record in 4K if you can — shorts are cropped from the middle and stay sharper.")
    t0 = time.time()

    if args.sound_lab:
        print(sound_lab(src, info, out, cfg) / "lab.json")
        return
    if args.sound_lab_ai:
        print(sound_lab_ai(src, info, out, work, cfg) / "lab.json")
        return
    if args.save_sound:
        ai = {"on": True, "off": False}.get(args.ai or "")
        print(json.dumps(save_sound(src, info, json.loads(args.save_sound), ai, out)))
        try:
            library.backup_settings(load_config(), log=lambda *_: None)
        except Exception:  # noqa: BLE001
            pass
        return
    if args.sound_test:
        STATUS.set(state="running", pid=os.getpid(), video=str(src), name=src.name, out=str(shown), mode="soundtest",
                   duration=duration, resolution=f"{info['width']}x{info['height']}", started=t0,
                   steps=["Sound test"], skipped=[])
        STATUS.step(1)
        tdir = sound_test(src, info, out, work, cfg)
        log(f"Sound test ready in {(time.time() - t0) / 60:.1f} min:\n    {tdir}")
        STATUS.set(state="done", finished=time.time(), progress=1.0, detail="", soundtest=str(tdir),
                   choices=[l[4:] for l, _, _ in SOUND_TEST])
        if home:
            library.write_meta(home, soundtest=time.time())
        if IS_MAC:
            subprocess.run(["open", str(tdir)])
        return

    STATUS.set(state="running", pid=os.getpid(), video=str(src), name=src.name, out=str(shown),
               duration=duration, resolution=f"{info['width']}x{info['height']}", started=t0, steps=STEPS,
               skipped=[4] if args.shorts_only else [5] if args.episode_only else [],
               weights=[0.35, 0.12, 0.08, 0.27, 0.18] if ai_on(cfg["audio"]) else None)

    log("━━ Step 1/5 · Clean up audio")
    STATUS.step(1)
    ai = ai_on(cfg["audio"])
    recording_check(src, work, cfg, limit, ai)
    clean = clean_audio(src, work, cfg, limit, duration)
    if ai and not library.read_json(work / "sound.json").get("ai"):
        recording_check(src, work, cfg, limit, False, first=False)     # AI didn't work: don't say it fixed things
    log("━━ Step 2/5 · Transcribe")
    STATUS.step(2)
    words = transcribe(clean, work, cfg)
    log("━━ Step 3/5 · Pick shorts + write show notes (Claude)")
    STATUS.step(3)
    data = plan(words, work, cfg, duration, args.replan)
    words = apply_corrections(words, data.get("corrections", []))
    import content
    pack = content.start(sentences(words), data, cfg, work, args.replan, ask_claude, log)   # beside steps 4 and 5
    import review
    check = review.start(sentences(words), words, data, cfg, work, args.replan, ask_claude, log)
    # 1.13: ums, pauses and lines he ticked. 1.14: any part, and lines he recorded again.
    import fixes
    import own
    import texts
    tj = tighten.load(work)
    fx = fixes.ready(library.read_json(work / fixes.NAME).get("applied") or [], home, work, cfg)
    cuts = tighten.build(tj.get("applied") or [], [(f["s"], f["e"], f["len"], k) for k, f in fx.items()], duration)
    ewords, off = tighten.retime(words, cuts, {k: f["words"] for k, f in fx.items()}), intro_len(cfg)
    changes = [{"old": x} for x in tj.get("told") or []] + [{"old": f["old"], "new": f["new"]} for f in fx.values()]
    mine = [o for o in own.load(work, shown) if float(o["start"]) < duration]   # 1.13: shorts he asked for
    redo = fixes.stale_shorts(home, words, data, mine, cfg, duration, info["duration"], fx) \
        if home and args.episode_only else []
    if redo:
        STATUS.set(skipped=[])
    old_notes = shown / f"{stem} - Show Notes.md"
    m = re.search(r"^## Shorts \(best first\)\n.*?(?=^## Transcript)", old_notes.read_text(), re.S | re.M) \
        if old_notes.is_file() and args.episode_only else None
    keep_shorts = m.group(0) if m else ""

    made: list[Path] = []
    if not args.shorts_only:
        log("━━ Step 4/5 · Full episode")
        STATUS.step(4)
        made += render_episode(src, info, clean, ewords, work, out, cfg, limit, stem, cuts, fx)

    done_shorts: list[dict] = []
    if not args.episode_only:
        log("━━ Step 5/5 · Shorts")
        STATUS.step(5)
        sdir = out / "Shorts"
        sdir.mkdir(exist_ok=True)
        import trim
        trims = trim.keep_edits(shown / "Shorts")   # 1.10: trims he saved, put back on the new shorts if the words match
        for old in [*sdir.glob("[0-9][0-9] - *.mp4"), *sdir.glob("[0-9][0-9] - *.txt")]:  # clear an earlier run
            old.unlink()
        for d in (sdir / ".trim", sdir / ".originals", trim.tdir(sdir), trim.originals(sdir),
                  *(sdir / sub for sub, _, _ in SIZES.values())):
            shutil.rmtree(d, ignore_errors=True)
        picks = sorted(data.get("shorts", []), key=lambda x: -int(x.get("score", 0)))
        picks = [p for p in picks if float(p["start"]) < duration][: shorts_target(cfg, duration)]
        picks += mine
        for n, sh in enumerate(picks, 1):
            if render_short(n, sh, words, src, info, clean, work, sdir, cfg, of=len(picks), cuts=cuts, fixes=fx):
                done_shorts.append(sh)
        own.save(work, mine)
        made += [sdir]
    redone: dict = {}
    if redo:
        log(f"━━ Step 5/5 · {len(redo)} short{'s' if len(redo) > 1 else ''} with a line that changed")
        STATUS.step(5)
        redone = fixes.redo_shorts(redo, home, out, words, src, info, clean, work, cfg, cuts, fx)

    delivered = None
    retrimmed: dict = {}
    STATUS.progress(1.0, "Transcripts and show notes")
    if done_shorts:
        (out / "Shorts" / "All shorts - transcripts.txt").write_text(
            "\n\n----------\n\n".join(short_text(sh) for sh in done_shorts) + "\n")
        if trims:
            try:
                retrimmed = trim.reapply(out, trims, log)
            except Exception as e:  # noqa: BLE001  the untrimmed shorts are fine
                log(f"Couldn't put your trims back ({e}). Trim them again in the Trim shorts tab.")
        try:
            delivered = deliver(done_shorts, out / "Shorts", stem, cfg)
        except Exception as e:  # noqa: BLE001
            log(f"Couldn't copy the shorts to WorkDrive ({e}); they are in the Studio folder.")
    notes, texts_ok = out / f"{stem} - Show Notes.md", True
    if changes:
        if pack:
            STATUS.progress(1.0, "Finishing the content pack")
            pack.wait()
        STATUS.progress(1.0, "Checking the show notes against your changes")
        data, mine, new, texts_ok = texts.update(data, mine, pack.data if pack else None, changes, cfg, work, ask_claude, log)
        if pack:
            pack.data = new
        for sh in done_shorts:                 # the captions in the notes come from these
            was = next((x for x in [*data.get("shorts", []), *mine] if x.get("title") == sh.get("title")
                        and x.get("start") == sh.get("start")), sh)
            sh.update(caption=was.get("caption", ""), hook=was.get("hook", ""))
    if args.episode_only and home:
        import trim
        try:
            keep_shorts = trim.move_times(home, words, data, cfg, duration, info["duration"], cuts, off, keep_shorts, mine)
        except OSError as e:
            log(f"Couldn't update the times in the shorts' transcripts ({e}).")
    write_notes(notes, stem, data, done_shorts, sentences(ewords), off, cuts, keep_shorts, duration)
    if delivered:
        notes.write_text(f"Shorts and transcripts copied to WorkDrive for review: {delivered}\n\n" + notes.read_text())
    for name, length in retrimmed.items():
        trim.refresh_notes(out, name, length, True)
    for name, (length, trimmed) in redone.items():
        trim.refresh_notes(out, name, length, trimmed)
    made.append(notes)
    pack_file = out / f"{stem} - {content.NAME}"
    if pack:
        STATUS.progress(1.0, "Finishing the content pack")
        if pack.save(pack_file, stem):
            made.append(pack_file)

    found = check.get() if check else None
    if cfg.get("thumbnails", {}).get("make", True):
        try:
            import thumbs
            log("Making 3 thumbnails…")
            STATUS.progress(1.0, "Picking photos for the thumbnails")
            made += thumbs.make(FFMPEG, src, duration, found, data, work, out, stem, APP, args.replan)
        except Exception as e:  # noqa: BLE001  nice to have: never lose the episode over it
            log(f"Couldn't make the thumbnails ({e}).")

    if home:
        STATUS.progress(1.0, "Saving to WorkDrive" if library.in_cloud(home) else "Saving")
        try:
            library.publish(out, home, log, shorts=not args.episode_only)
        except OSError as e:
            raise SystemExit(f"Couldn't move the finished files into {home} ({e}). They are safe in {out}. "
                             "Press Try again.")
        library.write_meta(home, finished=time.time(), workdrive=None if args.episode_only else str(delivered or ""),
                           shorts=None if args.episode_only else len(done_shorts),
                           intro=None if args.shorts_only else off,
                           cuts=None if args.shorts_only else [list(c) for c in cuts])   # what this episode leaves out
        try:
            library.backup_settings(cfg, log)
        except Exception as e:  # noqa: BLE001
            log(f"Couldn't back up your settings ({e}).")
    log(f"Done in {(time.time() - t0) / 60:.1f} min. Everything is in:\n    {shown}")
    STATUS.set(state="done", finished=time.time(), progress=1.0, detail="", pack=pack_file in made,
               flags=None if found is None else sum(
                   not f.get("ok") and not any(s <= f["s"] + 0.05 and e >= f["e"] - 0.05 for s, e, *_ in cuts)
                   for f in found["flags"]), tightened=len(cuts), redone=len(redone), texts_ok=texts_ok,
               shorts=len(done_shorts), workdrive=str(delivered or ""))
    for p in made:
        print(f"      • {p.name}")
    if IS_MAC:
        subprocess.run(["open", str(shown)])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        STATUS.set(state="failed", finished=time.time(), error="Stopped.")
        sys.exit("\nStopped.")
    except SystemExit as exc:
        if exc.code not in (None, 0):
            STATUS.set(state="failed", finished=time.time(), error=str(exc.code).strip()[-600:])
        raise
    except BaseException as exc:
        STATUS.set(state="failed", finished=time.time(), error=f"{type(exc).__name__}: {exc}"[-600:])
        raise
