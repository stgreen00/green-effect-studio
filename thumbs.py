"""Green Effect Studio 1.13: three YouTube thumbnails per episode (1280x720 JPG), a real frame of him with a few bold
words in the brand colours. "<episode> - Thumbnail 1.jpg" to 3.

- Frames: 60 moments across the recording, scored on a sharp face, open eyes, looking at the camera and a bit of a
  smile. thumbs.json keeps the best ones, so "Different photo" just takes the next.
- His face is never altered: only cropped, with a touch of contrast on the whole picture.
- The words come from review.json (Claude), else from the hooks of the best shorts. He can change them on the page.
- The bottom right corner stays free: YouTube puts the video's length there.
- Needs Pillow, installed on first use (not in requirements.txt: a change there upgrades every library on his Mac).
"""
from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NAME = "thumbs.json"
W, H = 1280, 720
LIME, YELLOW, WHITE, BLACK = (162, 231, 67), (253, 253, 79), (255, 255, 255), (0, 0, 0)
STYLES = ("full", "panel", "strips")
SAMPLES = 60


def ensure_pillow(app: Path) -> None:
    try:
        import PIL  # noqa: F401
        return
    except ImportError:
        pass
    uv = app / "bin" / "uv"
    cmd = [str(uv), "pip", "install", "--quiet", "--python", sys.executable, "pillow"] if uv.exists() else \
        [sys.executable, "-m", "pip", "install", "--quiet", "pillow"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise RuntimeError("couldn't install the picture library: " + (r.stderr or r.stdout)[-200:])


# ───────────────────────── picking frames ─────────────────────────

def frame(ffmpeg: str, src: Path, t: float, width: int | None = None):
    """One picture from the recording, as a BGR array."""
    import cv2
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
                          *(["-vf", f"scale={width}:-2"] if width else []), "-f", "image2pipe", "-c:v",
                          "bmp", "-"], capture_output=True, timeout=120).stdout
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None


def _look(det, img) -> dict | None:
    """Face box (0-1) and how good this moment looks."""
    import cv2
    h, w = img.shape[:2]
    det.setInputSize((w, h))
    _, faces = det.detect(img)
    if faces is None or not len(faces):
        return None
    f = max(faces.tolist(), key=lambda r: r[2] * r[3])
    x, y, fw, fh = f[:4]
    (rx, ry), (lx, ly), (nx, ny), (mrx, _), (mlx, _) = [(f[4 + 2 * i], f[5 + 2 * i]) for i in range(5)]
    eye = ((lx - rx) ** 2 + (ly - ry) ** 2) ** 0.5
    if fw < 0.05 * w or eye < 8 or f[14] < 0.75:
        return None
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    crop = grey[max(0, int(y)):int(y + fh), max(0, int(x)):int(x + fw)]
    if crop.size == 0:
        return None
    sharp = cv2.Laplacian(cv2.resize(crop, (160, 200)), cv2.CV_64F).var()
    opened = []
    for ex, ey in ((rx, ry), (lx, ly)):                 # an open eye has a dark iris next to white; a closed one doesn't
        r = eye * 0.22
        p = grey[max(0, int(ey - r * .7)):int(ey + r * .7) + 1, max(0, int(ex - r)):int(ex + r) + 1]
        if p.size == 0:
            return None
        opened.append(float(p.std()))
    return {"box": [x / w, y / h, fw / w, fh / h], "sharp": sharp ** 0.5, "eyes": min(opened),
            "turn": abs((nx - (rx + lx) / 2) / eye), "smile": abs(mlx - mrx) / eye}


def pick_frames(ffmpeg: str, src: Path, duration: float, model: Path, progress=lambda f: None) -> list[dict]:
    """The best moments first: [{"t", "box"}], spread over the recording."""
    import cv2
    det = cv2.FaceDetectorYN.create(str(model), "", (640, 360), 0.7)
    a, b = min(2.0, duration * 0.1), max(duration * 0.97, duration - 5)
    times = [a + (b - a) * i / max(1, SAMPLES - 1) for i in range(SAMPLES)]
    cands = []
    with ThreadPoolExecutor(4) as ex:
        for n, (t, img) in enumerate(zip(times, ex.map(lambda t: frame(ffmpeg, src, t, 960), times))):
            progress((n + 1) / len(times))
            d = _look(det, img) if img is not None else None
            if d:
                cands.append({"t": round(t, 3), **d})
    if not cands:                                       # no face: a few evenly spaced pictures still make a thumbnail
        return [{"t": round(a + (b - a) * q, 3), "box": None} for q in (0.2, 0.5, 0.8, 0.35, 0.65)]

    def z(key: str) -> dict:
        v = [c[key] for c in cands]
        m, s = statistics.median(v), statistics.pstdev(v) or 1.0
        return {id(c): max(-2.5, min(2.5, (c[key] - m) / s)) for c in cands}
    sharp, eyes, turn, smile = z("sharp"), z("eyes"), z("turn"), z("smile")
    for c in cands:
        k = id(c)
        c["score"] = 1.2 * eyes[k] + 0.6 * sharp[k] + 0.9 * smile[k] - 0.8 * turn[k]
    cands.sort(key=lambda c: -c["score"])
    out, gap = [], max(1.0, (b - a) / 25)
    for c in cands:
        if all(abs(c["t"] - o["t"]) >= gap for o in out):
            out.append(c)
        if len(out) >= 15:
            break
    return [{"t": c["t"], "box": [round(v, 4) for v in c["box"]], "score": round(c["score"], 2)} for c in out]


