"""Green Effect Studio 1.12: the content pack. One page per episode with a blog post, a newsletter blurb and an
email, written by Claude from the transcript, each with Copy buttons ("<episode> - Content Pack.html").

It runs beside the video steps (a thread), and any problem is only logged: it never holds up an episode. The text is
kept in .work/content.json (and Studio data), so a remake doesn't ask Claude again unless --replan.
No social posts: he makes those from the shorts' transcripts in his own generator.
"""
from __future__ import annotations

import html
import json
import re
import threading
from pathlib import Path

NAME = "Content Pack.html"
LINK = "[EPISODE LINK]"
_S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "blog": {"type": "object", "properties": {"title": _S, "search_description": _S, "body": _S},
                 "required": ["title", "search_description", "body"], "additionalProperties": False},
        "newsletter": {"type": "object", "properties": {"headline": _S, "body": _S},
                       "required": ["headline", "body"], "additionalProperties": False},
        "email": {"type": "object", "properties": {"subjects": {"type": "array", "items": _S}, "preview": _S, "body": _S},
                  "required": ["subjects", "preview", "body"], "additionalProperties": False},
    },
    "required": ["blog", "newsletter", "email"],
    "additionalProperties": False,
}


def prompt(sents: list[dict], plan: dict, cfg: dict) -> str:
    cta = cfg.get("episode", {}).get("cta", {}).get("line2", "")
    titles = "; ".join(plan.get("episode", {}).get("titles", [])[:3])
    text = " ".join(x["text"] for x in sents)
    return f"""You write for {cfg['host']}, who hosts {cfg['show_name']} ({cfg['tagline']}), a solo podcast in Ontario, Canada.
Below is the transcript of one episode (title ideas: {titles}). Turn it into three pieces, in {cfg['host']}'s own voice.

VOICE: write the way he talks in the transcript, without the filler. First person, casual, direct, short sentences, like advice from a friend. Canadian spelling. No em dashes, no hype, no "in today's fast-paced world" openers, no summing-up clichés.

RULES
- Use only what he says in the transcript. Never add a fact, number, rate, date, story or opinion he didn't give. If a number sounds garbled, leave it out.
- Money topics stay educational: never promise a rate, a return, a saving or an approval.
- Never name or describe a client or any other private person he mentions so they could be recognised.
- Where a link to the episode belongs, write exactly {LINK}.
- Contact line, when one is needed: {cta}

1. BLOG. `title` (max 65 characters), `search_description` (max 155 characters, for Google), `body`: 600 to 900 words (shorter if the episode is short: don't pad). Open with the point, not a greeting. Use "## " for 3 to 5 subheadings, "- " for bullet lists, **bold** sparingly, blank lines between paragraphs. End with one short invitation to listen ({LINK}) and the contact line.

2. NEWSLETTER. A blurb for a newsletter with other items in it: `headline` (max 9 words) and `body` (50 to 90 words, ends with {LINK}).

3. EMAIL. A personal email to his list: three `subjects` (max 50 characters each, no clickbait), `preview` (max 90 characters, the line shown after the subject), `body` (120 to 180 words: one idea from the episode, why it matters to the reader, then {LINK}). Start with "Hi there," and sign off with "{cfg['host'].split()[0]}" on its own line, then the contact line.

TRANSCRIPT
{text}
"""


class Pack:
    def __init__(self) -> None:
        self.data: dict | None = None
        self.error = ""
        self.thread: threading.Thread | None = None
        self.log = print

    def wait(self) -> dict | None:
        if self.thread:
            self.thread.join(1900)
        return self.data

    def save(self, path: Path, stem: str) -> bool:
        """Wait for Claude if it's still writing, then make the page. False if there's nothing to save."""
        if not self.wait():
            self.log(f"No content pack this time ({self.error or 'Claude took too long'}). "
                     "Remake the episode to try again; everything else is ready.")
            return False
        try:
            path.write_text(page(self.data, stem))
        except (OSError, KeyError, TypeError, AttributeError) as e:
            self.log(f"Couldn't write the content pack ({e}).")
            return False
        return True


