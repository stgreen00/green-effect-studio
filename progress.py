#!/usr/bin/env python3
"""Green Effect Studio progress window: a small page on this Mac only (http://127.0.0.1:8765).

    progress.py serve                 run the page (run.sh starts it; it stops itself when idle)
    progress.py mark FILE key=value   create or update one run's status file (used by run.sh)

studio.py writes the live status of each run to logs/status/<id>.json. The page polls /api/runs.
Standard library only, so it works with the app's own Python and no extra installs.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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
    for p in files[:12]:
        d = read_json(p)
        if not d:
            continue
        d["id"] = p.stem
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


def studio(args: list, timeout: int = 600) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GES_STATUS", "GES_IDS", "GES_STUDIO_ARGS")}
    bin_dir = APP / "bin"
    if (bin_dir / "ffmpeg").exists():
        env.setdefault("GES_FFMPEG", str(bin_dir / "ffmpeg"))
        env.setdefault("GES_FFPROBE", str(bin_dir / "ffprobe"))
    return subprocess.run([sys.executable, str(APP / "studio.py"), *args], env=env, capture_output=True,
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
    info = read_json(Path(d["out"]) / "Sound lab" / "lab.json")
    info["id"] = d["id"]
    return info, 200


# ───────────────────────── web server ─────────────────────────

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
            return self.send(200, (APP / "lab.html").read_bytes(), "text/html; charset=utf-8")
        if path in ("/api/lab", "/api/labai"):
            q = dict(kv.partition("=")[::2] for kv in (self.path.split("?", 1) + [""])[1].split("&") if kv)
            info, code = lab_info(os.path.basename(q.get("id", "")), path == "/api/labai")
            return self.send_json(info, code)
        if path.startswith("/api/labaudio/"):
            rid, _, kind = path[len("/api/labaudio/"):].partition("/")
            d = lab_run(os.path.basename(rid)) if rid else {}
            f = Path(d.get("out", "/nonexistent")) / "Sound lab" / f"{kind}"
            if kind in ("original.wav", "voice.wav", "ai.wav") and f.is_file():
                return self.send(200, f.read_bytes(), "audio/wav")
        if path in ("/", "/index.html"):
            return self.send(200, (APP / "progress.html").read_bytes(), "text/html; charset=utf-8")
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
                      "workdrive": d.get("workdrive"), "soundtest": d.get("soundtest")}.get(what)
            if what == "folder" and target and not os.path.isdir(target):
                target, what = d.get("video"), "video"
            if target and os.path.exists(target):
                cmd = {"log": ["open", "-e", target], "video": ["open", "-R", target]}.get(what, ["open", target])
                subprocess.run(cmd, capture_output=True)
                return self.send_json({"ok": True})
            return self.send_json({"error": "That file isn't there any more."}, 404)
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
            env = {k: v for k, v in os.environ.items()
                   if k not in ("GES_STATUS", "GES_UPDATED", "GES_IDS", "GES_STUDIO_ARGS")}
            if path == "/api/soundtest" or (d.get("mode") == "soundtest" and path == "/api/retry"):
                env["GES_STUDIO_ARGS"] = "--sound-test"
            subprocess.Popen(["bash", str(APP / "run.sh"), video], env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


def serve() -> None:
    STATUS_DIR.mkdir(parents=True, exist_ok=True)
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
        if PORT_FILE.exists() and PORT_FILE.read_text().strip() == str(httpd.server_address[1]):
            PORT_FILE.unlink(missing_ok=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    def idle_watch():
        while True:
            time.sleep(60)
            if time.time() - max(LAST_HIT, LAST_POLL) > IDLE_EXIT and not busy():
                return stop()

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=idle_watch, daemon=True).start()
    httpd.serve_forever()
    httpd.server_close()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "serve":
        serve()
    elif len(sys.argv) >= 3 and sys.argv[1] == "mark":
        mark(sys.argv[2], sys.argv[3:])
    else:
        sys.exit(__doc__)