# ───────────────────────── drawing ─────────────────────────

def _place(img, box, w: int, h: int, want_x: float, tall: float):
    """Crop to w:h with the face at want_x across, its height about `tall` of the picture, eyes in the upper half."""
    from PIL import Image
    iw, ih = img.size
    fx, fy, fh = (box[0] + box[2] / 2, box[1] + box[3] / 2, box[3]) if box else (0.5, 0.4, 0.3)
    ch = min(ih, max(fh * ih / tall, ih * 0.4))         # never zoom in past 2.5x
    cw = ch * w / h
    limit = min(iw, fx * iw / want_x, (1 - fx) * iw / (1 - want_x))
    if cw > limit:
        cw = max(min(limit, iw), min(iw, ih * 0.4 * w / h))
        ch = cw * h / w
    left = min(max(fx * iw - want_x * cw, 0), iw - cw)
    top = min(max(fy * ih - 0.45 * ch, 0), ih - ch)
    return img.crop((round(left), round(top), round(left + cw), round(top + ch))).resize((w, h), Image.LANCZOS)


def _font(fonts: Path, size: int):
    from PIL import ImageFont
    return ImageFont.truetype(str(fonts / "Anton-Regular.ttf"), size)


def _layout(words: list[str], fonts: Path, width: int, height: int, lead: float, most: int = 250):
    """Break the words over lines so the letters are as big as they can be."""
    n, best = len(words), (0, [words])
    for mask in range(1 << max(0, n - 1)):
        lines, cur = [], [words[0]]
        for i in range(1, n):
            if mask >> (i - 1) & 1:
                lines.append(cur)
                cur = []
            cur.append(words[i])
        lines.append(cur)
        if len(lines) > 4:
            continue
        f = _font(fonts, 100)
        wide = max(f.getlength(" ".join(ln)) for ln in lines)
        size = int(min(most, 100 * width / wide, height / (len(lines) * lead)))
        if size > best[0]:
            best = (size, lines)
    return best


