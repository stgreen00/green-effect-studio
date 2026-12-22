#!/usr/bin/env python3
"""Green Effect Studio episode library (1.9.0, WorkDrive home since 1.11.0). Standard library only: used by
studio.py, trim.py and progress.py.

Since 1.11 every episode lives in WorkDrive, in the studio folder (by default
Videos To Be Posted - Shared With Amanda › Green Effect - Green Effect Studio):

    Green Effect - Green Effect Studio/
      _Green Effect Studio settings/        the app finds the studio folder by this marker (so it can be
        studio.json, config.json            renamed or moved anywhere in WorkDrive), plus a backup of his
                                            settings for a new laptop
      S6 EP24/
        S6 EP24.mov                         the recording
        S6 EP24 - Full Episode (captions).mp4, … - Podcast Audio.mp3, … - Show Notes.md, Shorts/
        Studio data/                        episode.json, transcript.json, plan.json, sound.json, Trim/,
                                            Before trimming/ (what a remake or a new laptop needs)

The heavy work happens on the Mac in a scratch folder (~/Library/Caches/Green Effect Studio/<uid>: audio
caches, Sound test, Sound lab), and the finished files move into WorkDrive in one go at the end. If WorkDrive
isn't found, the episode is made in the folder on the Mac (Movies › Green Effect Episodes) and marked
"pending"; it moves to WorkDrive by itself the next time WorkDrive is there.

logs/library.json remembers every episode folder, so a folder that was moved shows up as "Folder not found"
instead of disappearing. Nothing is ever deleted for good: the app moves things to the Mac's Trash.
"""
from __future__ import annotations

import fcntl
import filecmp
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
LOGS = APP / "logs"
STATUS_DIR = LOGS / "status"
REGISTRY = LOGS / "library.json"
MIGRATED = LOGS / "library.migrated"
WD_CACHE = LOGS / "workdrive.json"
META = ".episode.json"                      # 1.9/1.10 episode info (hidden); still read
DATA = "Studio data"                        # 1.11: visible, so WorkDrive surely syncs it
META_FILE = "episode.json"
DATA_FILES = ("transcript.json", "plan.json", "sound.json", "content.json",
              "tighten.json", "review.json", "thumbs.json", "own.json",
              "fixes.json", "texts.json", "posted.json")   # kept with the episode: a remake needs no redo
MARKER = "_Green Effect Studio settings"
MARKER_FILE = "studio.json"
DEFAULT_FOLDER = "~/Movies/Green Effect Episodes"
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".mts", ".webm"}
BIG = 1_000_000                 # .work files above this are "working files"; small ones (transcript, plan) stay
HOME = Path.home()
STAGE_ROOT = HOME / "Library" / "Caches" / "Green Effect Studio"
STAGE_DAYS = 30                 # scratch folders untouched this long are removed (all of it can be made again)
KEEP_LOCAL = ("Sound test", "Sound tests", "Sound lab")     # stay in the scratch folder, never go to WorkDrive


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
    """The episodes folder on this Mac (1.9's library; since 1.11 only used while WorkDrive isn't there)."""
    lib = ((cfg or config()).get("library") or {}).get("folder") or DEFAULT_FOLDER
    return Path(os.path.expanduser(lib))


def ep_id(folder) -> str:
    return hashlib.sha1(str(folder).encode()).hexdigest()[:12]


def in_cloud(p) -> bool:
    """WorkDrive, iCloud Drive and other synced folders."""
    s = str(p)
    return "/Library/CloudStorage/" in s or "/Library/Mobile Documents/" in s or s.startswith(str(HOME / "Zoho WorkDrive"))


def cloud_root(p) -> Path | None:
    """The synced folder p is in (~/Library/CloudStorage/<service>, iCloud, ~/Zoho WorkDrive…), else None."""
    p = Path(p)
    for base in (HOME / "Library" / "CloudStorage", HOME / "Library" / "Mobile Documents"):
        try:
            rel = p.relative_to(base)
        except ValueError:
            continue
        return base / rel.parts[0] if rel.parts else None
    try:
        rel = p.relative_to(HOME)
        if rel.parts and rel.parts[0].startswith("Zoho WorkDrive"):
            return HOME / rel.parts[0]
    except ValueError:
        pass
    return None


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
    """Moving is a rename: instant, and only on the same disk. Recordings on another drive or in another synced
    folder (iCloud, another WorkDrive) stay where they are, and the episode links to them."""
    if not same_disk(p, lib):
        return False
    c = cloud_root(p)
    return c is None or c == cloud_root(lib)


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


