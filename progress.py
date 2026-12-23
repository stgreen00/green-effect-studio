#!/usr/bin/env python3
"""Green Effect Studio progress window: a small page on this Mac only (http://127.0.0.1:8765).

    progress.py serve                 run the page (run.sh starts it; it stops itself when idle)
    progress.py mark FILE key=value   create or update one run's status file (used by run.sh)

studio.py writes the live status of each run to logs/status/<id>.json. The page polls /api/runs.
Standard library only, so it works with the app's own Python and no extra installs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl

import library

APP = Path(__file__).resolve().parent
STATUS_DIR = APP / "logs" / "status"
PORT_FILE = STATUS_DIR / "server.port"
PORTS = range(8765, 8776)
IDLE_EXIT = 45 * 60            # stop the server after 45 idle minutes (nothing running, nobody watching)
KEEP = 30                      # status files kept
APP_ID = "green-effect-studio"
NOISE = re.compile(r"^\s*(size=|frame=|Fetching \d+ files|\d+%\|)")


# ───────────────────────── status files ─────────────────────────

def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


def write_json(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(p)


def mark(path: str, pairs: list[str]) -> None:
    p = Path(path)
    d = read_json(p)
    if not d:
        d = {"state": "queued", "queued": time.time()}
    for kv in pairs:
        k, _, v = kv.partition("=")
        d[k] = v
    if d.get("state") in ("done", "failed") and "finished" not in d:
        d["finished"] = time.time()
    if d.get("video") and not d.get("name"):
        d["name"] = os.path.basename(d["video"])
    d["updated"] = time.time()
    write_json(p, d)


def alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (ValueError, TypeError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def log_tail(path: str, n: int = 24) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 60000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = [ln.rstrip() for ln in re.split(r"[\r\n]+", text)]
    return [ln for ln in lines if ln.strip() and not NOISE.match(ln)][-n:]


def runs() -> list[dict]:
    files = sorted(STATUS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP:]:
        old.unlink(missing_ok=True)
    out = []
    for p in files:
        if len(out) >= 12:
            break
        d = read_json(p)
        if not d or d.get("hidden"):              # 1.11.1: removed from the list with × / Clear history
            continue
        d["id"] = p.stem
        if d.get("state") == "done" and d.get("out") and d.get("mode") != "soundtest" and os.path.isdir(d["out"]):
            d["ep"] = library.ep_id(d["out"])     # 1.13: for the Finish tab
        if d.get("state") == "running" and d.get("pid") and not alive(d["pid"]) \
                and time.time() - float(d.get("updated", 0)) > 20:
            d.update(state="failed", error="The app stopped part-way (did the Mac shut down or restart?). "
                                           "Click Try again: finished steps are reused.")
            write_json(p, {k: v for k, v in d.items() if k not in ("id", "tail")})
        if d.get("state") == "queued" and d.get("owner") and not alive(d["owner"]):
            d.update(state="failed", error="This video didn't start (did the Mac shut down or restart?). "
                                           "Click Try again.")
            write_json(p, {k: v for k, v in d.items() if k not in ("id", "tail")})
        if d.get("state") in ("running", "failed") and d.get("log"):
            d["tail"] = log_tail(d["log"])
        out.append(d)
    return out


def busy() -> bool:
    return any(r.get("state") in ("running", "queued") for r in runs())


def working() -> bool:
    """Something that must not be cut off by the idle timer (1.13: the Finish tab's slow jobs count too)."""
    return busy() or any(j["state"] == "running" for j in list(JOBS.values()))


# ───────────────────────── sound lab ─────────────────────────

LAB_LOCK = threading.Lock()


def lab_run(rid: str) -> dict:
    """The run the Sound lab works on: the one asked for, else the newest with a video still there."""
    cands = [STATUS_DIR / f"{rid}.json"] if rid else sorted(STATUS_DIR.glob("*.json"),
                                                            key=lambda p: p.stat().st_mtime, reverse=True)
    for p in cands:
        d = read_json(p)
        if d.get("video") and os.path.exists(d["video"]) and d.get("out"):
            d["id"] = p.stem
            return d
    return {}


def studio(args: list, timeout: int = 600, script: str = "studio.py") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GES_STATUS", "GES_IDS", "GES_STUDIO_ARGS")}
    bin_dir = APP / "bin"
    if (bin_dir / "ffmpeg").exists():
        env.setdefault("GES_FFMPEG", str(bin_dir / "ffmpeg"))
        env.setdefault("GES_FFPROBE", str(bin_dir / "ffprobe"))
    return subprocess.run([sys.executable, str(APP / script), *args], env=env, capture_output=True,
                          text=True, timeout=timeout)


def lab_info(rid: str, ai: bool = False) -> tuple[dict, int]:
    d = lab_run(rid)
    if not d:
        return {"error": "Drop a video on the app first. The Sound lab works on your latest episode."}, 404
    # 1.8: the AI track can take a few minutes the first time (one-time download, then about a minute of work)
    with LAB_LOCK:
        try:
            r = studio([d["video"], "--out", d["out"], "--sound-lab-ai" if ai else "--sound-lab"],
                       timeout=2400 if ai else 600)
        except subprocess.TimeoutExpired:
            return {"error": "That took too long. Close the Sound lab and open it again."}, 500
    if r.returncode:
        return {"error": "Couldn't make the AI version." if ai else "Couldn't prepare the sound lab.",
                "log": (r.stdout + r.stderr)[-1500:]}, 500
    info = read_json(lab_dir(d) / "lab.json")
    info["id"] = d["id"]
    return info, 200


def lab_dir(d: dict) -> Path:
    """1.11: the Sound lab lives in the episode's scratch folder on the Mac, not in WorkDrive."""
    out = d.get("out") or "/nonexistent"
    return (library.scratch_for(out) if os.path.isdir(out) else Path(out)) / "Sound lab"


# ───────────────────────── episodes (1.9) ─────────────────────────

PENDING: dict[str, dict] = {}         # token -> {"paths": [...], "forget": [...], "timer": Timer}
PENDING_LOCK = threading.Lock()
GRACE = 12                            # seconds Undo works before things go to the Trash
TRASH_ERRORS: list[str] = []          # what the Mac wouldn't move to the Trash (shown once on the page)
MOVED_NOTE: list[str] = []            # episodes just moved from the Mac to WorkDrive (shown once)


def osa_choose_folder(prompt: str, default: str = "") -> str:
    """Finder's folder picker. Returns "" when cancelled (or off a Mac)."""
    lines = ["on run argv", "set d to item 1 of argv"]
    lines += ['try', 'set f to choose folder with prompt (item 2 of argv) default location (POSIX file d as alias)',
              'on error number n', 'if n is -128 then return ""',
              'set f to choose folder with prompt (item 2 of argv)', 'end try',
              "return POSIX path of f", "end run"]
    args = ["osascript"]
    for ln in lines:
        args += ["-e", ln]
    try:
        r = subprocess.run(args + [default or str(Path.home()), prompt], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip().rstrip("/") if r.returncode == 0 else ""


def library_data() -> dict:
    cfg = library.config()
    if not library.MIGRATED.exists() and not busy():
        try:
            library.migrate(cfg, log=lambda *_: None)
        except Exception:  # noqa: BLE001  shown as before; studio.py tries again on the next video
            pass
    if not busy():        # 1.11: episodes made while WorkDrive wasn't there go there now
        try:
            moved = library.sync_pending(cfg, log=lambda *_: None)
        except Exception:  # noqa: BLE001  tried again next time
            moved = []
        if moved:
            MOVED_NOTE.extend(os.path.basename(m) for m in moved)
    d = library.scan(cfg)
    with PENDING_LOCK:
        gone = {p for v in PENDING.values() for p in v["paths"]} | {f for v in PENDING.values() for f in v["forget"]}
    if gone:      # waiting for the Trash: hide them, as if already gone
        keep = []
        for e in d["episodes"]:
            if e["folder"] in gone:
                continue
            m = library.meta(e["folder"]) if not e.get("missing") else {}
            paths = library.part_paths(Path(e["folder"]), m) if not e.get("missing") else {}
            for k, ps in paths.items():
                if all(str(p) in gone for p in ps):
                    e["parts"].pop(k, None)
            e["size"] = sum(p["size"] for p in e["parts"].values())
            keep.append(e)
        d["episodes"] = keep
    active = [r for r in runs() if r.get("state") in ("running", "queued")]
    outs = {os.path.realpath(r["out"]) for r in active if r.get("out")}
    vids = {os.path.realpath(r["video"]) for r in active if r.get("video")}
    for e in d["episodes"]:
        rec = (library.meta(e["folder"]) if not e.get("missing") else {}).get("video")
        e["making"] = os.path.realpath(e["folder"]) in outs or bool(rec and os.path.realpath(rec) in vids)
    d["busy"] = bool(active)
    d["trash_errors"] = [os.path.basename(p) for p in TRASH_ERRORS]
    TRASH_ERRORS.clear()
    d["moved"] = list(MOVED_NOTE)
    MOVED_NOTE.clear()
    return d


def finish_pending(token: str) -> None:
    with PENDING_LOCK:
        job = PENDING.pop(token, None)
    if not job:
        return
    left = library.to_trash(job["paths"])
    for f in job["forget"]:
        library.forget(f)
    for p in job["paths"]:                       # a whole episode folder that went: forget it too
        if p in job["folders"] and p not in left:
            library.forget(p)
    if left:
        TRASH_ERRORS.extend(left)
        (STATUS_DIR.parent / "library-trash-errors.txt").write_text("\n".join(left) + "\n")


def flush_pending() -> None:
    with PENDING_LOCK:
        tokens = list(PENDING)
    for t in tokens:
        PENDING[t]["timer"].cancel()
        finish_pending(t)


def library_post(path: str, body: dict) -> tuple[dict, int]:
    cfg = library.config()
    ids = [str(i) for i in body.get("ids", []) if isinstance(i, str)]
    if path == "/api/library/keep":
        for e in library.scan(cfg)["episodes"]:
            if e["id"] in ids and not e.get("missing"):
                library.write_meta(e["folder"], kept=bool(body.get("kept")))
        return {"ok": True}, 200
    if path == "/api/library/rename":
        e = library.find(str(body.get("id", "")), cfg)
        if not e or e.get("missing"):
            return {"error": "That folder isn't there any more."}, 404
        if being_made(e["folder"]):
            return {"error": f"{e['name']} is being made right now. Rename it when it's done."}, 409
        ff = APP / "bin" / "ffmpeg"
        notes: list[str] = []
        with TRIM_LOCK:
            try:
                new = library.rename_episode(e["folder"], str(body.get("name", ""))[:200],
                                             ffmpeg=str(ff) if ff.exists() else shutil.which("ffmpeg"),
                                             log=notes.append)
            except ValueError as err:
                return {"error": str(err)}, 400
        return {"ok": True, "name": new.name, "notes": notes}, 200
    if path == "/api/library/open":
        e = library.find(str(body.get("id", "")), cfg)
        if not e or e.get("missing"):
            return {"error": "That folder isn't there any more."}, 404
        k = body.get("k")
        folder = Path(e["folder"])
        paths = library.part_paths(folder, library.meta(folder))
        if k == "folder":
            target, reveal = folder, False
        elif k == "wd":
            target, reveal = e.get("workdrive"), False
        elif k in ("rec",):
            target, reveal = (paths.get(k) or [None])[0], True
        elif k in paths:
            target, reveal = paths[k][0], False
        else:
            target, reveal = None, False
        if not target or not os.path.exists(target):
            return {"error": "That file isn't there any more."}, 404
        subprocess.run(["open", "-R", str(target)] if reveal else ["open", str(target)], capture_output=True)
        return {"ok": True}, 200
    if path == "/api/library/trash":
        items = body.get("items")
        if not isinstance(items, list) or not items:
            return {"error": "Nothing picked."}, 400
        eps = {e["id"]: e for e in library.scan(cfg)["episodes"]}
        busy_videos = {os.path.realpath(r["video"]) for r in runs()
                       if r.get("state") in ("running", "queued") and r.get("video")}
        busy_outs = {os.path.realpath(r["out"]) for r in runs() if r.get("state") in ("running", "queued") and r.get("out")}
        want: dict[str, list[str]] = {}
        for it in items:
            if isinstance(it, dict) and it.get("id") in eps and it.get("k") in (
                    "all", "forget", *[k for k, _ in library.PARTS]):
                want.setdefault(it["id"], []).append(it["k"])
        paths, forget, folders = [], [], []
        for eid, keys in want.items():
            e = eps[eid]
            if os.path.realpath(e["folder"]) in busy_outs:
                return {"error": f"{e['name']} is being made right now. Wait until it's finished."}, 409
            if "forget" in keys or e.get("missing"):
                forget.append(e["folder"])
                continue
            every = {k for k in e["parts"]}
            if "all" in keys or (every and every <= set(keys)):
                keys = ["all"] + (["rec"] if "rec" in keys else [])
                folders.append(e["folder"])
            for p in library.targets(e, keys):
                if os.path.realpath(p) in busy_videos:
                    return {"error": f"{e['name']} is being made right now. Wait until it's finished."}, 409
                paths.append(str(p))
        if not paths and not forget:
            return {"error": "Nothing left to remove."}, 404
        token = hashlib.sha1(os.urandom(8)).hexdigest()[:10]
        timer = threading.Timer(GRACE, finish_pending, [token])
        with PENDING_LOCK:
            PENDING[token] = {"paths": paths, "forget": forget, "folders": folders, "timer": timer}
        timer.daemon = True
        timer.start()
        size = sum(library.size_of(p) for p in paths)
        return {"ok": True, "token": token, "bytes": size, "grace": GRACE}, 200
    if path == "/api/library/undo":
        token = str(body.get("token", ""))
        with PENDING_LOCK:
            job = PENDING.pop(token, None)
        if not job:
            return {"error": "Too late: it's already in the Trash. You can drag it back from there."}, 410
        job["timer"].cancel()
        return {"ok": True}, 200
    if path == "/api/library/remake":
        if busy():
            return {"error": "Wait until the current video is finished."}, 409
        videos = []
        for e in library.scan(cfg)["episodes"]:
            if e["id"] in ids and not e.get("missing"):
                rec = library.part_paths(Path(e["folder"]), library.meta(e["folder"])).get("rec")
                if rec:
                    videos.append(str(rec[0]))
        if not videos:
            return {"error": "The recordings aren't there any more."}, 404
        spawn_run(videos)
        return {"ok": True, "count": len(videos)}, 200
    if path == "/api/library/forget":
        e = library.find(str(body.get("id", "")), cfg)
        if e:
            library.forget(e["folder"])
        return {"ok": True}, 200
    if path == "/api/library/locate":
        e = library.find(str(body.get("id", "")), cfg)
        if not e:
            return {"error": "not found"}, 404
        new = osa_choose_folder(f"Where is the folder for {e['name']} now?", str(library.root(cfg)))
        if not new:
            return {"ok": False}, 200
        library.relocate(e["folder"], new)
        m = library.meta(new)
        if not m.get("name"):
            library.write_meta(new, name=e["name"], recorded=e.get("date"))
        return {"ok": True}, 200
    if path == "/api/library/where":
        # 1.11: picks the WorkDrive folder for the episodes (normally found by itself)
        start = library.studio_home(cfg, search=False) or (library.wd_roots() or [Path.home()])[0]
        new = osa_choose_folder("Pick the WorkDrive folder for your episodes", str(start))
        if not new:
            return {"ok": False}, 200
        try:
            library.set_studio_home(Path(new))
        except OSError as e:
            return {"error": f"Couldn't use that folder ({e})."}, 500
        return {"ok": True, "folder": new, "label": library.label(Path(new))}, 200
    return {"error": "not found"}, 404


# ───────────────────────── trim shorts (1.10) ─────────────────────────

TRIM_LOCK = threading.Lock()


def being_made(folder: str) -> bool:
    for r in runs():
        if r.get("state") in ("running", "queued") and r.get("out") \
                and os.path.realpath(r["out"]) == os.path.realpath(folder):
            return True
    return False


def shorts_data(eid: str) -> tuple[dict, int]:
    cfg = library.config()
    eps = [e for e in library.scan(cfg)["episodes"] if not e.get("missing") and e.get("shorts")]
    eps.sort(key=lambda e: (e.get("date") or 0, e.get("finished") or 0), reverse=True)
    pick = next((e for e in eps if e["id"] == eid), None) if eid else (eps[0] if eps else None)
    if not pick:
        return {"error": "No shorts yet. Drop a video on the app first." if not eid
                else "That episode isn't there any more.", "episodes": []}, 404
    with TRIM_LOCK:
        r = studio(["info", pick["folder"]], timeout=300, script="trim.py")
    if r.returncode:
        return {"error": "Couldn't read the shorts.", "log": (r.stdout + r.stderr)[-1500:]}, 500
    d = json.loads(r.stdout)
    d.update(id=pick["id"], name=pick["name"], making=being_made(pick["folder"]),
             episodes=[{"id": e["id"], "name": e["name"], "date": e.get("date"), "shorts": e["shorts"]} for e in eps])
    return d, 200


def short_file(eid: str, n: str) -> Path | None:
    """The short the trimmer plays: the original (uncut) one when there is one."""
    e = library.find(eid, library.config())
    if not e or e.get("missing") or not re.fullmatch(r"\d\d", n):
        return None
    sdir = Path(e["folder"]) / "Shorts"
    for f in sorted(sdir.glob(f"{n} - *.mp4")):
        for orig in (library.data_dir(e["folder"]) / "Before trimming" / f.name, sdir / ".originals" / f.name):
            if orig.is_file():
                return orig
        return f
    return None


def short_thumb(eid: str, n: str) -> Path | None:
    """A still from the short for the shelf, made once and kept in the episode's scratch folder on the Mac."""
    f = short_file(eid, n)
    e = library.find(eid, library.config()) if f else None
    if not f or not e:
        return None
    jpg = library.scratch_for(e["folder"]) / ".thumbs" / f"{f.stem}.jpg"
    if not jpg.exists() or jpg.stat().st_mtime < f.stat().st_mtime:
        jpg.parent.mkdir(parents=True, exist_ok=True)
        ff = APP / "bin" / "ffmpeg"
        subprocess.run([str(ff) if ff.exists() else "ffmpeg", "-v", "error", "-y", "-ss", "0.8", "-i", str(f),
                        "-frames:v", "1", "-vf", "scale=216:-2", str(jpg)], capture_output=True, timeout=60)
    return jpg if jpg.exists() else None


# ───────────────────────── finish (1.13) ─────────────────────────

CLIP_MAX = 4 << 30
JOBS: dict[tuple[str, str], dict] = {}     # (episode, what) -> {state, p, note, result | error}: the slow ones
SLOW = ("cuts", "ask", "short", "askcut")  # run in the background; the page polls /api/finish
QUICK = ("flag", "sample", "thumb", "part", "take", "posted")
QUICK_LOCK = threading.Lock()              # these read, change and write the episode's small files: one at a time


def finish_run(args: list, on_line=None) -> tuple[dict, int]:
    env = {k: v for k, v in os.environ.items() if k not in ("GES_STATUS", "GES_IDS", "GES_STUDIO_ARGS")}
    bin_dir = APP / "bin"
    if (bin_dir / "ffmpeg").exists():
        env.setdefault("GES_FFMPEG", str(bin_dir / "ffmpeg"))
        env.setdefault("GES_FFPROBE", str(bin_dir / "ffprobe"))
    log = APP / "logs" / f"finish-{args[0]}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    last = ""
    with log.open("w") as err:
        p = subprocess.Popen([sys.executable, str(APP / "finish.py"), *args], env=env, stdout=subprocess.PIPE,
                             stderr=err, text=True)
        for ln in p.stdout:
            if ln.startswith("P ") and on_line:
                on_line(ln[2:].rstrip("\n"))
            elif ln.strip():
                last = ln
        p.wait()
    try:
        d = json.loads(last)
        return d, 400 if d.get("error") else 200
    except ValueError:
        tail = " / ".join(log_tail(str(log), 2))[-300:]
        return {"error": "That didn't work. " + (tail or "Try again.")}, 500


def finish_job(eid: str, what: str, args: list, lock: bool) -> None:
    job = JOBS[(eid, what)] = {"state": "running", "p": None, "note": "", "started": time.time()}

    def line(ln: str) -> None:
        frac, _, note = ln.partition(" ")
        job.update(p=float(frac) if frac else None, note=note)

    def work() -> None:
        try:
            if lock:
                with TRIM_LOCK:
                    d, _ = finish_run(args, line)
            else:
                d, _ = finish_run(args, line)
        except Exception as e:  # noqa: BLE001
            d = {"error": str(e)[-300:]}
        job.update(state="error" if d.get("error") else "done", result=d, error=d.get("error", ""))
    threading.Thread(target=work, daemon=True).start()


def finish_data(eid: str) -> tuple[dict, int]:
    cfg = library.config()
    eps = [e for e in library.scan(cfg)["episodes"] if not e.get("missing") and e.get("finished")]
    eps.sort(key=lambda e: (e.get("date") or 0, e.get("finished") or 0), reverse=True)
    pick = next((e for e in eps if e["id"] == eid), None) if eid else (eps[0] if eps else None)
    if not pick:
        return {"error": "No finished episodes yet. Drop a video on the app first." if not eid
                else "That episode isn't there any more."}, 404
    d, code = finish_run(["info", pick["folder"]])
    if code != 200:
        d["name"] = pick["name"]
    d.update(id=pick["id"], making=being_made(pick["folder"]), busy=busy(),
             jobs={w: j for (e, w), j in list(JOBS.items()) if e == pick["id"]},
             episodes=[{"id": e["id"], "name": e["name"]} for e in eps])
    return d, 200


def finish_post(what: str, body: dict) -> tuple[dict, int]:
    eid = str(body.pop("id", ""))
    if what == "forget":                                  # the page has shown a job's answer
        job = JOBS.get((eid, str(body.get("job", ""))))
        if job and job["state"] != "running":
            JOBS.pop((eid, body["job"]), None)
        return {"ok": True}, 200
    e = library.find(eid, library.config())
    if not e or e.get("missing"):
        return {"error": "That episode isn't there any more."}, 404
    if being_made(e["folder"]):
        return {"error": "This episode is being made right now. Try again when it's done."}, 409
    args = [what, e["folder"], json.dumps(body.get("q", {}))]
    if what in SLOW:
        if any(j["state"] == "running" for (x, _), j in list(JOBS.items()) if x == eid):
            return {"error": "One thing at a time: wait for the other one to finish."}, 409
        if what not in ("ask", "askcut") and busy():
            return {"error": "Wait until the current video is finished."}, 409
        finish_job(eid, what, args, lock=what == "short")
        return {"ok": True}, 200
    if what == "sample":
        return finish_run(args)
    if what in QUICK:
        with QUICK_LOCK:
            return finish_run(args)
    if what == "apply":
        if busy() or any(j["state"] == "running" for (x, _), j in list(JOBS.items()) if x == eid):
            return {"error": "Wait until the current work is finished."}, 409
        d, code = finish_run(args)
        if code == 200:
            spawn_run([d["video"]], "--tighten")
        return d, code
    return {"error": "not found"}, 404


def finish_words(eid: str) -> tuple[dict, int]:
    e = library.find(eid, library.config())
    if not e or e.get("missing"):
        return {"error": "That episode isn't there any more."}, 404
    return finish_run(["words", e["folder"]])


def finish_clip(h, eid: str, q: dict) -> tuple[dict, int]:
    """1.14: the line he recorded again. The page sends the file itself (h: the request); it's saved in the episode's
    scratch folder, then fixes.py takes it from there."""
    size = int(h.headers.get("Content-Length") or 0)
    e = library.find(eid, library.config())
    err = None
    if not e or e.get("missing"):
        err = {"error": "That episode isn't there any more."}, 404
    elif being_made(e["folder"]) or busy():
        err = {"error": "Wait until the current video is finished."}, 409
    elif any(j["state"] == "running" for (x, _), j in list(JOBS.items()) if x == eid):
        err = {"error": "One thing at a time: wait for the other one to finish."}, 409
    elif size <= 0:
        err = {"error": "That file is empty."}, 400
    elif size > CLIP_MAX:
        err = {"error": "That file is too big. Record just the line you want to replace."}, 400
    if err:
        h.close_connection = True
        return err
    d = library.scratch_for(e["folder"]) / ".clip"
    d.mkdir(parents=True, exist_ok=True)
    f, left = d / "new.part", size
    with f.open("wb") as out:
        while left > 0:
            chunk = h.rfile.read(min(1 << 20, left))
            if not chunk:
                return {"error": "The file didn't arrive. Try again."}, 400
            out.write(chunk)
            left -= len(chunk)
    q = {"a": int(q.get("a", -1)), "b": int(q.get("b", -1)), "name": os.path.basename(str(q.get("name", ""))), "path": str(f)}
    finish_job(eid, "clip", ["clip", e["folder"], json.dumps(q)], lock=False)
    return {"ok": True}, 200


def spawn_run(videos: list[str], extra: str = "") -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("GES_STATUS", "GES_UPDATED", "GES_IDS", "GES_STUDIO_ARGS")}
    if extra:
        env["GES_STUDIO_ARGS"] = extra
    subprocess.Popen(["bash", str(APP / "run.sh"), *videos], env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ───────────────────────── web server ─────────────────────────

def page(name: str) -> bytes:
    """A page of the app, with the reminder in note.html (if there is one) above its header.
    The note's first line says from which version it stays hidden. A bad note never breaks the page."""
    html = (APP / name).read_bytes()
    try:
        note = (APP / "note.html").read_text(encoding="utf-8")
        num = lambda v: [int(x) for x in v.strip().split(".")]
        until = re.match(r"<!-- hide from version: ([\d.]+) -->", note)
        if until and num((APP / "VERSION").read_text()) < num(until[1]):
            top = b'<div class="wrap">'
            html = html.replace(top, top + b"\n" + note.encode(), 1)
    except (OSError, ValueError):
        pass
    return html


LAST_POLL = 0.0
LAST_HIT = time.time()


class Handler(BaseHTTPRequestHandler):
    server_version = "GreenEffectStudio"

    def log_message(self, *a):  # keep quiet
        pass

    def send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, d, code: int = 200) -> None:
        self.send(code, json.dumps(d).encode())

    def send_file(self, f: Path, ctype: str) -> None:
        """With Range support, so the video can be seeked (Safari won't play video without it)."""
        size = f.stat().st_size
        start, end = 0, size - 1
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with f.open("rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        global LAST_POLL, LAST_HIT
        LAST_HIT = time.time()
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            return self.send_json({"app": APP_ID, "viewer_age": time.time() - LAST_POLL})
        if path == "/api/runs":
            LAST_POLL = time.time()
            ver = (APP / "VERSION").read_text().strip() if (APP / "VERSION").exists() else ""
            return self.send_json({"runs": runs(), "now": time.time(), "version": ver})
        if path in ("/lab", "/lab.html"):
            return self.send(200, page("lab.html"), "text/html; charset=utf-8")
        if path in ("/api/lab", "/api/labai"):
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            info, code = lab_info(os.path.basename(q.get("id", "")), path == "/api/labai")
            return self.send_json(info, code)
        if path.startswith("/api/labaudio/"):
            rid, _, kind = path[len("/api/labaudio/"):].partition("/")
            d = lab_run(os.path.basename(rid)) if rid else {}
            f = lab_dir(d) / kind if d else Path("/nonexistent")
            if kind in ("original.wav", "voice.wav", "ai.wav") and f.is_file():
                return self.send(200, f.read_bytes(), "audio/wav")
        if path in ("/episodes", "/episodes.html"):
            return self.send(200, page("episodes.html"), "text/html; charset=utf-8")
        if path == "/api/library":
            LAST_POLL = time.time()
            return self.send_json(library_data())
        if path in ("/trim", "/trim.html"):
            return self.send(200, page("trim.html"), "text/html; charset=utf-8")
        if path == "/api/shorts":
            LAST_POLL = time.time()
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            info, code = shorts_data(re.sub(r"[^0-9a-f]", "", q.get("id", "")))
            return self.send_json(info, code)
        if path in ("/finish", "/finish.html"):
            return self.send(200, page("finish.html"), "text/html; charset=utf-8")
        if path == "/api/finish":
            LAST_POLL = time.time()
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            info, code = finish_data(re.sub(r"[^0-9a-f]", "", q.get("id", "")))
            return self.send_json(info, code)
        if path == "/api/finish/words":
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            info, code = finish_words(re.sub(r"[^0-9a-f]", "", q.get("id", "")))
            return self.send_json(info, code)
        if path == "/api/finish/jobs":
            LAST_POLL = time.time()
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            return self.send_json({"jobs": {w: j for (e, w), j in list(JOBS.items()) if e == q.get("id")}})
        m = re.fullmatch(r"/api/finish/(photo|sample)/([0-9a-f]+)/([0-9a-f]+)", path)
        if m:
            e = library.find(m[2], library.config())
            if e and not e.get("missing"):
                if m[1] == "sample":
                    f = library.scratch_for(e["folder"]) / ".samples" / f"{m[3]}.mp4"
                else:
                    f = next(iter(Path(e["folder"]).glob(f"* - Thumbnail {m[3][:1]}.jpg")), Path("/nonexistent"))
                if f.is_file():
                    return self.send_file(f, "video/mp4" if m[1] == "sample" else "image/jpeg")
        if path.startswith("/api/thumb/"):
            eid, _, n = path[len("/api/thumb/"):].partition("/")
            f = short_thumb(re.sub(r"[^0-9a-f]", "", eid), n)
            if f:
                return self.send(200, f.read_bytes(), "image/jpeg")
        if path.startswith("/api/short/"):
            eid, _, n = path[len("/api/short/"):].partition("/")
            f = short_file(re.sub(r"[^0-9a-f]", "", eid), n)
            if f:
                return self.send_file(f, "video/mp4")
        if path in ("/", "/index.html"):
            return self.send(200, page("progress.html"), "text/html; charset=utf-8")
        if path == "/logo.png":
            return self.send(200, (APP / "assets" / "logo.png").read_bytes(), "image/png")
        if path.startswith("/fonts/"):
            name = os.path.basename(path)
            f = APP / "assets" / "fonts" / name
            if name.endswith(".ttf") and f.is_file():
                return self.send(200, f.read_bytes(), "font/ttf")
        self.send(404, b"{}")

    def do_POST(self) -> None:
        global LAST_HIT
        LAST_HIT = time.time()
        # A custom header can't be sent cross-site without a CORS preflight, which this server never allows.
        if self.headers.get("X-GES") != "1":
            return self.send_json({"error": "forbidden"}, 403)
        if self.path.split("?", 1)[0] == "/api/finish/clip":     # the body is a video, not JSON
            q = dict(parse_qsl(self.path.partition("?")[2]))
            try:
                res, code = finish_clip(self, re.sub(r"[^0-9a-f]", "", q.get("id", "")), q)
            except (ValueError, OSError) as e:
                self.close_connection = True
                res, code = {"error": f"Couldn't save that file ({e})."}, 500
            return self.send_json(res, code)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send_json({"error": "bad request"}, 400)
        rid = os.path.basename(str(body.get("id", "")))
        d = read_json(STATUS_DIR / f"{rid}.json") if rid else {}
        what = body.get("what")
        path = self.path.split("?", 1)[0]
        if path == "/api/open" and d:
            target = {"folder": d.get("out"), "log": d.get("log"), "video": d.get("video"),
                      "workdrive": d.get("workdrive"), "soundtest": d.get("soundtest"),
                      "original": d.get("original")}.get(what)
            if what == "pack" and d.get("out"):                       # 1.12; found by name, so a rename is fine
                target = next((str(p) for p in Path(d["out"]).glob("* - Content Pack.html")), None)
            if what == "folder" and target and not os.path.isdir(target):
                target, what = d.get("video"), "video"
            if target and os.path.exists(target):
                cmd = {"log": ["open", "-e", target], "video": ["open", "-R", target],
                       "original": ["open", "-R", target]}.get(what, ["open", target])
                subprocess.run(cmd, capture_output=True)
                return self.send_json({"ok": True})
            return self.send_json({"error": "That file isn't there any more."}, 404)
        if path in ("/api/hide", "/api/hideall"):
            # 1.11.1: × and Clear history only hide rows. The status files stay (the Sound lab and the Episodes
            # tab still use them); the oldest are removed as before, after KEEP runs.
            if path == "/api/hide" and not d:
                return self.send_json({"error": "That run isn't there any more."}, 404)
            todo = [(STATUS_DIR / f"{rid}.json", d)] if path == "/api/hide" else \
                [(p, read_json(p)) for p in STATUS_DIR.glob("*.json")]
            keep = os.path.basename(str(body.get("keep", "")))
            n = 0
            for p, x in todo:
                if x and x.get("state") not in ("running", "queued") and p.stem != keep and not x.get("hidden"):
                    x["hidden"] = True
                    st = p.stat()
                    write_json(p, {k: v for k, v in x.items() if k not in ("id", "tail")})
                    os.utime(p, (st.st_atime, st.st_mtime))   # keep its place: the list is sorted by time
                    n += 1
            return self.send_json({"ok": True, "hidden": n})
        if path.startswith("/api/library/"):
            res, code = library_post(path, body)
            return self.send_json(res, code)
        if path.startswith("/api/finish/"):
            res, code = finish_post(path[len("/api/finish/"):], body)
            return self.send_json(res, code)
        if path == "/api/shorts/save":
            e = library.find(str(body.get("id", "")), library.config())
            if not e or e.get("missing"):
                return self.send_json({"error": "That episode isn't there any more."}, 404)
            if being_made(e["folder"]):
                return self.send_json({"error": "This episode is being made right now. Try again when it's done."}, 409)
            cut = body.get("cut", [])
            if not isinstance(cut, list) or not all(isinstance(i, int) for i in cut):
                return self.send_json({"error": "bad request"}, 400)
            req = {"file": os.path.basename(str(body.get("file", ""))), "cut": cut,
                   "a": int(body.get("a", 0)), "b": int(body.get("b", 10 ** 6))}
            with TRIM_LOCK:
                try:
                    r = studio(["save", e["folder"], json.dumps(req)], timeout=900, script="trim.py")
                except subprocess.TimeoutExpired:
                    return self.send_json({"error": "That took too long. Try again."}, 500)
            try:
                res = json.loads(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                res = {"error": "Couldn't save the short.", "log": (r.stdout + r.stderr)[-1500:]}
            return self.send_json(res, 200 if res.get("ok") else 500)
        if path == "/api/savesound" and d:
            sound = body.get("sound")
            if not isinstance(sound, dict):
                return self.send_json({"error": "bad request"}, 400)
            with LAB_LOCK:
                ai = body.get("ai")
                r = studio([d["video"], "--out", d["out"], "--save-sound", json.dumps(sound),
                            *([] if ai is None else ["--ai", "on" if ai else "off"])])
            if r.returncode:
                return self.send_json({"error": "Couldn't save your sound.", "log": (r.stdout + r.stderr)[-1500:]}, 500)
            return self.send_json({"ok": True})
        if path in ("/api/retry", "/api/soundtest", "/api/remake") and d:
            if busy():
                return self.send_json({"error": "Wait until the current video is finished."}, 409)
            video = d.get("video")
            if not video or not os.path.exists(video):
                return self.send_json({"error": "The original video isn't there any more."}, 404)
            test = path == "/api/soundtest" or (d.get("mode") == "soundtest" and path == "/api/retry")
            spawn_run([video], "--sound-test" if test else "")
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


def serve() -> None:
    STATUS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        library.restore_settings(log=lambda *_: None)     # 1.11: a new Mac gets his settings back
    except Exception:  # noqa: BLE001
        pass
    httpd = None
    for port in PORTS:
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit("No free port for the progress window.")
    PORT_FILE.write_text(str(httpd.server_address[1]))

    def stop(*_):
        flush_pending()
        if PORT_FILE.exists() and PORT_FILE.read_text().strip() == str(httpd.server_address[1]):
            PORT_FILE.unlink(missing_ok=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    def idle_watch():
        while True:
            time.sleep(60)
            if time.time() - max(LAST_HIT, LAST_POLL) > IDLE_EXIT and not working():
                return stop()

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=idle_watch, daemon=True).start()
    httpd.serve_forever()
    httpd.server_close()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "serve":
        serve()
    elif len(sys.argv) >= 3 and sys.argv[1] == "realpath":
        print(library.real_path(sys.argv[2]))         # run.sh: the dropped file's real name (1.11.1)
    elif len(sys.argv) >= 3 and sys.argv[1] == "mark":
        mark(sys.argv[2], sys.argv[3:])
    else:
        sys.exit(__doc__)
