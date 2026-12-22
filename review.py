"""Green Effect Studio 1.13: the before-you-post check, and the words for the thumbnails. One Claude call per episode,
beside the video steps like the content pack; any problem is only logged.

Claude points at lines worth a second look: a promised rate, return, saving or approval; details that could identify
a client; numbers that sound wrong. Every quote is checked against the transcript, and one that isn't there is
dropped. It's a second pair of eyes, not legal or compliance advice, and nothing is ever changed or blocked by it.

review.json (.work and Studio data) = {"flags": [{id, kind, s, e, quote, why, fix, ok}], "thumbnails": [...]}.
Times are in the recording. `ok`: he pressed "Fine as it is".
"""
from __future__ import annotations

import json
import re
import threading
from difflib import SequenceMatcher
from pathlib import Path

NAME = "review.json"
KINDS = {"promise": "Sounds like a promise", "client": "Could identify a client", "number": "Check this number"}
_S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "flags": {"type": "array", "items": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": list(KINDS)}, "start": {"type": "number"},
                           "quote": _S, "why": _S, "fix": _S},
            "required": ["kind", "start", "quote", "why", "fix"], "additionalProperties": False}},
        "thumbnails": {"type": "array", "items": {
            "type": "object", "properties": {"text": _S, "highlight": _S},
            "required": ["text", "highlight"], "additionalProperties": False}},
    },
    "required": ["flags", "thumbnails"],
    "additionalProperties": False,
}


def prompt(sents: list[dict], plan: dict, cfg: dict) -> str:
    lines = "\n".join(f"[{x['s']:.1f}] {x['text']}" for x in sents)
    titles = "; ".join(plan.get("episode", {}).get("titles", [])[:5])
    return f"""You help {cfg['host']}, a mortgage professional in Ontario, Canada, before he posts an episode of {cfg['show_name']} ({cfg['tagline']}).
Below is the speech-to-text transcript. Each line starts with its time in seconds. Do two jobs.

1. FLAGS. List the lines he should look at again before posting. Only three kinds:
- "promise": he promises or guarantees a rate, a return, a saving, an approval or an outcome to viewers, or states one as certain for everyone. Not: explaining how something works, a clearly labelled example, an opinion, a prediction he hedges, a guarantee somebody else offers.
- "client": enough detail about a client or other private person that they, or someone who knows them, could recognise them (a name, or an unusual mix of job, place, amounts and family details). Not: "a client of mine", public figures, or stories about himself.
- "number": a number that can't be right as said: the arithmetic doesn't work, it contradicts another number in the episode, or it's clearly garbled (a mortgage of 500 dollars, a rate of 45 percent). Never flag a rate, price or date only because it differs from what you remember: you may be out of date.
Be selective. A false alarm wastes his time, and an empty list is a good answer. At most 8, the most important first.
For each: `kind`; `start` (the time of its line); `quote` (his exact words copied from the transcript, 4 to 30 words, no changes); `why` (one plain sentence, max 20 words, spoken to him as "you"); `fix` (one short suggestion, max 20 words: what he could say instead, or what to check).

2. THUMBNAILS. Three different texts for the YouTube thumbnail of the whole episode. Each `text`: 2 to 5 words, max 26 characters, no punctuation except ? or !, and it must be true to what he says. It adds curiosity, it doesn't repeat the title (title ideas: {titles}). Never promise a rate, a return or a saving. `highlight`: the one word of the text to colour.

TRANSCRIPT
{lines}
"""


_words = lambda s: re.findall(r"[a-z0-9]+", s.lower())


def locate(quote: str, start: float, words: list[dict]) -> tuple[float, float] | None:
    """Where the quote is really said (nearest to the time Claude gave), or None if he never said it."""
    q = _words(quote)
    toks = [(t, i) for i, w in enumerate(words) for t in _words(w["w"])]
    if len(q) < 3 or not toks:
        return None
    best = (0.0, 0.0, 0, 0)
    n = len(q)
    for k in range(len(toks) - min(n, len(toks)) + 1):
        seg = [t for t, _ in toks[k:k + n]]
        if seg[0] != q[0] and seg[-1] != q[-1] and seg[:3] != q[:3]:
            continue
        r = SequenceMatcher(None, q, seg, autojunk=False).ratio()
        near = -abs(words[toks[k][1]]["s"] - start)
        if (round(r, 2), near) > (best[0], best[1]):
            best = (round(r, 2), near, k, min(k + n, len(toks)) - 1)
    if best[0] < 0.8:
        return None
    return words[toks[best[2]][1]]["s"], words[toks[best[3]][1]]["e"]


def clean(d: dict, words: list[dict], log=print) -> dict:
    flags = []
    for f in d.get("flags") or []:
        if f.get("kind") not in KINDS or len(flags) >= 8:
            continue
        at = locate(str(f.get("quote", "")), float(f.get("start") or 0), words)
        if not at:
            log(f"Before-you-post check: left out a line that isn't in the transcript ({str(f.get('quote'))[:60]!r}).")
            continue
        flags.append({"id": len(flags), "kind": f["kind"], "s": round(at[0], 2), "e": round(at[1], 2),
                      "quote": f["quote"].strip(), "why": f["why"].strip(), "fix": f["fix"].strip(), "ok": False})
    thumbs = [{"text": " ".join(str(t["text"]).split())[:40], "highlight": str(t.get("highlight", "")).strip()}
              for t in d.get("thumbnails") or [] if str(t.get("text", "")).strip()]
    return {"flags": flags, "thumbnails": thumbs[:3]}


class Review:
    def __init__(self) -> None:
        self.data: dict | None = None
        self.error = ""
        self.thread: threading.Thread | None = None

    def get(self) -> dict | None:
        if self.thread:
            self.thread.join(1900)
        return self.data


def start(sents: list[dict], words: list[dict], plan: dict, cfg: dict, work: Path, fresh: bool, ask,
          log=print) -> Review | None:
    if not cfg.get("before_you_post", True) or not sents:
        return None
    r, saved = Review(), work / NAME
    if saved.exists() and not fresh:
        try:
            r.data = json.loads(saved.read_text())
            log("Before-you-post check already done — reusing.")
            return r
        except ValueError:
            pass

    def run() -> None:
        try:
            d = clean(ask(prompt(sents, plan, cfg), cfg, work, SCHEMA, True), words, log)
            saved.write_text(json.dumps(d, indent=2))
            r.data = d
        except BaseException as e:  # noqa: BLE001  ask() raises SystemExit; the episode goes on either way
            r.error = str(e).strip()[-200:] or type(e).__name__
            log(f"The before-you-post check didn't work this time ({r.error}). Everything else is fine.")

    log("Claude is reading the episode for anything to check before you post…")
    r.thread = threading.Thread(target=run, daemon=True)
    r.thread.start()
    return r