def move(src, dest) -> None:
    """A rename when possible (instant); else copy, check the size, then remove the original."""
    src, dest = Path(src), Path(dest)
    try:
        os.rename(src, dest)
        return
    except OSError:
        if os.path.lexists(dest) or not os.path.lexists(src):
            raise
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dest, symlinks=True)
        if size_of(dest) != size_of(src):
            shutil.rmtree(dest, ignore_errors=True)
            raise OSError(f"the copy of {src.name} came out a different size")
        shutil.rmtree(src)
    else:
        shutil.copy2(src, dest, follow_symlinks=False)
        if os.lstat(dest).st_size != os.lstat(src).st_size:
            dest.unlink(missing_ok=True)
            raise OSError(f"the copy of {src.name} came out a different size")
        src.unlink()


def real_path(p) -> Path:
    """The file's real place and name. macOS sometimes hands a dropped file over by its ID (a path such as
    /.vol/16777234/75569, with no name or extension): that made the 1.11.0 episode "75569". The open file
    knows its real path (F_GETPATH)."""
    p = Path(p)
    get = getattr(fcntl, "F_GETPATH", None)
    if get is not None:
        try:
            fd = os.open(p, os.O_RDONLY)
            try:
                return Path(os.fsdecode(fcntl.fcntl(fd, get, b"\0" * 1024).split(b"\0", 1)[0]))
            finally:
                os.close(fd)
        except OSError:
            pass
    try:
        return Path(os.path.realpath(p))
    except OSError:
        return p


def video_ext(p) -> str:
    """An extension for a recording that arrived without one, from the file's first bytes."""
    try:
        with open(p, "rb") as f:
            head = f.read(16)
    except OSError:
        return ".mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm" if b"webm" in head else ".mkv"
    if head[4:8] == b"ftyp":
        return ".mov" if head[8:12] == b"qt  " else ".mp4"
    return ".mov"


