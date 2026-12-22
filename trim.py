#!/usr/bin/env python3
"""Green Effect Studio 1.10: the Trim shorts tab's backend. Cuts words out of a finished short.

    trim.py info EPISODE_FOLDER             the shorts and their words, as JSON
    trim.py save EPISODE_FOLDER JSON        {"file": "01 - Title.mp4", "cut": [word numbers], "a": first, "b": last}

How it works
- Each short has Studio data/Trim/<name>.json: its words on the short's own timeline (written when the short
  is made; rebuilt from the transcript + plan for shorts made before 1.10). Before 1.11: Shorts/.trim.
- The first save moves the short to Studio data/Before trimming/<name>.mp4 (before 1.11: Shorts/.originals).
  Every save cuts from that original with the full set of cuts, so Put back and Undo all cuts always work.
  Saving with no cuts puts the original back. Both are visible folders, so WorkDrive keeps them (a new laptop
  can still trim). Files being made go to the episode's scratch folder on the Mac, never WorkDrive.
- The trimmed short replaces Shorts/<name>.mp4 (same name), its .txt and "All shorts - transcripts.txt" are
  rewritten, the show notes get the new length, and the WorkDrive copy is refreshed if that folder exists.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import library
import studio as S

ALL_TXT = "All shorts - transcripts.txt"
LEAD, TAIL = 0.15, 0.25      # seconds kept before the first word and after the last, around a cut
MIN_PIECE = 0.05


def tdir(sdir: Path) -> Path:
    return sdir.parent / library.DATA / "Trim"


def state_path(sdir: Path, name: str) -> Path:
    return tdir(sdir) / f"{name[:-4]}.json"


def originals(sdir: Path) -> Path:
    return sdir.parent / library.DATA / "Before trimming"


def variants(sdir: Path, name: str) -> list[str]:
    """1.12: the folders holding this short in other sizes ("Square 1x1" …), made or already trimmed."""
    return [sub for sub, _, _ in S.SIZES.values()
            if (sdir / sub / name).exists() or (originals(sdir) / sub / name).exists()]


def upgrade(sdir: Path) -> None:
    """1.10 kept these in hidden folders inside Shorts (Shorts/.trim, Shorts/.originals): move them over."""
    for old, new, pat in ((sdir / ".trim", tdir(sdir), "*.json"), (sdir / ".originals", originals(sdir), "*.mp4")):
        if not old.is_dir():
            continue
        new.mkdir(parents=True, exist_ok=True)
        for f in old.glob(pat):
            if not (new / f.name).exists():
                library.move(f, new / f.name)
        shutil.rmtree(old, ignore_errors=True)


def scratch(folder: Path) -> Path:
    d = library.scratch_for(folder) / ".trim-work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_state(sdir: Path, name: str) -> dict:
    try:
        return json.loads(state_path(sdir, name).read_text())
    except (OSError, ValueError):
        return {}


def save_state(sdir: Path, name: str, st: dict) -> None:
    tdir(sdir).mkdir(parents=True, exist_ok=True)
    tmp = state_path(sdir, name).with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    os.replace(tmp, state_path(sdir, name))


def write_state(sdir: Path, name: str, title: str, words: list[dict], length: float, frm: float, to: float,
                raw: list | None = None, fixes: list | None = None) -> None:
    """A freshly made short: nothing cut yet. An older original of the same name is stale now."""
    for sub in ("", *(x for x, _, _ in S.SIZES.values())):
        (originals(sdir) / sub / name).unlink(missing_ok=True)
    words = [{"w": w["w"], "s": round(w["s"], 3), "e": round(w["e"], 3)} for w in words]
    save_state(sdir, name, {"v": 1, "file": name, "title": title, "words": words, "length": round(length, 3),
                            "from": frm, "to": to, "cut": [], "a": 0, "b": len(words) - 1,
                            "edited": False, "now": round(length, 3), "raw": raw,   # raw (1.13): in the recording
                            "fixes": fixes or []})                                    # 1.14: re-recorded lines in it


# ───────────────────────── the cut math (trim.html does the same for its preview) ─────────────────────────

def removed_words(st: dict, cut, a, b) -> set[int]:
    n = len(st["words"])
    gone = {int(i) for i in cut if 0 <= int(i) < n}
    gone |= {i for i in range(n) if i < a or i > b}
    return gone


def keep_ranges(words: list[dict], gone: set[int], length: float) -> list[tuple[float, float]]:
    """Time ranges of the original short to keep when the words in `gone` are cut."""
    n, cuts, i = len(words), [], 0
    while i < n:
        if i not in gone:
            i += 1
            continue
        p = i
        while i + 1 < n and i + 1 in gone:
            i += 1
        q = i
        if p == 0:
            left = 0.0
        else:
            mid = (words[p - 1]["e"] + words[p]["s"]) / 2
            left = min(mid, words[p - 1]["e"] + TAIL)
        if q == n - 1:
            right = length
        else:
            mid = (words[q]["e"] + words[q + 1]["s"]) / 2
            right = max(mid, words[q + 1]["s"] - LEAD)
        cuts.append((max(0.0, left), min(length, right)))
        i += 1
    keep, at = [], 0.0
    for l, r in cuts:
        if l - at >= MIN_PIECE:
            keep.append((at, l))
        at = max(at, r)
    if length - at >= MIN_PIECE:
        keep.append((at, length))
    return keep


def retime(words: list[dict], gone: set[int], keep: list[tuple[float, float]]) -> list[dict]:
    out, off = [], 0.0
    for a, b in keep:
        for i, w in enumerate(words):
            if i not in gone and a - 0.01 <= w["s"] < b:
                out.append({"w": w["w"], "s": off + w["s"] - a, "e": off + min(w["e"], b) - a})
        off += b - a
    return out


# ───────────────────────── shorts made before 1.10 ─────────────────────────

def rebuild(folder: Path, sdir: Path, names: list[str]) -> None:
    """Work out the words of older shorts from the transcript and plan, the way studio.py made them."""
    tj, pj = library.data_file(folder, "transcript.json"), library.data_file(folder, "plan.json")
    try:
        words = json.loads(tj.read_text())["words"]
        data = json.loads(pj.read_text())
    except (OSError, ValueError, KeyError, AttributeError):
        return
    cfg = S.load_config()
    words = S.apply_corrections(words, data.get("corrections", []))
    m = library.meta(folder)
    vid = float(m.get("duration") or 0) or (words[-1]["e"] + 5 if words else 0)
    preview = float(m.get("preview") or 0)
    duration = min(vid, preview) if preview else vid
    picks = sorted(data.get("shorts", []), key=lambda x: -int(x.get("score", 0)))
    picks = [p for p in picks if float(p["start"]) < duration][: S.shorts_target(cfg, duration)]
    want = set(names)
    for n, sh in enumerate(picks, 1):
        name = S.short_name(n, sh)
        if name not in want:
            continue
        tl = S.short_timeline(sh, words, vid + 0.5, cfg)
        if not tl or not tl["words"]:
            continue
        try:
            real = S.probe(sdir / name)["duration"]
        except Exception:  # noqa: BLE001
            continue
        if abs(real - tl["total"]) > 0.3:     # made with other settings: don't guess
            continue
        write_state(sdir, name, sh.get("title", ""), tl["words"], tl["total"], tl["s0"], tl["s1"])


def short_files(sdir: Path) -> list[str]:
    return sorted(p.name for p in sdir.glob("[0-9][0-9] - *.mp4"))


def info(folder: Path) -> dict:
    sdir = folder / "Shorts"
    names = short_files(sdir) if sdir.is_dir() else []
    if names:
        upgrade(sdir)
    missing = [n for n in names if not load_state(sdir, n)]
    if missing:
        rebuild(folder, sdir, missing)
    shorts = []
    for name in names:
        st = load_state(sdir, name)
        item = {"file": name, "n": int(name[:2]), "title": name[5:-4], "ok": bool(st.get("words"))}
        if st.get("words"):
            item.update(title=st.get("title") or name[5:-4], words=st["words"], length=st["length"],
                        now=st.get("now", st["length"]), cut=st.get("cut", []), a=st.get("a", 0),
                        b=st.get("b", len(st["words"]) - 1), edited=bool(st.get("edited")))
        shorts.append(item)
    return {"shorts": shorts}


# ───────────────────────── saving ─────────────────────────

def text_block(name: str, st: dict, words: list[dict], length: float, edited: bool) -> str:
    """Same layout as studio.short_text, so his social media generator reads it the same way."""
    note = ", trimmed" if edited else ""
    return (f"{name[:-4]}\nLength: {length:.0f}s{note} (from {S.mmss(st['from'])} to {S.mmss(st['to'])} "
            f"in the episode)\n\nTranscript:\n{' '.join(w['w'] for w in words).strip()}")


def refresh_all_txt(sdir: Path) -> None:
    parts = []
    for name in short_files(sdir):
        t = sdir / f"{name[:-4]}.txt"
        if t.exists():
            parts.append(t.read_text().strip())
    if parts:
        (sdir / ALL_TXT).write_text("\n\n----------\n\n".join(parts) + "\n")


def refresh_notes(folder: Path, name: str, length: float, edited: bool) -> None:
    for notes in folder.glob("* - Show Notes.md"):
        t = notes.read_text()
        pat = re.compile(r"(### " + re.escape(name[:-4]) + r"\n- Length: )\d+s( \(trimmed\))?")
        new = pat.sub(lambda m: f"{m.group(1)}{length:.0f}s" + (" (trimmed)" if edited else ""), t, count=1)
        if new != t:
            notes.write_text(new)


def refresh_workdrive(folder: Path, sdir: Path, name: str) -> bool:
    dest = library.meta(folder).get("workdrive")
    if not dest or not os.path.isdir(dest):
        return False
    stem = name[:-4]
    shutil.copy2(sdir / name, Path(dest) / f"GE - {stem}.mp4")
    if (sdir / f"{stem}.txt").exists():
        shutil.copy2(sdir / f"{stem}.txt", Path(dest) / f"GE - {stem}.txt")
    if (sdir / ALL_TXT).exists():
        shutil.copy2(sdir / ALL_TXT, Path(dest) / ALL_TXT)
    return True


def cut_video(src: Path, dest: Path, keep: list[tuple[float, float]]) -> None:
    info = S.probe(src)
    total = sum(b - a for a, b in keep)
    parts, labels = [], []
    for k, (a, b) in enumerate(keep):
        fade = min(0.012, (b - a) / 4)
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{k}]")
        parts.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d={fade:.3f},afade=t=out:st={max(0, b - a - fade):.3f}:d={fade:.3f}[a{k}]")
        labels.append(f"[v{k}][a{k}]")
    fc = ";".join(parts) + f";{''.join(labels)}concat=n={len(keep)}:v=1:a=1[vc][ac];"
    fc += f"[vc]setsar=1,format=yuv420p[v];[ac]afade=t=in:d=0.04,afade=t=out:st={max(0, total - 0.15):.3f}:d=0.15[a]"
    S.ff(["-i", src, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", *S.venc(info["height"]),
          "-r", round(info["fps"]) or 30, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dest])


def save(folder: Path, name: str, cut, a, b, copy: bool = True) -> dict:
    sdir = folder / "Shorts"
    if not re.fullmatch(r"\d\d - [^/]+\.mp4", name) or not (sdir / name).exists():
        return {"error": "That short isn't there any more."}
    upgrade(sdir)
    st = load_state(sdir, name)
    if not st.get("words"):
        return {"error": "This short can't be trimmed. Remake the episode first."}
    words, n = st["words"], len(st["words"])
    a, b = max(0, min(int(a), n - 1)), max(0, min(int(b), n - 1))
    if b < a:
        a, b = b, a
    gone = removed_words(st, cut, a, b)
    if len(gone) >= n:
        return {"error": "That would cut every word. Leave at least a few."}
    stem = name[:-4]
    files = [(sdir / sub / name, originals(sdir) / sub / name) for sub in ("", *variants(sdir, name))]
    if not gone:
        for f, orig in files:                     # Undo all cuts, saved: the original comes back
            if orig.exists():
                f.parent.mkdir(parents=True, exist_ok=True)
                os.replace(orig, f)
        length, kept, edited = st["length"], words, False
    else:
        keep = keep_ranges(words, gone, st["length"])
        tmps = [scratch(folder) / f"{stem}.{k}.part.mp4" for k in range(len(files))]    # made on the Mac; only the
        try:                                                                          # finished files go to WorkDrive
            for f, orig in files:
                if not orig.exists():
                    orig.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(f, orig)
            with ThreadPoolExecutor(3) as ex:     # every size at once, so all of them get the same cut or none do
                list(ex.map(lambda x: cut_video(x[0][1], x[1], keep), zip(files, tmps)))
            for (f, _), tmp in zip(files, tmps):
                f.parent.mkdir(parents=True, exist_ok=True)
                library.remove(f)
                library.move(tmp, f)
        except BaseException:
            for (f, orig), tmp in zip(files, tmps):
                tmp.unlink(missing_ok=True)
                if not f.exists() and orig.exists():      # never leave him without the short
                    shutil.copy2(orig, f)
            raise
        length, kept, edited = sum(y - x for x, y in keep), retime(words, gone, keep), True
    (sdir / f"{stem}.txt").write_text(text_block(name, st, kept, length, edited) + "\n")
    refresh_all_txt(sdir)
    refresh_notes(folder, name, length, edited)
    st.update(cut=sorted(i for i in gone if a <= i <= b), a=a, b=b, edited=edited, now=round(length, 3))
    save_state(sdir, name, st)
    try:
        wd = refresh_workdrive(folder, sdir, name) if copy else False
    except OSError:
        wd = False
    return {"ok": True, "length": round(length, 2), "edited": edited, "workdrive": wd}


def keep_edits(sdir: Path) -> dict:
    """Before a remake: the trims he saved, so they can be put back on the new shorts."""
    out = {}
    if sdir.is_dir():
        upgrade(sdir)
    for name in short_files(sdir) if sdir.is_dir() else []:
        st = load_state(sdir, name)
        if st.get("edited"):
            out[name] = st
    return out


def reapply(folder: Path, old: dict, log=print) -> dict:
    """After a remake: trim each new short the same way, if its words are exactly the same as before.
    Returns {name: new length}. `old` can come from another folder (the episode in WorkDrive) than `folder`
    (the scratch folder the new shorts were made in)."""
    sdir, done = folder / "Shorts", {}
    for name, prev in old.items():
        st = load_state(sdir, name)
        if not st.get("words") or [w["w"] for w in st["words"]] != [w["w"] for w in prev["words"]]:
            if (sdir / name).exists():
                log(f"  {name}: its words changed, so your trim wasn't put back. Trim it again if you like.")
            continue
        r = save(folder, name, prev.get("cut", []), prev.get("a", 0), prev.get("b", len(prev["words"]) - 1),
                 copy=False)
        if r.get("ok"):
            done[name] = r["length"]
            log(f"  ✓ Kept your trim on {name} ({r['length']:.0f}s)")
    return done


def move_times(folder: Path, words: list[dict], data: dict, cfg: dict, duration: float, vid: float, cuts, off: float,
               notes: str = "", mine: list[dict] | None = None) -> str:
    """1.13: the full episode got shorter or longer (ums and pauses out, or back in), so "from 3:10 to 3:52 in the
    episode" moves with it, in every short's transcript and in the notes' shorts section (returned).
    1.14: the notes also get the captions and hooks as they are in `data` and `mine` (texts.py may have changed them)."""
    sdir = folder / "Shorts"
    names = short_files(sdir) if sdir.is_dir() else []
    picks = sorted(data.get("shorts", []), key=lambda x: -int(x.get("score", 0)))
    picks = [p for p in picks if float(p["start"]) < duration][: S.shorts_target(cfg, duration)]
    planned = {S.short_name(n, sh): sh for n, sh in enumerate(picks, 1)}
    wrote = {**planned, **{o["file"]: o for o in mine or [] if o.get("file")}}
    for name in names:
        st = load_state(sdir, name)
        if name in wrote:
            new = f"- On-screen hook: {wrote[name].get('hook', '')}\n\nCaption:\n\n{wrote[name].get('caption', '')}\n"
            notes = re.sub(r"(### " + re.escape(name[:-4]) + r"\n- Length: [^\n]*\n)- On-screen hook: .*?(?=\n### |\Z)",
                           lambda m: m.group(1) + new, notes, count=1, flags=re.S)
        raw = st.get("raw")
        if st and not raw and name in planned:
            tl = S.short_timeline(planned[name], words, vid, cfg)
            raw = [tl["s0"], tl["s1"]] if tl else None
        if not raw:
            continue
        frm, to = (S.tighten.new_time(t, cuts) + off for t in raw)
        span = f"from {S.mmss(frm)} to {S.mmss(to)} in the episode"
        txt = sdir / f"{name[:-4]}.txt"
        if txt.exists():
            txt.write_text(re.sub(r"from [\d:]+ to [\d:]+ in the episode", span, txt.read_text(), count=1))
        notes = re.sub(r"(### " + re.escape(name[:-4]) + r"\n- Length: [^\n]*?)from [\d:]+ to [\d:]+ in the episode",
                       lambda m: m.group(1) + span, notes, count=1)
        st.update(**{"from": frm, "to": to, "raw": raw})
        save_state(sdir, name, st)
    if names:
        refresh_all_txt(sdir)
    return notes


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("info", "save"):
        raise SystemExit(__doc__)
    folder = Path(sys.argv[2]).expanduser().resolve()
    if sys.argv[1] == "info":
        print(json.dumps(info(folder)))
        return
    req = json.loads(sys.argv[3])
    r = save(folder, str(req.get("file", "")), req.get("cut", []), req.get("a", 0), req.get("b", 10 ** 6))
    print(json.dumps(r))
    if r.get("error"):
        sys.exit(2)


if __name__ == "__main__":
    main()