def start(sents: list[dict], plan: dict, cfg: dict, work: Path, fresh: bool, ask, log=print) -> Pack | None:
    if not cfg.get("content_pack", {}).get("make", True) or not sents:
        return None
    p, saved = Pack(), work / "content.json"
    p.log = log
    if saved.exists() and not fresh:
        try:
            p.data = json.loads(saved.read_text())
            log("Content pack already written — reusing.")
            return p
        except ValueError:
            pass

    def run() -> None:
        try:
            d = ask(prompt(sents, plan, cfg), cfg, work, SCHEMA, True)
            if not all(isinstance(d.get(k), dict) and d[k].get("body") for k in ("blog", "newsletter", "email")):
                raise ValueError("Claude's answer was incomplete")
            saved.write_text(json.dumps(d, indent=2))
            p.data = d
        except BaseException as e:  # noqa: BLE001  ask() raises SystemExit; the episode goes on either way
            p.error = str(e).strip()[-200:] or type(e).__name__

    log("Claude is writing the content pack (blog, newsletter, email) in the background…")
    p.thread = threading.Thread(target=run, daemon=True)
    p.thread.start()
    return p


# ───────────────────────── the page ─────────────────────────

def rich(md: str) -> str:
    """The little Markdown the prompt allows (##, -, **bold**, paragraphs) as clean HTML."""
    inline = lambda t: re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html.escape(t, quote=False))
    out, para, items = [], [], []

    def flush() -> None:
        if para:
            out.append("<p>" + "<br>".join(inline(x) for x in para) + "</p>")
            para.clear()
        if items:
            out.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ul>")
            items.clear()
    for ln in md.replace("\r", "").split("\n"):
        ln = ln.strip()
        head, bullet = re.match(r"#{1,4}\s+(.*)", ln), re.match(r"[-*•]\s+(.*)", ln)
        if not ln:
            flush()
        elif head:
            flush()
            out.append(f"<h2>{inline(head[1])}</h2>")
        elif bullet:
            if para:
                flush()
            items.append(bullet[1])
        else:
            if items:
                flush()
            para.append(ln)
    flush()
    return "\n".join(out)


def _field(label: str, body: str, hint: str = "") -> str:
    return (f'<div class="field"><div class="fh"><h3>{html.escape(label)}</h3>'
            f'<button type="button" aria-label="Copy: {html.escape(label)}">Copy</button></div>'
            + (f'<p class="hint">{html.escape(hint)}</p>' if hint else "") + f'<div class="text">{body}</div></div>')


def page(d: dict, stem: str) -> str:
    one = lambda t: f"<p>{html.escape(str(t), quote=False)}</p>"
    b, n, e = d["blog"], d["newsletter"], d["email"]
    sections = [
        ("Blog post", "For your website.",
         _field("Title", one(b["title"])) + _field("Article", rich(b["body"]))
         + _field("Search description", one(b["search_description"]), "Goes in the page's SEO settings. Google shows it under the title.")),
        ("Newsletter blurb", "A short piece to drop into a newsletter.",
         _field("Headline", one(n["headline"])) + _field("Blurb", rich(n["body"]))),
        ("Email to your list", "A complete email. Pick one of the subject lines.",
         "".join(_field(f"Subject line {i}", one(s)) for i, s in enumerate(e["subjects"][:3], 1))
         + _field("Preview text", one(e["preview"]), "The grey line people see after the subject.")
         + _field("Email", rich(e["body"]))),
    ]
    body = "".join(f"<section><h2 class='st'>{t}</h2><p class='sub'>{s}</p>{x}</section>" for t, s, x in sections)
    body = body.replace(LINK, f'<span class="link">{LINK}</span>')
    return PAGE.replace("@@TITLE@@", html.escape(stem)).replace("@@BODY@@", body)