def clone_or_copy(src, dest) -> None:
    """A copy that keeps the original. On the Mac's own disk an APFS clone is instant and takes no extra
    space; anywhere else it's a plain copy, checked by size."""
    src, dest = Path(src), Path(dest)
    tmp = dest.with_name(dest.name + ".copying")
    tmp.unlink(missing_ok=True)
    done = False
    if os.uname().sysname == "Darwin":
        try:
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            done = libc.clonefile(os.fsencode(src), os.fsencode(tmp), 0) == 0
        except (OSError, AttributeError):
            done = False
    try:
        if not done:
            shutil.copy2(src, tmp)
        if os.stat(tmp).st_size != os.stat(src).st_size:
            raise OSError(f"the copy of {src.name} came out a different size")
        os.rename(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def remove(p) -> None:
    p = Path(p)
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif os.path.lexists(p):
        p.unlink()


class Lock:
    """One library change at a time (studio.py and the progress window can both touch it). Not re-entrant."""

    def __enter__(self):
        LOGS.mkdir(parents=True, exist_ok=True)
        self.f = open(LOGS / "library.lock", "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


# ───────────────────────── where episodes live: the WorkDrive studio folder (1.11) ─────────────────────────

def wd_roots() -> list[Path]:
    """WorkDrive TrueSync on this Mac (the CloudStorage place, and the older ~/Zoho WorkDrive folder)."""
    roots = sorted((HOME / "Library" / "CloudStorage").glob("*WorkDrive*")) + sorted(HOME.glob("Zoho WorkDrive*"))
    return [r for r in roots if r.is_dir()]


def has_marker(p) -> bool:
    return (Path(p) / MARKER / MARKER_FILE).is_file()


README = """This folder belongs to Green Effect Studio. Please keep it.

- It tells the app that this is where your episodes live. You can rename the folder
  around it, or move it anywhere in WorkDrive: the app finds it again by this folder.
- config.json is a copy of your settings (your sound, your brand), saved after every
  episode. On a new Mac: sign in to WorkDrive, then install the app. It finds this
  folder, puts your settings back and lists your past episodes.
"""


def ensure_marker(folder: Path) -> None:
    m = Path(folder) / MARKER
    m.mkdir(parents=True, exist_ok=True)
    if not (m / MARKER_FILE).is_file():
        write_json(m / MARKER_FILE, {"app": "green-effect-studio", "made": time.time()})
    if not (m / "Read me.txt").exists():
        (m / "Read me.txt").write_text(README)


def find_parent(cfg: dict) -> Path | None:
    """The folder the studio folder is made in, found by name (the 1.4 Amanda folder by default)."""
    lib, d = cfg.get("library") or {}, cfg.get("deliver") or {}
    if d.get("workdrive_folder"):
        p = Path(d["workdrive_folder"]).expanduser()
        return p if p.is_dir() else None
    target = lib.get("workdrive_parent") or d.get("folder_name") or "Videos To Be Posted - Shared With Amanda"
    for r in wd_roots():
        for dirpath, dirnames, _ in os.walk(r):
            if Path(dirpath).name == target:
                return Path(dirpath)
            if len(Path(dirpath).relative_to(r).parts) >= 4:
                dirnames[:] = []
            else:
                dirnames[:] = sorted(x for x in dirnames if not x.startswith("."))
    return None


def search_marker(parent: Path | None, budget: float = 20.0, depth: int = 6) -> Path | None:
    """The studio folder, by its marker: first in the folder it was made in, then anywhere in WorkDrive
    (a few levels deep, for at most `budget` seconds)."""
    if parent and parent.is_dir():
        if has_marker(parent):
            return parent
        try:
            for c in sorted(parent.iterdir()):
                if c.is_dir() and has_marker(c):
                    return c
        except OSError:
            pass
    t_end = time.time() + budget
    for r in wd_roots():
        level = [r]
        for _ in range(depth):
            nxt = []
            for d in level:
                if time.time() > t_end:
                    return None
                try:
                    kids = sorted(c for c in d.iterdir() if c.is_dir() and not c.name.startswith(".")
                                  and c.name != MARKER)
                except OSError:
                    continue
                for c in kids:
                    if has_marker(c):
                        return c
                nxt += kids
            level = nxt
            if not level:
                break
    return None


def studio_home(cfg: dict | None = None, create: bool = False, search: bool | None = None) -> Path | None:
    """The WorkDrive folder that holds the episodes, or None (WorkDrive isn't on this Mac, or it's switched
    off in the settings). Found by its marker, so renaming or moving it, or the folder around it, changes nothing.
    search=None: look again only if the last look was over 10 minutes ago (the Episodes page polls)."""
    cfg = cfg or config()
    lib = cfg.get("library") or {}
    if lib.get("workdrive", True) is False:
        return None
    c = read_json(WD_CACHE)
    cached = c.get("root")
    if cached and has_marker(cached):
        return Path(cached)
    if search is None:
        search = time.time() - float(c.get("checked") or 0) > 600
    if not search and not create:
        return None
    parent = find_parent(cfg)
    found = search_marker(parent)
    if not found and create and parent:
        found = parent / (lib.get("workdrive_name") or "Green Effect - Green Effect Studio")
        try:
            found.mkdir(exist_ok=True)
            ensure_marker(found)
        except OSError:
            found = None
    try:
        write_json(WD_CACHE, {"root": str(found or ""), "checked": time.time()})
    except OSError:
        pass
    return found


def set_studio_home(folder: Path) -> Path:
    """'Change…' on the Episodes page: new episodes go in this folder from now on."""
    folder = Path(folder)
    ensure_marker(folder)
    write_json(WD_CACHE, {"root": str(folder), "checked": time.time(), "picked": True})
    return folder


def home_root(cfg: dict | None = None, create: bool = False, search: bool | None = None) -> tuple[Path, bool]:
    """(where new episodes go, True if that's the WorkDrive studio folder)."""
    wd = studio_home(cfg, create=create, search=search)
    return (wd, True) if wd else (root(cfg), False)


def where(folder, wd: Path | None, m: dict | None = None) -> str:
    """workdrive / pending (made while WorkDrive wasn't there) / mac (from before 1.11)."""
    folder = Path(folder)
    if (wd and wd in folder.parents) or in_cloud(folder):
        return "workdrive"
    return "pending" if (meta(folder) if m is None else m).get("pending") else "mac"


# ───────────────────────── settings backup (a new laptop gets them back) ─────────────────────────

def backup_settings(cfg: dict | None = None, log=print) -> None:
    wd = studio_home(cfg, search=False)
    user = APP / "config.json"
    if not wd or not user.is_file():
        return
    dest = wd / MARKER / "config.json"
    try:
        if not dest.exists() or not filecmp.cmp(user, dest, shallow=False):
            ensure_marker(wd)
            shutil.copy2(user, dest)
    except OSError as e:
        log(f"Couldn't back up your settings to WorkDrive ({e}).")


def restore_settings(log=print) -> bool:
    """On a new Mac (config.json missing, or still exactly the defaults), put back the settings saved in
    WorkDrive. Never overwrites settings that were changed on this Mac."""
    user, default = APP / "config.json", APP / "config.default.json"
    try:
        fresh = not user.exists() or filecmp.cmp(user, default, shallow=False)
    except OSError:
        return False
    if not fresh:
        return False
    wd = studio_home(config(), search=True)
    saved = wd / MARKER / "config.json" if wd else None
    if not saved or not saved.is_file():
        return False
    try:
        json.loads(saved.read_text())
        if user.exists() and filecmp.cmp(user, saved, shallow=False):
            return False
        shutil.copy2(saved, user)
    except (OSError, ValueError):
        return False
    log(f"Put back your settings from WorkDrive ({saved}).")
    return True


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


def meta_path(folder) -> Path:
    return Path(folder) / DATA / META_FILE


def meta(folder) -> dict:
    return read_json(meta_path(folder)) or read_json(Path(folder) / META)


def is_home(folder) -> bool:
    """An episode folder (it has episode info), as opposed to a plain --out folder."""
    return meta_path(folder).is_file() or (Path(folder) / META).is_file()


def write_meta(folder, **kw) -> dict:
    d = meta(folder)
    d.update({k: v for k, v in kw.items() if v is not None})
    if d.get("video"):
        d["video_name"] = os.path.basename(d["video"])
    try:
        write_json(meta_path(folder), d)
        (Path(folder) / META).unlink(missing_ok=True)       # 1.9's hidden file: Studio data has it now
    except OSError:
        pass
    register(folder, name=d.get("name"), recorded=d.get("recorded"), video=d.get("video"), uid=d.get("uid"),
             source=d.get("source"))
    return d


def video_of(folder, m: dict | None = None) -> Path | None:
    """The recording. A path saved on another Mac doesn't fit this one, so also look inside the folder."""
    m = meta(folder) if m is None else m
    v = m.get("video")
    if v and os.path.exists(v):
        return Path(v)
    name = m.get("video_name") or (os.path.basename(v) if v else "")
    if name and (Path(folder) / name).is_file():
        return Path(folder) / name
    return None


def unique_folder(lib: Path, name: str, video: Path | None = None) -> Path:
    base = safe_name(name)
    for n in range(1, 100):
        p = lib / (base if n == 1 else f"{base} ({n})")
        if not p.exists():
            return p
        if video and meta(p).get("video") == str(video):     # the same recording dropped again
            return p
    return lib / f"{base} ({int(time.time())})"


# ───────────────────────── the scratch folder on the Mac ─────────────────────────

def stage_path(folder, m: dict | None = None) -> Path | None:
    uid = (meta(folder) if m is None else m).get("uid")
    return STAGE_ROOT / uid if uid else None


def stage_of(folder) -> Path:
    """The episode's scratch folder on the Mac: audio caches, Sound test, Sound lab, files being made."""
    p = stage_path(folder)
    if p is None:
        uid = hashlib.sha1(os.urandom(16)).hexdigest()[:12]
        write_meta(folder, uid=uid)
        p = STAGE_ROOT / uid
    p.mkdir(parents=True, exist_ok=True)
    return p


def in_stage(p) -> bool:
    p = Path(p)
    return p == STAGE_ROOT or STAGE_ROOT in p.parents


def scratch_for(folder) -> Path:
    """Where temporary files for an episode folder go: its scratch folder on the Mac, never WorkDrive."""
    if in_stage(folder) or not is_home(folder):
        return Path(folder)
    return stage_of(folder)


def data_dir(folder) -> Path:
    return Path(folder) / DATA


def data_file(folder, name: str) -> Path | None:
    """transcript.json, plan.json …: from Studio data, an older .work, or the scratch folder."""
    folder = Path(folder)
    st = stage_path(folder) if not in_stage(folder) else None
    for p in (folder / DATA / name, folder / ".work" / name, *([st / ".work" / name] if st else [])):
        if p.is_file():
            return p
    return None


def save_data(work: Path, home: Path) -> None:
    """Keep the small saved steps with the episode (in WorkDrive), so a remake on any Mac is quick."""
    d = Path(home) / DATA
    for name in DATA_FILES:
        src = Path(work) / name
        if not src.is_file():
            continue
        try:
            if not (d / name).exists() or not filecmp.cmp(src, d / name, shallow=False):
                d.mkdir(parents=True, exist_ok=True)
                tmp = d / (name + ".part")
                shutil.copy2(src, tmp)
                os.replace(tmp, d / name)
        except OSError:
            pass


def hydrate(home: Path, stage: Path) -> None:
    """A new Mac, or a scratch folder that was cleaned: the saved steps come back from Studio data."""
    work = Path(stage) / ".work"
    work.mkdir(parents=True, exist_ok=True)
    for name in DATA_FILES:
        src = Path(home) / DATA / name
        if src.is_file() and not (work / name).exists():
            try:
                shutil.copy2(src, work / name)
            except OSError:
                pass


def settle(home: Path, log=print) -> Path:
    """Get an episode folder ready for 1.11 and return its scratch folder. An older run's .work, Sound test and
    Sound lab move out to the scratch folder (in WorkDrive they'd only take space and upload time), the small
    saved steps go to Studio data, and the scratch folder gets back what a remake needs."""
    home = Path(home)
    stage = stage_of(home)
    try:
        if (home / ".work").is_dir():
            save_data(home / ".work", home)
            if not (stage / ".work").exists():
                move(home / ".work", stage / ".work")
            else:
                shutil.rmtree(home / ".work", ignore_errors=True)
        for name in KEEP_LOCAL:
            if (home / name).is_dir() and not (stage / name).exists():
                move(home / name, stage / name)
    except OSError as e:
        log(f"Couldn't tidy {home.name} ({e}).")
    hydrate(home, stage)
    return stage


def publish(stage: Path, home: Path, log=print, shorts: bool = True) -> list[str]:
    """Move what this run made from the scratch folder into the episode folder (WorkDrive) in one go.
    New shorts replace the old ones, and their trims (studio.py has already put saved trims back on them).
    shorts=False (a run that didn't make shorts): the shorts in the episode folder stay as they are."""
    stage, home = Path(stage), Path(home)
    home.mkdir(parents=True, exist_ok=True)
    moved = []
    if shorts and (stage / "Shorts").is_dir():
        for p in (home / "Shorts", home / DATA / "Trim", home / DATA / "Before trimming"):
            remove(p)
    for item in sorted(stage.iterdir()):
        if item.name.startswith(".") or item.name in KEEP_LOCAL or item.name == DATA:
            continue
        if item.name == "Shorts" and not shorts:
            continue
        remove(home / item.name)
        move(item, home / item.name)
        moved.append(item.name)
    sdata = stage / DATA
    if sdata.is_dir() and shorts:
        (home / DATA).mkdir(parents=True, exist_ok=True)
        for item in sorted(sdata.iterdir()):
            remove(home / DATA / item.name)
            move(item, home / DATA / item.name)
        shutil.rmtree(sdata, ignore_errors=True)
    save_data(stage / ".work", home)
    return moved


def clean_stages(keep: set[str] | None = None) -> None:
    """Scratch folders not touched for a month go (everything in them can be made again)."""
    if not STAGE_ROOT.is_dir():
        return
    cutoff = time.time() - STAGE_DAYS * 86400
    for d in STAGE_ROOT.iterdir():
        if not d.is_dir() or (keep and d.name in keep):
            continue
        try:
            newest = d.stat().st_mtime
            for x in d.iterdir():
                newest = max(newest, x.lstat().st_mtime)
                if x.is_dir() and not x.is_symlink():
                    for y in x.iterdir():
                        newest = max(newest, y.lstat().st_mtime)
        except OSError:
            continue
        if newest < cutoff:
            shutil.rmtree(d, ignore_errors=True)


# ───────────────────────── a new recording ─────────────────────────

def adopt(src: Path, cfg: dict, log=print) -> tuple[Path, Path]:
    """Give a dropped recording its episode folder (in WorkDrive; on this Mac for now if WorkDrive isn't
    there), copying the recording in (1.11.1; 1.9-1.11.0 moved it). Returns (recording, episode folder). Never raises: on any problem it
    keeps the 1.8 layout."""
    stem = src.stem
    legacy = src.parent / f"{stem} - Studio"
    lib, in_wd = home_root(cfg, create=True, search=True)
    try:
        lib.mkdir(parents=True, exist_ok=True)
        lib = lib.resolve()
        here = src.parent
        home = None
        if is_home(here) and (meta(here).get("video") == str(src) or meta(here).get("video_name") == src.name):
            home = here                                       # already in its episode folder (a remake)
        elif here.parent == lib and src.suffix.lower() in VIDEO_EXT:
            home = here
        else:                                                 # a recording the episode links to, dropped again
            home = next((Path(e["folder"]) for e in registry()
                         if str(src) in (e.get("video"), e.get("source")) and Path(e["folder"]).is_dir()), None)
        if home is not None:
            if in_wd and where(home, lib) != "workdrive":
                new = move_home(home, lib, log)
                if new:
                    home = new
                    src = video_of(home) or src
            return src, home
        with Lock():
            dest = unique_folder(lib, stem, src)
            if not dest.exists() and legacy.is_dir() and movable(legacy, lib):
                move(legacy, dest)                             # an older run's folder: keeps its saved steps
                log(f"Moved {legacy.name} into {dest.parent.name} as {dest.name}.")
            dest.mkdir(parents=True, exist_ok=True)
        lc = cfg.get("library") or {}
        source = when = None
        if lc.get("move_recording", True):
            name = src.name if src.suffix.lower() in VIDEO_EXT else src.name + video_ext(src)
            if lc.get("keep_original", True):              # 1.11.1: a copy goes in; he deletes the original himself
                if src.parent != dest and not (dest / name).exists():
                    log(f"Copying the recording into its episode folder:\n    {dest}")
                    try:
                        when = recorded(src)                   # the copy is new: keep the recording's own date
                        clone_or_copy(src, dest / name)
                        source, src = str(src), dest / name
                        log(f"Copied. Your original is still here (delete it yourself once you've checked):\n    {source}")
                    except OSError as e:
                        log(f"Couldn't copy the recording ({e}). The episode folder links to the original.")
            elif movable(src, lib) and not (dest / name).exists():
                try:
                    os.rename(src, dest / name)
                    src = dest / name
                    log(f"Moved the recording into its episode folder:\n    {dest}")
                except OSError as e:
                    log(f"The recording stays where it is ({e}). The episode folder links to it.")
            elif src.parent != dest:
                log("The recording stays where it is (another drive or another synced folder). "
                    "The episode folder links to it.")
        write_meta(dest, video=str(src), source=source, pending=not in_wd,
                   recorded=when if source else None)
        if not in_wd:
            log("The WorkDrive folder for episodes wasn't found on this Mac (is WorkDrive TrueSync running?), so "
                f"this episode is saved on the Mac for now:\n    {dest}\n  It moves to WorkDrive by itself once "
                "WorkDrive is found. Or pick the folder in the Episodes tab (Pick the WorkDrive folder…).")
        return src, dest
    except OSError as e:
        log(f"Couldn't set up the episode folder in {lib} ({e}). Using the folder next to the video.")
        return src, legacy


def _repoint(paths: dict[str, str]) -> None:
    """Point old runs (Try again, Sound lab, Open folder) at the new places."""
    if not paths or not STATUS_DIR.is_dir():
        return
    for sp in STATUS_DIR.glob("*.json"):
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


def move_home(folder: Path, wd: Path, log=print) -> Path | None:
    """Move an episode folder that's on the Mac into WorkDrive (its scratch files stay on the Mac)."""
    folder = Path(folder)
    try:
        settle(folder, log)
        m = meta(folder)
        rec = video_of(folder, m)
        with Lock():
            dest = unique_folder(wd, m.get("name") or folder.name)
            if dest.exists():
                dest = wd / f"{safe_name(m.get('name') or folder.name)} ({int(time.time())})"
            move(folder, dest)
            save_registry([e for e in registry() if e["folder"] not in (str(folder), str(dest))])
    except OSError as e:
        log(f"Couldn't move {folder.name} to WorkDrive yet ({e}). It stays on the Mac for now.")
        return None
    video = str(dest / rec.name) if rec and folder in rec.parents else m.get("video")
    write_meta(dest, pending=False, video=video, moved_to_workdrive=time.time())
    _repoint({str(folder): str(dest)})
    log(f"Moved {dest.name} into WorkDrive:\n    {dest}")
    return dest


def rename_episode(folder, new_name: str, ffmpeg: str | None = None, log=print) -> Path:
    """1.11.1: give an episode a new name: its folder, the files named after it (full episodes, MP3, captions,
    show notes), the recording inside it, the MP3's title and the show notes' heading. Shorts, trims, the
    transcript, the plan and the saved sound are untouched (none of them use the name). Raises ValueError
    with a message for him."""
    folder = Path(folder)
    m = meta(folder)
    old = m.get("name") or folder.name
    raw = (new_name or "").strip()
    if not raw:
        raise ValueError("Type a name for the episode.")
    new = safe_name(raw)
    if new == old and folder.name == new:
        raise ValueError("That's already its name.")
    dest = folder.parent / new
    case_only = dest.exists() and os.path.samefile(dest, folder)
    if dest.exists() and not case_only:
        raise ValueError(f"There's already an episode called “{new}”. Pick another name.")
    plan = []                                             # (from, to), all inside the folder
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.name.startswith(old + " - "):
            plan.append((p, folder / (new + p.name[len(old):])))
    rec = video_of(folder, m)
    new_rec = None
    if rec and rec.parent == folder:
        new_rec = folder / (new + (rec.suffix if rec.suffix.lower() in VIDEO_EXT else video_ext(rec)))
        if new_rec.name != rec.name:
            plan.append((rec, new_rec))
    for a, b in plan:
        if b.exists() and not os.path.samefile(a, b):
            raise ValueError(f"“{b.name}” is already in the folder. Move it out first.")
    done = []
    try:
        for a, b in plan:
            if a.name != b.name:
                os.rename(a, b)
                done.append((a, b))
    except OSError as e:
        for a, b in reversed(done):
            try:
                os.rename(b, a)
            except OSError:
                pass
        raise ValueError(f"Couldn't rename the files ({e}). Close any of them that are open, then try again.")
    # The name inside the files: the MP3's title (podcast apps show it) and the show notes' first line.
    mp3 = folder / f"{new} - Podcast Audio.mp3"
    if mp3.is_file() and ffmpeg:
        tmp = scratch_for(folder) / "rename.mp3"
        try:
            tmp.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(mp3), "-map", "0", "-c", "copy",
                                "-metadata", f"title={new}", "-id3v2_version", "3", str(tmp)],
                               capture_output=True, timeout=300)
            if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                try:
                    os.replace(tmp, mp3)
                except OSError:
                    shutil.copyfile(tmp, mp3)
            else:
                log(f"Couldn't change the MP3's title: {r.stderr.decode(errors='replace')[-300:]}")
        except (OSError, subprocess.SubprocessError) as e:
            log(f"Couldn't change the MP3's title ({e}).")
        finally:
            tmp.unlink(missing_ok=True)
    notes = folder / f"{new} - Show Notes.md"
    if notes.is_file():
        try:
            t = notes.read_text()
            if t.startswith(f"# {old}\n"):
                notes.write_text(f"# {new}\n" + t[len(f"# {old}\n"):])
        except (OSError, UnicodeError):
            pass
    pack = folder / f"{new} - Content Pack.html"          # 1.12
    if pack.is_file():
        try:
            t, esc = pack.read_text(), html.escape
            for tag in ("<title>", "<h1>"):
                t = t.replace(tag + esc(old), tag + esc(new), 1)
            pack.write_text(t)
        except (OSError, UnicodeError):
            pass
    try:
        if case_only:
            tmp_dir = folder.with_name(f"{new}.renaming")
            os.rename(folder, tmp_dir)
            os.rename(tmp_dir, dest)
        elif folder.name != new:
            os.rename(folder, dest)
    except OSError as e:
        raise ValueError(f"The files were renamed, but not the folder ({e}). Close anything open from it and "
                         "try again.")
    with Lock():
        save_registry([e for e in registry() if e["folder"] not in (str(folder), str(dest))])
    write_meta(dest, name=new, video=str(dest / new_rec.name) if new_rec else m.get("video"), renamed=time.time())
    # Old runs (Try again, Sound lab, Open folder, the Earlier list) follow the new names.
    maps = []
    if rec and new_rec:
        maps.append((str(rec), str(dest / new_rec.name)))
    maps.append((str(folder), str(dest)))
    if STATUS_DIR.is_dir():
        for sp in STATUS_DIR.glob("*.json"):
            d, changed = read_json(sp), False
            for k in ("video", "out", "soundtest", "original"):
                val = d.get(k)
                if not isinstance(val, str):
                    continue
                for a, b in maps:
                    if val == a or val.startswith(a + "/"):
                        d[k], changed = b + val[len(a):], True
                        break
            if changed and new_rec and d.get("video") == str(dest / new_rec.name):
                d["name"] = new_rec.name
            if changed:
                st = sp.stat()
                write_json(sp, d)
                os.utime(sp, (st.st_atime, st.st_mtime))
    log(f"Renamed “{old}” to “{new}”.")
    return dest


