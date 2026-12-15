#!/usr/bin/env python3
"""Green Effect Studio episode library (1.9.0). Standard library only: used by studio.py and progress.py.

One folder per episode in the library folder (default Movies › Green Effect Episodes). The recording is
moved inside when it's dropped on the app, next to everything the app makes for it:

    Green Effect Episodes/
      S6 EP24/
        S6 EP24.mov                         the recording
        S6 EP24 - Full Episode (captions).mp4, … - Podcast Audio.mp3, … - Show Notes.md, Shorts/
        Sound test/, Sound lab/             only if used
        .work/                              saved steps (re-runs are fast)
        .episode.json                       name, recording, date, kept …

logs/library.json remembers every episode folder, also ones outside the library, so a folder that was
moved shows up as "Folder not found" instead of disappearing. Nothing is ever deleted for good: the app
moves things to the Mac's Trash.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
LOGS = APP / "logs"
STATUS_DIR = LOGS / "status"
REGISTRY = LOGS / "library.json"
MIGRATED = LOGS / "library.migrated"
META = ".episode.json"
DEFAULT_FOLDER = "~/Movies/Green Effect Episodes"
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".mts", ".webm"}
BIG = 1_000_000                 # .work files above this are "working files"; small ones (transcript, plan) stay
HOME = Path.home()


# ───────────────────────── basics ─────────────────────────

def config() -> dict:
    """config.default.json with config.json merged over it (the same merge as studio.py)."""
    def merge(base: dict, over: dict) -> dict:
        for k, v in over.items():
            base[k] = merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
        return base
    cfg = read_json(APP / "config.default.json")
    return merge(cfg, read_json(APP / "config.json"))


def read_json(p: Path) -> dict:
    try:
        d = json.loads(Path(p).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(p: Path, d: dict) -> None:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    tmp.replace(p)


def root(cfg: dict | None = None) -> Path:
    lib = ((cfg or config()).get("library") or {}).get("folder") or DEFAULT_FOLDER
    return Path(os.path.expanduser(lib))


def ep_id(folder) -> str:
    return hashlib.sha1(str(folder).encode()).hexdigest()[:12]


def in_cloud(p) -> bool:
    """WorkDrive, iCloud Drive and other synced folders: moving out of them would take files away from others."""
    s = str(p)
    return "/Library/CloudStorage/" in s or "/Library/Mobile Documents/" in s


def _dev(p: Path) -> int | None:
    p = Path(p)
    while True:
        try:
            return os.stat(p).st_dev
        except OSError:
            if p.parent == p:
                return None
            p = p.parent


def same_disk(a, b) -> bool:
    da, db = _dev(a), _dev(b)
    return da is not None and da == db


def movable(p, lib: Path) -> bool:
    """Moving is a rename: instant, and only on the same disk. Recordings on another drive or in a synced
    folder stay where they are (the episode links to them)."""
    return not in_cloud(p) and same_disk(p, lib)


def safe_name(name: str) -> str:
    name = name.replace("/", "-").replace(":", "-").strip().lstrip(".") or "Episode"
    return name[:80].strip()


def recorded(p) -> float:
    try:
        st = os.stat(p)
    except OSError:
        return time.time()
    return float(getattr(st, "st_birthtime", 0) or st.st_mtime)


def size_of(p) -> int:
    p = Path(p)
    try:
        if p.is_symlink():
            return 0
        if p.is_file():
            return p.stat().st_size
    except OSError:
        return 0
    total = 0
    for dirpath, dirs, files in os.walk(p):
        for f in files:
            fp = os.path.join(dirpath, f)
            try:
                if not os.path.islink(fp):
                    total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def big_work_files(folder: Path) -> list[Path]:
    work = Path(folder) / ".work"
    out = []
    if work.is_dir():
        for dirpath, dirs, files in os.walk(work):
            for f in files:
                fp = Path(dirpath) / f
                try:
                    if not fp.is_symlink() and fp.stat().st_size > BIG:
                        out.append(fp)
                except OSError:
                    pass
    return out


class Lock:
    """One library change at a time (studio.py and the progress window can both touch it)."""

    def __enter__(self):
        LOGS.mkdir(parents=True, exist_ok=True)
        self.f = open(LOGS / "library.lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


# ───────────────────────── registry + episode info ─────────────────────────

def registry() -> list[dict]:
    eps = read_json(REGISTRY).get("episodes")
    return [e for e in eps if isinstance(e, dict) and e.get("folder")] if isinstance(eps, list) else []


def save_registry(eps: list[dict]) -> None:
    write_json(REGISTRY, {"episodes": eps})


def register(folder: Path, **kw) -> None:
    folder = str(folder)
    with Lock():
        eps = registry()
        e = next((x for x in eps if x["folder"] == folder), None)
        if e is None:
            eps.append(e := {"folder": folder})
        e.update({k: v for k, v in kw.items() if v is not None})
        save_registry(eps)


def forget(folder: str) -> None:
    with Lock():
        save_registry([e for e in registry() if e["folder"] != str(folder)])


def relocate(old: str, new: str) -> None:
    with Lock():
        eps = [e for e in registry() if e["folder"] != new]
        for e in eps:
            if e["folder"] == old:
                e["folder"] = new
        save_registry(eps)


def meta(folder) -> dict:
    return read_json(Path(folder) / META)


def write_meta(folder, **kw) -> dict:
    d = meta(folder)
    d.update({k: v for k, v in kw.items() if v is not None})
    try:
        write_json(Path(folder) / META, d)
    except OSError:
        pass
    register(folder, name=d.get("name"), recorded=d.get("recorded"), video=d.get("video"))
    return d


def unique_folder(lib: Path, name: str, video: Path | None = None) -> Path:
    base = safe_name(name)
    for n in range(1, 100):
        p = lib / (base if n == 1 else f"{base} ({n})")
        if not p.exists():
            return p
        if video and meta(p).get("video") == str(video):     # the same recording dropped again
            return p
    return lib / f"{base} ({int(time.time())})"


# ───────────────────────── a new recording ─────────────────────────

def adopt(src: Path, cfg: dict, log=print) -> tuple[Path, Path]:
    """Give a dropped recording its episode folder in the library, moving the recording in.
    Returns (recording, episode folder). Never raises: on any problem it keeps the 1.8 layout."""
    stem = src.stem
    legacy = src.parent / f"{stem} - Studio"
    lib = root(cfg)
    try:
        lib.mkdir(parents=True, exist_ok=True)
        lib = lib.resolve()
        if src.parent.parent == lib or meta(src.parent).get("video") == str(src):
            return src, src.parent                            # already in its episode folder (a remake)
        with Lock():
            dest = unique_folder(lib, stem, src)
            if not dest.exists() and legacy.is_dir() and movable(legacy, lib):
                os.rename(legacy, dest)                       # an older run's folder: keeps its saved steps
                log(f"Moved {legacy.name} into the library as {dest.name}.")
            dest.mkdir(parents=True, exist_ok=True)
            if (cfg.get("library") or {}).get("move_recording", True):
                if movable(src, lib) and not (dest / src.name).exists():
                    os.rename(src, dest / src.name)
                    src = dest / src.name
                    log(f"Moved the recording into its episode folder:\n    {dest}")
                elif src.parent != dest:
                    log("The recording stays where it is (another drive or a synced folder). "
                        "The episode folder links to it.")
        return src, dest
    except OSError as e:
        log(f"Couldn't set up the episode folder in {lib} ({e}). Using the folder next to the video.")
        return src, legacy


# ───────────────────────── one-time move of 1.8 episodes ─────────────────────────

def _ffprobe() -> str | None:
    for c in (os.environ.get("GES_FFPROBE"), str(APP / "bin" / "ffprobe"), shutil.which("ffprobe")):
        if c and os.path.exists(c):
            return c
    return None


def duration(video) -> float | None:
    fp = _ffprobe()
    if not fp or not video or not os.path.exists(video):
        return None
    try:
        r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                           capture_output=True, text=True, timeout=30)
        return round(float(r.stdout.strip()), 1)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _find_video(studio_dir: Path) -> Path | None:
    stem = studio_dir.name[: -len(" - Studio")]
    try:
        for p in studio_dir.parent.iterdir():
            if p.stem == stem and p.suffix.lower() in VIDEO_EXT and p.is_file():
                return p
    except OSError:
        pass
    return None


def migrate(cfg: dict | None = None, log=print, force: bool = False) -> dict:
    """Once: move each 1.8 '<name> - Studio' folder and its recording into the library. Safe to re-run."""
    if MIGRATED.exists() and not force:
        return {}
    cfg = cfg or config()
    lib = root(cfg)
    report = {"moved": [], "left": [], "errors": []}
    with Lock():
        try:
            lib.mkdir(parents=True, exist_ok=True)
            lib = lib.resolve()
        except OSError as e:
            log(f"Couldn't make the library folder {lib} ({e}).")
            return report
        found: dict[str, str | None] = {}
        statuses = sorted(STATUS_DIR.glob("*.json")) if STATUS_DIR.is_dir() else []
        for sp in statuses:
            d = read_json(sp)
            out, v = d.get("out") or "", d.get("video") or ""
            if out.endswith(" - Studio") and os.path.isdir(out):
                if v and os.path.isfile(v) or out not in found:
                    found[out] = v if v and os.path.isfile(v) else found.get(out)
        for base in ("Desktop", "Movies"):    # not Documents/Downloads: macOS would ask for permission
            b = HOME / base
            for pat in ("* - Studio", "*/* - Studio"):
                try:
                    for p in b.glob(pat):
                        if p.is_dir() and not p.is_symlink() and lib not in p.parents:
                            found.setdefault(str(p), None)
                except OSError:
                    pass
        paths: dict[str, str] = {}
        for s, v in sorted(found.items()):
            sdir = Path(s)
            video = Path(v) if v else _find_video(sdir)
            name = sdir.name[: -len(" - Studio")]
            try:
                if movable(sdir, lib):
                    dest = unique_folder(lib, name)
                    os.rename(sdir, dest)
                    paths[s] = str(dest)
                else:
                    dest = sdir
                    report["left"].append(s)
                if video and video.is_file() and movable(video, lib) and not (dest / video.name).exists():
                    os.rename(video, dest / video.name)
                    paths[str(video)] = str(dest / video.name)
                    video = dest / video.name
                m = meta(dest)
                m.update(name=m.get("name") or name, video=str(video) if video else m.get("video"),
                         recorded=m.get("recorded") or recorded(video or dest), migrated=time.time())
                if video and not m.get("duration"):
                    m["duration"] = duration(video)
                try:
                    write_json(dest / META, m)
                except OSError:
                    pass
                eps = [e for e in registry() if e["folder"] != str(dest)]
                eps.append({"folder": str(dest), "name": m["name"], "recorded": m["recorded"], "video": m["video"]})
                save_registry(eps)
                if str(dest) != s:
                    report["moved"].append([s, str(dest)])
                log(f"Library: {sdir.name} → {dest}")
            except OSError as e:
                report["errors"].append([s, str(e)])
                log(f"Library: couldn't move {sdir} ({e}). It stays where it is.")
        # point old runs (Try again, Sound lab) at the new places
        for sp in statuses:
            d, changed = read_json(sp), False
            for k in ("video", "out", "soundtest", "log"):
                val = d.get(k)
                if not isinstance(val, str):
                    continue
                for old, new in paths.items():
                    if val == old or val.startswith(old + "/"):
                        d[k], changed = new + val[len(old):], True
                        break
            if changed:
                write_json(sp, d)
        report["finished"] = time.time()
        write_json(MIGRATED, report)
    return report


# ───────────────────────── what's in each episode ─────────────────────────

PARTS = [  # key, label, how to find it
    ("rec", "Recording"),
    ("cap", "Full Episode (captions)"),
    ("raw", "Full Episode (no captions)"),
    ("mp3", "Podcast Audio (MP3)"),
    ("srt", "Captions (SRT)"),
    ("notes", "Show Notes"),
    ("shorts", "Shorts"),
    ("test", "Sound test"),
    ("lab", "Sound lab"),
    ("work", "Working files"),
]


def part_paths(folder: Path, m: dict) -> dict[str, list[Path]]:
    """The files on disk behind each part of one episode folder."""
    f: dict[str, list[Path]] = {}
    v = m.get("video")
    if v and os.path.exists(v):
        f["rec"] = [Path(v)]
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for n in names:
        p = folder / n
        k = None
        if n.endswith(" - Full Episode (captions).mp4"):
            k = "cap"
        elif " - Full Episode (no captions)." in n:
            k = "raw"
        elif n.endswith(" - Podcast Audio.mp3"):
            k = "mp3"
        elif n.endswith(" - Captions.srt"):
            k = "srt"
        elif n.endswith(" - Show Notes.md"):
            k = "notes"
        elif n == "Shorts" and p.is_dir():
            k = "shorts"
        elif n in ("Sound test", "Sound tests") and p.is_dir():
            k = "test"
        elif n == "Sound lab" and p.is_dir():
            k = "lab"
        elif "rec" not in f and p.suffix.lower() in VIDEO_EXT and p.is_file() and " - " not in p.stem:
            k = "rec"                                   # recording without a known path in .episode.json
        if k:
            f.setdefault(k, []).append(p)
    big = big_work_files(folder)
    if big:
        f["work"] = big
    return f


def describe(entry: dict, runs: dict[str, str]) -> dict:
    folder = Path(entry["folder"])
    e = {"id": ep_id(folder), "folder": str(folder), "label": label(folder), "name": entry.get("name") or folder.name,
         "date": entry.get("recorded"), "kept": False}
    if not folder.is_dir():
        e.update(missing=True, parts={}, size=0)
        return e
    m = meta(folder)
    paths = part_paths(folder, m)
    parts = {k: {"size": sum(size_of(p) for p in ps), "outside": k == "rec" and folder not in ps[0].parents,
                 "cloud": k == "rec" and in_cloud(ps[0])}
             for k, ps in paths.items()}
    shorts = sorted(folder.glob("Shorts/[0-9][0-9] - *.mp4"))
    sound = read_json(folder / ".work" / "sound.json")
    done_episode = "cap" in paths or "raw" in paths
    e.update(
        name=m.get("name") or e["name"],
        date=m.get("recorded") or e["date"] or recorded(paths["rec"][0] if "rec" in paths else folder),
        duration=m.get("duration"), preview=m.get("preview"), kept=bool(m.get("kept")),
        kind="episode" if done_episode and not m.get("preview") else "test",
        ai=bool(sound.get("ai")), shorts=len(shorts), workdrive=m.get("workdrive") or "",
        parts=parts, size=sum(p["size"] for p in parts.values()) + size_of(folder / META),
        run=runs.get(str(folder), ""), finished=m.get("finished"),
    )
    if e["workdrive"] and not os.path.isdir(e["workdrive"]):
        e["workdrive"] = ""
    return e


def scan(cfg: dict | None = None) -> dict:
    cfg = cfg or config()
    lib = root(cfg)
    entries = {e["folder"]: e for e in registry()}
    if lib.is_dir():
        for p in sorted(lib.iterdir()):
            if p.is_dir() and not p.name.startswith(".") and str(p) not in entries \
                    and ((p / META).exists() or (p / ".work").is_dir()):
                entries[str(p)] = {"folder": str(p)}
    runs: dict[str, str] = {}
    if STATUS_DIR.is_dir():
        for sp in sorted(STATUS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime):
            d = read_json(sp)
            if d.get("out") and d.get("video") and os.path.exists(d["video"]):
                runs[d["out"]] = sp.stem                  # newest run wins: the Sound lab works on it
    eps = [describe(e, runs) for e in entries.values()]
    eps.sort(key=lambda e: -(e.get("date") or 0))
    return {"episodes": eps, "folder": str(lib), "folder_label": label(lib)}


def label(p: Path) -> str:
    try:
        rel = p.relative_to(HOME)
    except ValueError:
        return str(p)
    return " › ".join(rel.parts) or "Home"


def find(eid: str, cfg: dict | None = None) -> dict | None:
    return next((e for e in scan(cfg)["episodes"] if e["id"] == eid), None)


# ───────────────────────── Trash ─────────────────────────

JXA_TRASH = """ObjC.import('Foundation');
function run(argv) {
  var fm = $.NSFileManager.defaultManager;
  for (var i = 0; i < argv.length; i++)
    fm.trashItemAtURLResultingItemURLError($.NSURL.fileURLWithPath(argv[i]), null, null);
  return '';
}"""
FINDER_TRASH = ["on run argv", "repeat with p in argv",
                'tell application "Finder" to delete (POSIX file (p as text) as alias)', "end repeat", "end run"]


def to_trash(paths: list[str]) -> list[str]:
    """Move to the Mac's Trash (never deletes for good). Returns the paths still there afterwards."""
    left = [p for p in paths if os.path.lexists(p)]
    if not left:
        return []
    try:
        subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA_TRASH, *left], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        pass
    left = [p for p in left if os.path.lexists(p)]
    if left:                                # fallback: Finder (macOS may ask once to allow it)
        args = ["osascript"]
        for line in FINDER_TRASH:
            args += ["-e", line]
        try:
            subprocess.run(args + left, capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError):
            pass
        left = [p for p in left if os.path.lexists(p)]
    return left


def targets(e: dict, keys: list[str]) -> list[Path]:
    """The paths behind the chosen parts of one episode. 'all' = the whole folder plus the recording."""
    folder = Path(e["folder"])
    m = meta(folder)
    paths = part_paths(folder, m)
    if "all" in keys:
        out = [folder]
        rec = paths.get("rec", [None])[0]
        # a recording outside the folder goes too, unless it sits in a synced/shared folder (WorkDrive, iCloud)
        # and wasn't ticked on its own
        if rec and folder not in rec.parents and ("rec" in keys or not in_cloud(rec)):
            out.append(rec)
        return out
    out = []
    for k in keys:
        out += paths.get(k, [])
    return out