def draw(img_bgr, box, text: str, highlight: str, style: str, assets: Path, dest: Path) -> Path:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
    img = Image.fromarray(img_bgr[:, :, ::-1])
    img = ImageEnhance.Contrast(img).enhance(1.06)
    img = ImageEnhance.Color(img).enhance(1.08)
    fonts = assets / "fonts"
    words = (text.upper().split() or ["NEW", "EPISODE"])[:7]
    plain = lambda s: re.sub(r"\W", "", s).upper()
    hot = {plain(w) for w in highlight.split()} - {""}
    if not hot & {plain(w) for w in words}:
        hot = {plain(max(words, key=len))}
    upright = img.size[0] < img.size[1]
    if style == "panel" or upright:
        c = Image.new("RGB", (W, H), BLACK)
        pw = 700
        c.paste(_place(img, box, pw, H, 0.5, 0.50), (W - pw, 0))
        d = ImageDraw.Draw(c)
        d.polygon([(0, 0), (664, 0), (584, H), (0, H)], fill=BLACK)
        d.polygon([(664, 0), (680, 0), (600, H), (584, H)], fill=LIME)
        x, width, colour = 48, 520, YELLOW
    else:
        c = _place(img, box, W, H, 0.71, 0.50)
        shade = Image.new("L", (W, 1))
        shade.putdata([int(225 * max(0.0, min(1.0, (780 - i) / 620)) ** 0.8) for i in range(W)])
        c = Image.composite(Image.new("RGB", (W, H), BLACK), c, shade.resize((W, H)))
        x, width, colour = 52, 600, LIME
    logo_h = 104
    if style == "strips":
        size, lines = _layout(words, fonts, width - 44, H - 96, 1.32, 200)
        f, d = _font(fonts, size), ImageDraw.Draw(c)
        step, pad = size * 1.32, round(size * 0.13)
        asc = f.getbbox("H")
        y = (H - step * len(lines)) / 2
        for ln in lines:
            s = " ".join(ln)
            low, end = y + asc[3] - asc[1] + 2 * pad, x + f.getlength(s) + 44
            d.rectangle([x, y, end, low], fill=BLACK)
            for k, w in enumerate(ln):             # only the picked word gets the lime box
                at = x + 22 + f.getlength(" ".join(ln[:k]) + (" " if k else ""))
                on = plain(w) in hot
                if on:
                    gap = f.getlength(" ") / 2
                    d.rectangle([at - gap if k else x, y, at + f.getlength(w) + gap if k < len(ln) - 1 else end, low], fill=LIME)
                d.text((at, y + pad - asc[1]), w, font=f, fill=BLACK if on else WHITE)
            y += step
    else:
        size, lines = _layout(words, fonts, width, H - 110 - logo_h, 1.14)
        f = _font(fonts, size)
        asc = f.getbbox("H")
        cap = asc[3] - asc[1]
        step = size * 1.14
        top = 44 + max(0, (H - 110 - logo_h - (step * (len(lines) - 1) + cap)) / 2)

        def write(dr, fill=None, dx=0, dy=0):
            for k, ln in enumerate(lines):
                at = x
                for w in ln:
                    dr.text((at + dx, top + k * step - asc[1] + dy), w, font=f,
                            fill=fill or (colour if plain(w) in hot else WHITE))
                    at += f.getlength(w + " ")
        shadow = Image.new("L", (W, H), 0)
        write(ImageDraw.Draw(shadow), 210, 5, 7)
        c = Image.composite(Image.new("RGB", (W, H), BLACK), c, shadow.filter(ImageFilter.GaussianBlur(7)))
        write(ImageDraw.Draw(c))
        try:
            logo = Image.open(assets / "logo.png").convert("RGBA")
            logo = logo.resize((round(logo.size[0] * logo_h / logo.size[1]), logo_h), Image.LANCZOS)
            c.paste(logo, (x, H - logo_h - 26), logo)
        except OSError:
            pass
    tmp = dest.with_name(dest.stem + ".part")
    c.save(tmp, "JPEG", quality=92, optimize=True)
    tmp.replace(dest)
    return dest


# ───────────────────────── one episode ─────────────────────────

def texts(review: dict | None, plan: dict) -> list[dict]:
    out = [dict(t) for t in (review or {}).get("thumbnails", [])]
    for sh in sorted(plan.get("shorts", []), key=lambda x: -int(x.get("score", 0))):
        if len(out) >= 3:
            break
        if sh.get("hook"):
            out.append({"text": sh["hook"], "highlight": sh.get("highlight", "")})
    while len(out) < 3:
        out.append({"text": "New episode", "highlight": "episode"})
    return out[:3]


def file_name(stem: str, n: int) -> str:
    return f"{stem} - Thumbnail {n}.jpg"


def make(ffmpeg: str, src: Path, duration: float, review: dict | None, plan: dict, work: Path, out: Path, stem: str,
         app: Path, fresh: bool = False, progress=lambda f: None) -> list[Path]:
    """All three. A remake keeps the words and photos he chose."""
    ensure_pillow(app)
    try:
        st = json.loads((work / NAME).read_text())
    except (OSError, ValueError):
        st = {}
    mine = (review or {}).get("thumbnails")
    if fresh or not st.get("frames") or st.get("duration") != round(duration) or (st.get("fallback") and mine):
        frames = pick_frames(ffmpeg, src, duration, app / "assets" / "models" / "yunet.onnx", progress)
        st = {"duration": round(duration), "frames": frames, "fallback": not mine,
              "items": [{**t, "style": STYLES[i], "frame": i % len(frames)} for i, t in enumerate(texts(review, plan))]}
    files = [one(ffmpeg, src, st, i, app, out / file_name(stem, i + 1)) for i in range(3)]
    (work / NAME).write_text(json.dumps(st))
    return files


def one(ffmpeg: str, src: Path, st: dict, i: int, app: Path, dest: Path) -> Path:
    it = st["items"][i]
    fr = st["frames"][it["frame"] % len(st["frames"])]
    img = frame(ffmpeg, src, fr["t"])
    if img is None:
        raise RuntimeError("couldn't read that picture from the recording")
    return draw(img, fr["box"], it["text"], it["highlight"], it["style"], app / "assets", dest)