def sync_pending(cfg: dict | None = None, log=print, busy: set[str] | None = None) -> list[str]:
    """Episodes made while WorkDrive wasn't there go there now. Older (1.9) episodes on the Mac stay put."""
    cfg = cfg or config()
    wd = studio_home(cfg)
    if not wd:
        return []
    cands = {e["folder"] for e in registry()}
    lib = root(cfg)
    if lib.is_dir():
        cands |= {str(p) for p in lib.iterdir() if p.is_dir()}
    done = []
    for f in sorted(cands):
        if os.path.isdir(f) and meta(f).get("pending") and where(f, wd) == "pending" \
                and os.path.realpath(f) not in (busy or set()):
            new = move_home(Path(f), wd, log)
            if new:
                done.append(str(new))
    return done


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
    """Once: move each 1.8 '<name> - Studio' folder and its recording into the folder on the Mac. Safe to
    re-run. (Since 1.11 they show as older episodes on this Mac, with a button to delete them.)"""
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
                if movable(sdir, lib) and not in_cloud(sdir):
                    dest = unique_folder(lib, name)
                    os.rename(sdir, dest)
                    paths[s] = str(dest)
                else:
                    dest = sdir
                    report["left"].append(s)
                if video and video.is_file() and movable(video, lib) and not in_cloud(video) \
                        and not (dest / video.name).exists():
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
        _repoint(paths)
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
    ("pack", "Content Pack"),
    ("thumbs", "Thumbnails"),
    ("shorts", "Shorts"),
    ("test", "Sound test"),
    ("lab", "Sound lab"),
    ("work", "Working files"),
]


