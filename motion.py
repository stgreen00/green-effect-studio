"""Green Effect Studio: the motion layer for shorts (1.4.0).

Everything here is drawn with Pillow and handed to ffmpeg, so it runs on the Mac with nothing new to
install beyond the Pillow wheel (uv installs it from requirements.txt on update).

What it makes, per short:
- an overlay video with alpha (QuickTime Animation): the hook card, whose box wipes open and whose
  words slide up one at a time inside it, a lime rule drawing under it, and up to three "pops"
  (a number or key phrase that lifts in mid-frame when it is said);
- one end card for the run: logo, show name, tagline and the call-to-action, animated;
- the sound effects: a whoosh on the hook and each pop, a soft hit on the end card.

House style (Stephen, 27 Nov 2026): no fades, words slide up inside a mask, something always moving.
"""
from __future__ import annotations

import math
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920


# ───────────────────────── helpers ─────────────────────────

def ease_out(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 4


def ease_io(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def prog(t: float, a: float, b: float) -> float:
    return min(max((t - a) / (b - a), 0.0), 1.0)


def rgb(hex_color: str, alpha: int = 255) -> tuple:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def font(fonts: Path, name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(fonts / name), size)


def text_w(f: ImageFont.FreeTypeFont, s: str) -> int:
    return int(math.ceil(f.getlength(s)))


# ───────────────────────── the hook card ─────────────────────────

class Hook:
    """A black card with the hook in Anton; the highlight word in yellow."""

    def __init__(self, text: str, highlight: str, fonts: Path, hk: dict, mo: dict):
        self.words = text.upper().split()
        hl = "".join(ch for ch in (highlight or "").upper() if ch.isalnum())
        self.hl = [("".join(ch for ch in w if ch.isalnum()) == hl and bool(hl)) for w in self.words]
        size = int(hk.get("size", 100) * 0.92)
        while True:
            self.f = font(fonts, "Anton-Regular.ttf", size)
            self.lines = self._wrap(W - 2 * 90 - 2 * 34)
            if len(self.lines) <= 2 or size <= 60:
                break
            size -= 6
        self.space = text_w(self.f, " ")
        asc, desc = self.f.getmetrics()
        self.lh = asc + desc
        self.pad_x, self.pad_y = 34, 18
        widths = [sum(text_w(self.f, self.words[i]) for i in ln) + self.space * (len(ln) - 1) for ln in self.lines]
        self.box_w = max(widths) + 2 * self.pad_x
        self.box_h = len(self.lines) * self.lh + 2 * self.pad_y
        self.x0 = (W - self.box_w) // 2
        self.y0 = round(H * hk.get("top_margin_pct", 11) / 100)
        self.text_c = rgb(hk.get("text_color", "#ffffff"))
        self.hl_c = rgb(hk.get("highlight_color", "#fdfd4f"))
        self.box_c = rgb(hk.get("box_color", "#000000"), 235)
        self.rule_c = rgb(mo.get("accent_color", "#a2e743"))
        # word positions
        self.pos = {}
        for li, ln in enumerate(self.lines):
            lw = sum(text_w(self.f, self.words[i]) for i in ln) + self.space * (len(ln) - 1)
            x = self.x0 + (self.box_w - lw) // 2
            y = self.y0 + self.pad_y + li * self.lh
            for i in ln:
                self.pos[i] = (x, y)
                x += text_w(self.f, self.words[i]) + self.space
        self.word_img = []
        for i, w in enumerate(self.words):
            im = Image.new("RGBA", (text_w(self.f, w) + 4, self.lh + 4), (0, 0, 0, 0))
            ImageDraw.Draw(im).text((0, 0), w, font=self.f, fill=self.hl_c if self.hl[i] else self.text_c)
            self.word_img.append(im)
        self.done_at = 0.22 + 0.07 * len(self.words) + 0.34 + 0.3

    def _wrap(self, max_w: int) -> list[list[int]]:
        lines, cur, cur_w = [], [], 0
        sp = text_w(self.f, " ")
        for i, w in enumerate(self.words):
            ww = text_w(self.f, w)
            if cur and cur_w + sp + ww > max_w:
                lines.append(cur)
                cur, cur_w = [], 0
            cur_w = ww if not cur else cur_w + sp + ww
            cur.append(i)
        if cur:
            lines.append(cur)
        return lines

    def draw(self, canvas: Image.Image, t: float) -> None:
        d = ImageDraw.Draw(canvas)
        # 1. the box opens from the centre outward
        o = ease_out(prog(t, 0.0, 0.22))
        if o <= 0:
            return
        half = self.box_w * o / 2
        cx = self.x0 + self.box_w / 2
        d.rounded_rectangle([cx - half, self.y0, cx + half, self.y0 + self.box_h], radius=16, fill=self.box_c)
        # 2. words slide up inside their line (a mask the height of the line)
        for i, im in enumerate(self.word_img):
            p = ease_out(prog(t, 0.14 + 0.07 * i, 0.48 + 0.07 * i))
            if p <= 0:
                continue
            x, y = self.pos[i]
            off = round((1 - p) * self.lh)
            visible = im.crop((0, 0, im.width, max(0, im.height - off)))
            if visible.height > 0:
                canvas.alpha_composite(visible, (int(x), int(y + off)))
        # 3. a lime rule draws under the card, left to right
        r = ease_out(prog(t, 0.22 + 0.07 * len(self.words), 0.56 + 0.07 * len(self.words)))
        if r > 0:
            ry = self.y0 + self.box_h + 10
            d.rounded_rectangle([self.x0, ry, self.x0 + self.box_w * r, ry + 8], radius=4, fill=self.rule_c)


# ───────────────────────── pops ─────────────────────────

class Pop:
    """A number or key phrase that lifts in mid-frame when it is said, holds, then slides away."""

    HOLD = 1.35

    def __init__(self, text: str, t0: float, fonts: Path, mo: dict):
        self.t0 = t0
        f = font(fonts, "Anton-Regular.ttf", 132)
        while text_w(f, text.upper()) > W - 260 and f.size > 70:
            f = font(fonts, "Anton-Regular.ttf", f.size - 8)
        tw = text_w(f, text.upper())
        asc, desc = f.getmetrics()
        pw, ph = tw + 2 * 46, asc + desc + 2 * 20
        self.img = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        d = ImageDraw.Draw(self.img)
        d.rounded_rectangle([0, 0, pw - 1, ph - 1], radius=22, fill=rgb(mo.get("pop_color", "#a2e743")))
        d.text((46, 18), text.upper(), font=f, fill=rgb(mo.get("pop_text_color", "#000000")))
        self.cy = round(H * mo.get("pop_y_pct", 36) / 100)

    def draw(self, canvas: Image.Image, t: float) -> None:
        a = prog(t, self.t0, self.t0 + 0.24)
        z = prog(t, self.t0 + 0.24 + self.HOLD, self.t0 + 0.24 + self.HOLD + 0.22)
        if a <= 0 or z >= 1:
            return
        # in: slides up and grows; out: keeps rising and is wiped from below (no fade)
        s = 0.86 + 0.14 * ease_out(a)
        im = self.img if s >= 0.999 else self.img.resize((max(1, round(self.img.width * s)),
                                                          max(1, round(self.img.height * s))), Image.BICUBIC)
        y = self.cy - im.height / 2 + (1 - ease_out(a)) * 70 - ease_io(z) * 60
        if z > 0:
            keep = max(0, round(im.height * (1 - ease_io(z))))
            im = im.crop((0, 0, im.width, keep))
            if keep == 0:
                return
        canvas.alpha_composite(im, (int((W - im.width) / 2), int(y)))


def pop_time(say: str, clip_words: list[dict]) -> float | None:
    """When the phrase is first said in the clip (on the tightened timeline)."""
    norm = lambda s: "".join(ch for ch in s.lower() if ch.isalnum())
    want = [norm(w) for w in say.split() if norm(w)]
    if not want:
        return None
    got = [norm(w["w"]) for w in clip_words]
    for i in range(len(got) - len(want) + 1):
        if got[i:i + len(want)] == want:
            return clip_words[i]["s"]
    # the number may be transcribed differently ("sixty-five thousand" vs "$65,000"): try the first word
    for i, g in enumerate(got):
        if g == want[0]:
            return clip_words[i]["s"]
    return None


# ───────────────────────── rendering ─────────────────────────

def _encode_rgba(frames, fps: int, dest: Path, ffmpeg: str) -> None:
    """Pipe RGBA frames into a QuickTime Animation file (keeps the alpha)."""
    p = subprocess.Popen([ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
                          "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "qtrle", str(dest)],
                         stdin=subprocess.PIPE)
    last_key, last_bytes = None, None
    for key, img in frames:
        if key is None or key != last_key:
            last_bytes = img().tobytes()
            last_key = key
        p.stdin.write(last_bytes)
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError(f"ffmpeg could not write {dest.name}")


def render_overlay(dest: Path, total: float, fps: int, hook: Hook | None, pops: list[Pop], ffmpeg: str) -> Path:
    n = max(1, int(round(total * fps)))
    blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    def frames():
        for k in range(n):
            t = k / fps
            busy = (hook is not None and t < hook.done_at) or any(
                p.t0 - 0.05 <= t <= p.t0 + 0.24 + Pop.HOLD + 0.3 for p in pops)
            # identical frames are written once and repeated: the hold is free
            key = None if busy else ("hold", tuple(p.t0 < t for p in pops))

            def make(t=t):
                c = blank.copy()
                if hook is not None:
                    hook.draw(c, t)
                for p in pops:
                    p.draw(c, t)
                return c
            yield key, make

    _encode_rgba(frames(), fps, dest, ffmpeg)
    return dest


def render_end_card(dest: Path, fps: int, seconds: float, fonts: Path, logo: Path, cfg: dict, ffmpeg: str,
                    sfx: Path | None) -> Path:
    """The last seconds of every short: logo, show name, tagline and the call to action."""
    mo, cta = cfg["shorts"]["motion"], cfg["episode"]["cta"]
    lime, yellow = rgb(mo.get("accent_color", "#a2e743")), rgb(cta.get("highlight_color", "#fdfd4f"))
    f_name = font(fonts, "Anton-Regular.ttf", 112)
    f_tag = font(fonts, "Montserrat-SemiBold.ttf", 40)
    f_c1 = font(fonts, "Montserrat-Black.ttf", 50)
    f_c2 = font(fonts, "Montserrat-ExtraBold.ttf", 46)
    logo_im = Image.open(logo).convert("RGBA") if logo.exists() else None
    if logo_im is not None:
        s = 340 / max(logo_im.size)
        logo_im = logo_im.resize((round(logo_im.width * s), round(logo_im.height * s)), Image.LANCZOS)
    name = cfg.get("show_name", "The Green Effect Podcast").upper()
    while text_w(f_name, name) > W - 140 and f_name.size > 60:  # the show name always fits the frame
        f_name = font(fonts, "Anton-Regular.ttf", f_name.size - 4)
    # one soft glow, drawn once and drifted each frame (blurred, so no rings)
    glow_mask = Image.new("L", (1400, 1400), 0)
    ImageDraw.Draw(glow_mask).ellipse([300, 300, 1100, 1100], fill=70)
    glow_mask = glow_mask.filter(ImageFilter.GaussianBlur(160))
    glow = Image.new("RGBA", glow_mask.size, lime)
    glow.putalpha(glow_mask)
    lines = [(name, f_name, (255, 255, 255, 255), 860), (cfg.get("tagline", ""), f_tag, (196, 197, 200, 255), 1010),
             (cta.get("line1", ""), f_c1, lime, 1180), (cta.get("line2", ""), f_c2, yellow, 1260)]
    n = int(round(seconds * fps))

    def frame(t):
        c = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        d = ImageDraw.Draw(c)
        # a slow lime glow that drifts: something always moving
        cx, cy = W / 2 + math.sin(t * 1.3) * 60, 640 + math.cos(t * 1.1) * 40
        c.alpha_composite(glow, (int(cx - glow.width / 2), int(cy - glow.height / 2)))
        # the rule wipes across first, then the logo rises out of it
        rw = ease_out(prog(t, 0.0, 0.3)) * 760
        d.rounded_rectangle([W / 2 - rw / 2, 800, W / 2 + rw / 2, 810], radius=5, fill=lime)
        if logo_im is not None:
            p = ease_out(prog(t, 0.12, 0.5))
            keep = round(logo_im.height * p)
            if keep > 0:
                part = logo_im.crop((0, 0, logo_im.width, keep))
                c.alpha_composite(part, ((W - logo_im.width) // 2, 780 - keep))
        # each line slides up inside its own band
        for k, (txt, f, col, y) in enumerate(lines):
            if not txt:
                continue
            p = ease_out(prog(t, 0.35 + 0.12 * k, 0.75 + 0.12 * k))
            if p <= 0:
                continue
            asc, desc = f.getmetrics()
            band = Image.new("RGBA", (W, asc + desc + 8), (0, 0, 0, 0))
            ImageDraw.Draw(band).text((W / 2, 0), txt, font=f, fill=col, anchor="ma")
            off = round((1 - p) * band.height)
            vis = band.crop((0, 0, W, band.height - off))
            if vis.height:
                c.alpha_composite(vis, (0, y + off))
        return c.convert("RGB")

    silent = dest.with_suffix(".v.mp4")
    p = subprocess.Popen([ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                          "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                          "-crf", "18", "-pix_fmt", "yuv420p", str(silent)], stdin=subprocess.PIPE)
    for k in range(n):
        p.stdin.write(frame(k / fps).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg could not write the end card")
    audio = ["-i", str(sfx)] if sfx else ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(silent), *audio, "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                    "-t", f"{seconds:.3f}", str(dest)], check=True)
    silent.unlink(missing_ok=True)
    return dest


# ───────────────────────── sound effects (made here, no library needed) ─────────────────────────

SR = 48000


def _band_noise(n: int, lo: float, hi: float, rng) -> np.ndarray:
    x = rng.standard_normal(n)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1 / SR)
    m = np.clip((f - lo * 0.8) / (lo * 0.2 + 1e-9), 0, 1) * np.clip((hi * 1.25 - f) / (hi * 0.25), 0, 1)
    return np.fft.irfft(X * m, n)


def _norm(x: np.ndarray) -> np.ndarray:
    return x / (np.max(np.abs(x)) + 1e-9)


def whoosh(dur: float = 0.45, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n) / SR
    k = t / dur
    x = _band_noise(n, 300, 1800, rng) * (1 - k) + _band_noise(n, 1500, 6500, rng) * k
    return _norm(x * np.sin(np.pi * k) ** 2)


def soft_hit(f0: float = 96, dur: float = 0.9) -> np.ndarray:
    n = int(dur * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * f0 * t) + 0.3 * np.sin(2 * np.pi * f0 * 2 * t)
    return _norm(body * np.minimum(t / 0.006, 1) * np.exp(-t / (dur * 0.3)))


def write_wav(path: Path, mono: np.ndarray, gain: float) -> Path:
    x = np.clip(mono * gain, -1, 1)
    st = np.repeat((x * 32767).astype(np.int16)[:, None], 2, axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(st.tobytes())
    return path


def sfx_track(path: Path, total: float, events: list[tuple[float, str]], gain: float) -> Path:
    """One stereo WAV the length of the short, with each effect placed at its time."""
    n = int(total * SR) + SR
    mix = np.zeros(n)
    for k, (t0, kind) in enumerate(events):
        s = whoosh(0.42, seed=k + 3) * 0.8 if kind == "whoosh" else soft_hit(140, 0.5) * 0.6
        i = max(0, int(t0 * SR))
        s = s[: max(0, n - i)]
        mix[i:i + len(s)] += s
    return write_wav(path, mix[: int(total * SR)], gain)