PAGE = """<!doctype html>
<html lang="en-CA">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>@@TITLE@@ - Content pack</title>
<style>
:root { --lime: #a2e743; --line: #dfe3d8; --ink: #14170f; --ink2: #555c4b; }
* { box-sizing: border-box; }
body { margin: 0; background: #f4f6f0; color: var(--ink); font: 17px/1.6 -apple-system, "Helvetica Neue", Arial, sans-serif; }
header { background: #000; color: #fff; padding: 28px 20px; }
.in { max-width: 780px; margin: 0 auto; }
h1 { margin: 0; font-size: 28px; line-height: 1.2; overflow-wrap: anywhere; }
header p { margin: 6px 0 18px; color: #c4c5c8; }
label { display: block; font-weight: 700; margin-bottom: 6px; }
input { width: 100%; font: inherit; padding: 11px 14px; border-radius: 10px; border: 2px solid var(--lime); background: #fff; color: var(--ink); }
main { padding: 8px 20px 60px; }
section { margin-top: 34px; }
.st { margin: 0; font-size: 24px; }
.sub { margin: 2px 0 12px; color: var(--ink2); }
.field { background: #fff; border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px; margin-bottom: 12px; }
.fh { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
h3 { margin: 0; font-size: 14px; color: var(--ink2); }
.hint { margin: 0; font-size: 14px; color: var(--ink2); }
.text { margin-top: 8px; overflow-wrap: anywhere; }
.text > :first-child { margin-top: 0; } .text > :last-child { margin-bottom: 0; }
.text h2 { font-size: 20px; margin: 1.4em 0 .4em; }
.link { background: #fdfd4f; padding: 0 4px; border-radius: 4px; } .link.set { background: none; padding: 0; }
button { font: 700 15px/1 inherit; font-family: inherit; min-height: 40px; min-width: 92px; padding: 0 16px; border-radius: 99px; border: 0; background: #000; color: #fff; cursor: pointer; }
button.ok { background: var(--lime); color: #000; }
button:focus-visible, input:focus-visible { outline: 3px solid #3f7a12; outline-offset: 2px; }
</style>
</head>
<body>
<header><div class="in">
  <h1>@@TITLE@@</h1>
  <p>Content pack, written from your episode. Read each piece before you use it.</p>
  <label for="url">Paste your episode's link here and it fills in everywhere below</label>
  <input id="url" type="url" placeholder="https://" autocomplete="off">
</div></header>
<main class="in">@@BODY@@</main>
<script>
const links = [...document.querySelectorAll(".link")], url = document.getElementById("url"), KEY = "ges-link-" + document.title;
function fill() {
  const v = url.value.trim();
  links.forEach((l) => { l.textContent = v || "[EPISODE LINK]"; l.classList.toggle("set", !!v); });
  try { localStorage.setItem(KEY, v); } catch (_) {}
}
try { url.value = localStorage.getItem(KEY) || ""; } catch (_) {}
fill();
url.addEventListener("input", fill);
let clip = null;
// Plain, unstyled text and headings go on the clipboard, so his website or email tool applies its own look.
document.addEventListener("copy", (e) => {
  if (!clip) return;
  e.clipboardData.setData("text/plain", clip.text);
  if (clip.html) e.clipboardData.setData("text/html", clip.html);
  e.preventDefault();
});
document.querySelector("main").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const t = b.closest(".field").querySelector(".text"), c = t.cloneNode(true);
  c.querySelectorAll(".link").forEach((l) => {
    const v = url.value.trim();
    if (/^https?:/.test(v)) { const a = document.createElement("a"); a.href = v; a.textContent = v; l.replaceWith(a); } else l.replaceWith(l.textContent);
  });
  const single = t.children.length === 1 && t.firstElementChild.tagName === "P";
  clip = { text: t.innerText.trim(), html: single ? "" : c.innerHTML };
  const ok = document.execCommand("copy");
  clip = null;
  b.textContent = ok ? "Copied" : "Select it and press ⌘C"; b.classList.toggle("ok", ok);
  setTimeout(() => { b.textContent = "Copy"; b.classList.remove("ok"); }, 1800);
});
</script>
</body>
</html>
"""