def part_paths(folder: Path, m: dict) -> dict[str, list[Path]]:
    """The files on disk behind each part of one episode: in its folder and its scratch folder on the Mac."""
    folder = Path(folder)
    f: dict[str, list[Path]] = {}
    v = video_of(folder, m)
    if v:
        f["rec"] = [v]
    st = stage_path(folder, m)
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
        elif n.endswith(" - Content Pack.html"):
            k = "pack"
        elif re.search(r" - Thumbnail \d\.jpg$", n):
            k = "thumbs"
        elif n == "Shorts" and p.is_dir():
            k = "shorts"
        elif n in ("Sound test", "Sound tests") and p.is_dir():
            k = "test"
        elif n == "Sound lab" and p.is_dir():
            k = "lab"
        elif "rec" not in f and p.suffix.lower() in VIDEO_EXT and p.is_file() and " - " not in p.stem:
            k = "rec"                                   # recording without a known path in the episode info
        if k:
            f.setdefault(k, []).append(p)
    if "shorts" in f:                                   # the shorts' trims and uncut versions go with them
        for b in (folder / DATA / "Before trimming", folder / DATA / "Trim"):
            if b.is_dir():
                f["shorts"].append(b)
    if st and st.is_dir():
        for n, k in (("Sound test", "test"), ("Sound tests", "test"), ("Sound lab", "lab")):
            if (st / n).is_dir():
                f.setdefault(k, []).append(st / n)
    big = big_work_files(folder) + (big_work_files(st) if st else [])
    if big:
        f["work"] = big
    return f


