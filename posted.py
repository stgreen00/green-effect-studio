"""Green Effect Studio 1.14: where he has posted the episode and each short. Only ticks: nothing is posted from here.

posted.json (.work and Studio data) = {"marks": {"episode": {place: when}, "<short's title>": {place: when}}}. By title,
not by number, so ticks stay with their short in a remake. The list of places is his (config.json, posted.places).
"""
from __future__ import annotations

import json
import time

import library

NAME = "posted.json"


def places(cfg: dict) -> dict:
    p = (cfg.get("posted") or {}).get("places") or {}
    return {k: [str(x) for x in p.get(k) or []] for k in ("episode", "shorts")}


def marks(folder) -> dict:
    f = library.data_file(folder, NAME)
    m = (library.read_json(f) if f else {}).get("marks")
    return m if isinstance(m, dict) else {}


def info(ep, shorts: list[str]) -> dict:
    m = marks(ep.folder)
    row = lambda key, name: {"key": key, "name": name, "on": m.get(key, {})}
    return {"places": places(ep.cfg),
            "rows": [row("episode", "Full episode"), *(row(n[5:-4], n[:-4]) for n in shorts)]}


def count(folder, shorts: list[str]) -> int:
    """How many of these shorts are posted somewhere (Episodes tab)."""
    m = marks(folder)
    return sum(1 for n in shorts if m.get(n[5:-4]))


def set_places(p: dict) -> dict:
    out = {}
    for k in ("episode", "shorts"):
        seen: dict = {}
        for x in p.get(k) or []:
            x = " ".join(str(x).split())[:24]
            if x and x.lower() not in {y.lower() for y in seen}:
                seen[x] = 1
        if not seen:
            raise SystemExit("Keep at least one place in each list.")
        out[k] = list(seen)[:10]
    user = library.APP / "config.json"
    if user.exists():
        try:
            data = json.loads(user.read_text())
        except ValueError:
            raise SystemExit("Your settings file (config.json) has a typo, so the list wasn't saved.")
    else:
        data = {}
    data.setdefault("posted", {})["places"] = out
    library.write_json(user, data)
    return out


def change(ep, q: dict) -> dict:
    if "places" in q:
        return {"ok": True, "places": set_places(q["places"])}
    key, place = str(q.get("key", "")), str(q.get("place", ""))[:24]
    if not key or not place:
        raise SystemExit("Pick a place first.")
    m = marks(ep.folder)
    row = m.setdefault(key, {})
    if q.get("on"):
        row[place] = round(time.time())
    else:
        row.pop(place, None)
    if not row:
        m.pop(key)
    ep.write(NAME, {"marks": m})
    return {"ok": True, "on": m.get(key, {})}
