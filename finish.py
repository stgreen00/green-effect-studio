#!/usr/bin/env python3
"""Green Effect Studio 1.13: the Finish tab's backend (progress.py runs it).

    finish.py info FOLDER                 everything the page shows, as JSON
    finish.py flag FOLDER JSON            {"id", "ok"} or {"id", "cut"}: a before-you-post line
    finish.py cuts FOLDER                 look for ums and long pauses (a minute or two)
    finish.py sample FOLDER JSON          {"ids": [...], "id": n | null, "cut": true}: a small video of a cut, or of the
                                          busiest half minute (id null)
    finish.py apply FOLDER JSON           {"ids": [...]}: remember what to leave out (then studio.py --tighten)
    finish.py thumb FOLDER JSON           {"n", "text", "highlight", "next"}
    finish.py ask FOLDER JSON             {"text"}: moments for a short of his own
    finish.py short FOLDER JSON           one of those moments: make it

The last line printed is the JSON answer. Lines starting with "P " are progress: P 0.4 text.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import own
import review
import studio as S
import thumbs
import tighten
import trim


def say(frac: float | None, text: str = "") -> None:
    print(f"P {'' if frac is None else round(frac, 3)} {text}", flush=True)


def info(ep: own.Episode) -> dict:
    sdir, cuts = ep.folder / "Shorts", ep.cuts()
    at = lambda t: round(tighten.new_time(t, cuts) + ep.intro, 1)
    shorts = []
    for name in trim.short_files(sdir) if sdir.is_dir() else []:
        st = trim.load_state(sdir, name)
        gone = trim.removed_words(st, st.get("cut", []), st.get("a", 0), st.get("b", 10 ** 6)) if st.get("words") else set()
        shorts.append((name, [w for i, w in enumerate(st.get("words", [])) if i not in gone]))
    rv, tj, th = ep.read(review.NAME), ep.read(tighten.NAME), ep.read(thumbs.NAME)
    lines = {c.get("flag"): c for c in tj.get("cuts", []) if c["k"] == "line"}
    out = [(s, e) for s, e in cuts]
    flags = [{**f, "label": review.KINDS.get(f["kind"], ""), "at": at(f["s"]), "cut": f["id"] in lines,
              "gone": any(s <= f["s"] + 0.05 and e >= f["e"] - 0.05 for s, e in out),
              "shorts": [int(n[:2]) for n, ws in shorts if ws and review.locate(f["quote"], 0, ws)]}
             for f in rv.get("flags", [])]
    d = {"name": ep.stem, "video": bool(ep.src), "duration": ep.duration, "intro": ep.intro,
         "review": {"done": "flags" in rv, "flags": flags},
         "tighten": {"found": bool(tj.get("found")), "applied": bool(cuts), "saved": round(tighten.removed(cuts), 1),
                     "cuts": [{**c, "at": round(c["s"] + ep.intro, 1),
                               "in": any(s <= c["s"] + 0.05 and e >= c["e"] - 0.05 for s, e in out)}
                              for c in tj.get("cuts", [])]},
         "thumbs": [], "own": [o["file"] for o in own.load(ep.work, ep.folder)], "shorts": [n for n, _ in shorts]}
    for i, it in enumerate(th.get("items", [])):
        f = ep.folder / thumbs.file_name(ep.stem, i + 1)
        if f.is_file():
            d["thumbs"].append({"n": i + 1, "text": it["text"], "highlight": it["highlight"],
                                "photos": len(th["frames"]), "v": round(f.stat().st_mtime * 1000)})
    return d


def flag(ep: own.Episode, q: dict) -> dict:
    rv = ep.read(review.NAME)
    f = next((x for x in rv.get("flags", []) if x["id"] == q.get("id")), None)
    if not f:
        raise SystemExit("That line isn't there any more.")
    if "ok" in q:
        f["ok"] = bool(q["ok"])
        ep.write(review.NAME, rv)
    if "cut" in q:
        tj = ep.read(tighten.NAME)
        items = [c for c in tj.get("cuts", []) if c.get("flag") != f["id"]]
        if q["cut"]:
            s, e = tighten.line_cut(ep.words, f["s"], f["e"])
            before = " ".join(w["w"] for w in ep.words if w["e"] <= s + 0.02)[-40:]
            after = " ".join([w["w"] for w in ep.words if w["s"] >= e - 0.02][:5])
            items.append({"k": "line", "flag": f["id"], "s": s, "e": e, "say": f["quote"], "before": before,
                          "after": after, "on": True, "id": 100000 + f["id"]})
        tj["cuts"] = sorted(items, key=lambda c: c["s"])
        ep.write(tighten.NAME, tj)
    return {"ok": True}


def find_cuts(ep: own.Episode) -> dict:
    clean = ep.work / "clean.wav"
    say(0.02, "Getting the sound ready")
    x = tighten.pcm16k(clean if clean.exists() else ep.need_video(), S.FFMPEG, ep.limit)
    db, quiet, speech = tighten.loudness(x)
    words = tighten.listen(x, db, ep.cfg, lambda f: say(0.05 + 0.93 * f, "Listening for ums"))
    t = ep.cfg.get("tighten", {})
    new = tighten.find_cuts(db, quiet, speech, words, float(t.get("pause_seconds", 1.2)), float(t.get("keep_seconds", 0.5)))
    tj = ep.read(tighten.NAME)
    tj.update(found=True, cuts=sorted(new + [c for c in tj.get("cuts", []) if c["k"] == "line"], key=lambda c: c["s"]))
    ep.write(tighten.NAME, tj)
    return {"ok": True, "count": len(new)}


def _ranges(ep: own.Episode, ids) -> list:
    want = {int(i) for i in ids}
    return tighten.merge([(c["s"], c["e"]) for c in ep.read(tighten.NAME).get("cuts", []) if c["id"] in want],
                         ep.duration)


def sample(ep: own.Episode, q: dict) -> dict:
    src = ep.need_video()
    if q.get("line") is not None:                      # just hear a before-you-post line
        f = next(x for x in ep.read(review.NAME).get("flags", []) if x["id"] == q["line"])
        a, b, use = f["s"] - 1.5, f["e"] + 1.0, []
    elif q.get("id") is not None:
        c = next(x for x in ep.read(tighten.NAME)["cuts"] if x["id"] == q["id"])
        a, b = c["s"] - 3, c["e"] + 3
        use = _ranges(ep, [*q.get("ids", []), c["id"]]) if q.get("cut") else []
    else:                                              # the half minute with the most cuts in it
        use = _ranges(ep, q.get("ids", []))
        if not use:
            raise SystemExit("Tick something first.")
        a = max((s for s, _ in use), key=lambda t: (sum(t <= s and e <= t + 30 for s, e in use), -t)) - 2
        b = a + 34
    a, b = max(0.0, a), min(ep.duration, b)
    use = [(max(s, a) - a, min(e, b) - a) for s, e in use if e > a + 0.02 and s < b - 0.02]
    d = ep.out / ".samples"
    d.mkdir(exist_ok=True)
    clean = ep.work / "clean.wav"
    key = hashlib.sha1(json.dumps([a, b, use, clean.exists()]).encode()).hexdigest()[:16]
    f = d / f"{key}.mp4"
    if not f.exists():
        for old in sorted(d.glob("*.mp4"), key=lambda p: p.stat().st_mtime)[:-40]:
            old.unlink(missing_ok=True)
        vf = (tighten.video_filter(use) + "," if use else "") + "fps=30,scale=-2:'min(480,ih)',format=yuv420p"
        keep, at = [], 0.0
        for s, e in [*use, (b - a, b - a)]:
            if s - at > 0.01:
                keep.append((at, s))
            at = e
        fc = f"[0:v]{vf}[v];" + ";".join(
            f"[1:a]atrim={s:.4f}:{e:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.008,"
            f"afade=t=out:st={max(0, e - s - 0.008):.4f}:d=0.008[a{k}]" for k, (s, e) in enumerate(keep))
        fc += ";" + "".join(f"[a{k}]" for k in range(len(keep))) + f"concat=n={len(keep)}:v=0:a=1[a]"
        tmp = d / f"{key}.part.mp4"
        S.ff(["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", src, "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i",
              clean if clean.exists() else src, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", *S.venc(480),
              "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", tmp])
        tmp.replace(f)
    return {"ok": True, "key": key, "length": round(b - a - sum(e - s for s, e in use), 2)}


def apply(ep: own.Episode, q: dict) -> dict:
    ids = {int(i) for i in q.get("ids", [])}
    ep.need_video()
    tj = ep.read(tighten.NAME)
    ranges = _ranges(ep, ids)
    if tighten.removed(ranges) > ep.duration * 0.6:
        raise SystemExit("That would cut more than half of the episode. Untick some first.")
    for c in tj.get("cuts", []):
        c["on"] = c["id"] in ids
    tj["applied"] = [[s, e] for s, e in ranges]
    ep.write(tighten.NAME, tj)
    return {"ok": True, "video": str(ep.src), "saved": round(tighten.removed(ranges), 1)}


def thumb(ep: own.Episode, q: dict) -> dict:
    src, n, st = ep.need_video(), int(q.get("n", 0)), ep.read(thumbs.NAME)
    if not 1 <= n <= len(st.get("items", [])):
        raise SystemExit("That thumbnail isn't there any more.")
    it = st["items"][n - 1]
    text = " ".join(str(q.get("text", it["text"])).split())[:60]
    if not text:
        raise SystemExit("Type a few words first.")
    it.update(text=text, highlight=str(q.get("highlight", it["highlight"]))[:40])
    if q.get("next"):
        used = {x["frame"] % len(st["frames"]) for x in st["items"] if x is not it}
        for _ in st["frames"]:
            it["frame"] = (it["frame"] + 1) % len(st["frames"])
            if it["frame"] not in used:
                break
    st["fallback"] = False
    thumbs.ensure_pillow(S.APP)
    tmp = ep.out / f"thumb-{n}.jpg"
    thumbs.one(S.FFMPEG, src, st, n - 1, S.APP, tmp)
    dest = ep.folder / thumbs.file_name(ep.stem, n)
    S.library.remove(dest)
    S.library.move(tmp, dest)
    ep.write(thumbs.NAME, st)
    return {"ok": True}


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    what, folder = sys.argv[1], Path(sys.argv[2]).expanduser().resolve()
    q = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    try:
        ep = own.Episode(folder)
        r = {"info": lambda: info(ep), "flag": lambda: flag(ep, q), "cuts": lambda: find_cuts(ep),
             "sample": lambda: sample(ep, q), "apply": lambda: apply(ep, q), "thumb": lambda: thumb(ep, q),
             "ask": lambda: own.find(ep, str(q.get("text", ""))),
             "short": lambda: {"ok": True, **own.make(ep, q, lambda t: say(None, t))}}[what]()
    except SystemExit as e:
        print(json.dumps({"error": str(e.code).strip()[-300:]}))
        sys.exit(2)
    print(json.dumps(r))


if __name__ == "__main__":
    main()