def describe(entry: dict, runs: dict[str, str], wd: Path | None = None) -> dict:
    folder = Path(entry["folder"])
    e = {"id": ep_id(folder), "folder": str(folder), "label": label(folder), "name": entry.get("name") or folder.name,
         "date": entry.get("recorded"), "kept": False, "where": ""}
    if not folder.is_dir():
        e.update(missing=True, parts={}, size=0)
        return e
    m = meta(folder)
    paths = part_paths(folder, m)
    parts = {k: {"size": sum(size_of(p) for p in ps), "outside": k == "rec" and folder not in ps[0].parents,
                 "cloud": k == "rec" and in_cloud(ps[0]) and folder not in ps[0].parents}
             for k, ps in paths.items()}
    shorts = sorted(folder.glob("Shorts/[0-9][0-9] - *.mp4"))
    sf = data_file(folder, "sound.json")
    sound = read_json(sf) if sf else {}
    done_episode = "cap" in paths or "raw" in paths
    import posted
    e.update(
        name=m.get("name") or e["name"],
        date=m.get("recorded") or e["date"] or recorded(paths["rec"][0] if "rec" in paths else folder),
        duration=m.get("duration"), preview=m.get("preview"), kept=bool(m.get("kept")),
        kind="episode" if done_episode and not m.get("preview") else "test",
        ai=bool(sound.get("ai")), shorts=len(shorts), posted=posted.count(folder, [p.name for p in shorts]), workdrive="", where=where(folder, wd, m),
        parts=parts, size=sum(p["size"] for p in parts.values()) + size_of(folder / DATA) + size_of(folder / META),
        run=runs.get(str(folder), ""), finished=m.get("finished"),
    )
    return e


