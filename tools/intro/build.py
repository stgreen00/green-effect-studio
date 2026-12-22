#!/usr/bin/env python3
"""Makes assets/intro/<style>/: intro.mp4 and outro.mp4 (silent) + intro.flac and outro.flac. Needs Node with
Playwright, ffmpeg and the three CC0 tracks. Only run when the look, the phone number or the music changes; the Mac app just
uses the finished files.

    build.py MUSIC_FOLDER [style ...]      MUSIC_FOLDER holds Inspiration.mp3, City_Sunshine.mp3, Funky_Energy_Loop.mp3
"""
import json
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent.parent / "assets" / "intro"
FPS, TAIL, LEAD = 30, 1.6, 1.5         # music runs on under his first words, and comes in under his last ones
# start/end: where the intro and outro begin in the track (on the beat); lengths are whole frames
STYLES = {
    "uplift": {"track": "Inspiration", "beat": 0.5, "intro": 5.0, "start": 1.31, "outro": 9.0, "end": 123.31},
    "groove": {"track": "City_Sunshine", "beat": 0.7075, "intro": 5.6667, "start": 22.64, "outro": 9.0, "end": 174.12},
    "funk": {"track": "Funky_Energy_Loop", "beat": 0.5218, "intro": 5.2333, "start": 8.35, "outro": 9.0, "end": 100.18},
}


def frames(url, n, folder):
    subprocess.run(["node", str(HERE / "frames.js"), url, str(n), str(FPS), folder], check=True)


def run(*a):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, a)], check=True)


def music(track, dest, start, length, fades):
    cut = f"atrim=start={start}:duration={length},asetpts=PTS-STARTPTS,aresample=48000"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", track, "-af", cut + ",loudnorm=print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    gain = -18.0 - float(json.loads(r[r.rfind("{"):r.rfind("}") + 1])["input_i"])
    run("-i", track, "-af", f"{cut},volume={gain:.2f}dB,{fades},alimiter=limit=0.7:level=false", "-ar", 48000, "-ac", 2,
        "-sample_fmt", "s16", dest)


def main():
    src, want = Path(sys.argv[1]), sys.argv[2:] or list(STYLES)
    for name in want:
        s, d = STYLES[name], OUT / name
        d.mkdir(parents=True, exist_ok=True)
        track = src / f"{s['track']}.mp3"
        i, o = s["intro"], s["outro"]
        music(track, d / "intro.flac", s["start"], i + TAIL, f"afade=t=in:d=0.02,afade=t=out:st={i - .2:.3f}:d={TAIL + .2:.2f}:curve=qsin")
        music(track, d / "outro.flac", s["end"] - LEAD, LEAD + o, f"afade=t=in:d={LEAD}:curve=qsin,afade=t=out:st={LEAD + o - 1.6:.3f}:d=1.6")
        for kind, length in (("intro", i), ("outro", o)):
            n = round(length * FPS)
            url = (HERE / "intro.html").as_uri() + "?" + urllib.parse.urlencode(
                {"style": name, "kind": kind, "len": n / FPS, "beat": s["beat"]})
            with tempfile.TemporaryDirectory() as t:
                frames(url, n, t)
                run("-framerate", FPS, "-i", f"{t}/%04d.jpg", "-c:v", "libx264", "-preset", "slow", "-crf", 17,
                    "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                    "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-movflags", "+faststart", d / f"{kind}.mp4")
        (d / "info.json").write_text(json.dumps({"intro": round(i * FPS) / FPS, "tail": TAIL, "outro": round(o * FPS) / FPS, "lead": LEAD}))
        print(name, "done", flush=True)


if __name__ == "__main__":
    main()