def scan(cfg: dict | None = None, wd: Path | None = None, search: bool | None = None) -> dict:
    cfg = cfg or config()
    lib = root(cfg)
    if wd is None:
        wd = studio_home(cfg, search=search)
    reg = registry()
    entries = {e["folder"]: e for e in reg}
    for base in [x for x in (wd, lib) if x and x.is_dir()]:
        for p in sorted(base.iterdir()):
            if p.is_dir() and not p.name.startswith(".") and p.name != MARKER and str(p) not in entries \
                    and (is_home(p) or (p / ".work").is_dir()):
                entries[str(p)] = {"folder": str(p)}
    # A folder renamed or moved in WorkDrive (or the folder around it): the same episode, found at its new
    # place by its uid. Its old entry goes, so it isn't listed twice as "Folder not found".
    here = set()
    for f in entries:
        if os.path.isdir(f):
            m = meta(f)
            here |= {m.get("uid"), (m.get("name"), m.get("video_name"))}
    stale = [e["folder"] for e in reg if not os.path.isdir(e["folder"]) and (
        e.get("uid") in here or (e.get("name"), os.path.basename(e.get("video") or "") or None) in here)]
    if stale:
        for f in stale:
            entries.pop(f, None)
        try:
            with Lock():
                save_registry([e for e in registry() if e["folder"] not in stale])
        except OSError:
            pass
    runs: dict[str, str] = {}
    if STATUS_DIR.is_dir():
        for sp in sorted(STATUS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime):
            d = read_json(sp)
            if d.get("out") and d.get("video") and os.path.exists(d["video"]):
                runs[d["out"]] = sp.stem                  # newest run wins: the Sound lab works on it
    eps = [describe(e, runs, wd) for e in entries.values()]
    eps.sort(key=lambda e: -(e.get("date") or 0))
    home = wd or lib
    return {"episodes": eps, "folder": str(home), "folder_label": label(home), "workdrive": bool(wd)}


def label(p: Path) -> str:
    p = Path(p)
    c = cloud_root(p)
    if c is not None:
        name = "WorkDrive" if "WorkDrive" in c.name else ("iCloud Drive" if c.parent.name == "Mobile Documents"
                                                          else c.name)
        return " › ".join([name, *p.relative_to(c).parts])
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
    """The paths behind the chosen parts of one episode. 'all' = the whole folder, its scratch folder on the
    Mac, and the recording."""
    folder = Path(e["folder"])
    m = meta(folder)
    paths = part_paths(folder, m)
    if "all" in keys:
        out = [folder]
        st = stage_path(folder, m)
        if st and st.is_dir():
            out.append(st)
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
