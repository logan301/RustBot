"""Read a Rust base from a YouTube video with Google Gemini and turn it into a draft base.

    python -m basebuilder.video <youtube url> [creator name]

Passes:
  1. watch the whole video (about 1 frame a second) -> a grid layout + a list of things it's unsure about
  2. re-watch each unsure moment closely (more frames a second, a short clip around it)
  3. fix the layout with those answers (text only)
  4. if the rule checks complain, one more text-only fix
Anything still unsure is saved as questions for the player, and unclear parts are marked "guessed"
(orange in the viewer). The draft goes to basebuilder/drafts/ for a human to check before it joins the
shared database.

Uses the free Gemini tier (YouTube links: up to 8 hours of video a day). The key comes from
config.json -> gemini.api_key.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from .layout import SCHEMA, to_base
from .model import check

HERE = os.path.dirname(os.path.abspath(__file__))
DRAFTS = os.path.join(HERE, "drafts")
API = "https://generativelanguage.googleapis.com/v1beta"
MAX_RECHECKS = 2          # close re-checks per video (each one costs a request from the daily free limit)


class VideoError(Exception):
    pass


def _key() -> str:
    sys.path.insert(0, os.path.dirname(HERE))
    from config import load_config
    k = load_config().get("gemini", {}).get("api_key", "")
    if not k:
        raise VideoError("No Gemini key in config.json (gemini.api_key). Get one free at https://aistudio.google.com/apikey")
    return k


def _call(path: str, key: str, body: dict | None = None, timeout: int = 600) -> dict:
    req = urllib.request.Request(f"{API}/{path}", data=json.dumps(body).encode() if body else None,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="replace")
            m = re.search(r'"retryDelay":\s*"(\d+)', txt)
            wait = int(m.group(1)) + 2 if m else 20 * (attempt + 1)
            daily = "per day" in txt or "PerDay" in txt
            if e.code in (429, 503) and attempt < 2 and wait <= 90 and not daily:
                time.sleep(wait)
                continue
            if daily:
                raise VideoError("Gemini error 429: daily free limit used up for this model") from None
            msg = re.search(r'"message":\s*"([^"]+)', txt)
            raise VideoError(f"Gemini error {e.code}: {msg.group(1) if msg else txt[:300]}") from None
    raise VideoError("Gemini kept saying it's busy - try again in a few minutes")


def pick_model(key: str) -> str:
    return pick_models(key)[0]


def pick_models(key: str, lite: bool = False) -> list[str]:
    """Text models that can watch video, best first ('flash' models: free and fast)."""
    models = _call("models?pageSize=200", key).get("models", [])
    names = [m["name"].split("/")[-1] for m in models if "generateContent" in m.get("supportedGenerationMethods", [])]
    bad = ("image", "tts", "live", "audio", "embed", "lite", "thinking", "exp", "preview", "learnlm", "gemma")
    if lite:
        bad = tuple(b for b in bad if b != "lite")
        names = [n for n in names if "lite" in n]
    good = [n for n in names if "flash" in n and not any(b in n for b in bad)]
    good = good or [n for n in names if "flash" in n and not any(b in n for b in ("image", "tts", "live", "audio"))]
    if not good:
        raise VideoError("No Gemini flash model available for this key")

    def ver(n: str) -> tuple:
        m = re.search(r"(\d+)\.(\d+)", n)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return sorted(good, key=lambda n: (ver(n), "latest" not in n, -len(n)), reverse=True)


def _ask(key: str, model: str, parts: list, temperature: float = 0.2, low: bool = False) -> dict:
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": temperature}}
    if low:
        body["generationConfig"]["mediaResolution"] = "MEDIA_RESOLUTION_LOW"
    r = _call(f"models/{model}:generateContent", key, body)
    try:
        text = "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError):
        raise VideoError(f"Gemini gave no answer ({r.get('promptFeedback', r)})"[:300]) from None
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise VideoError("Gemini's answer wasn't valid JSON") from None


RULES = """Rust building facts: square foundations are 3x3 m, walls are 3 m tall and sit on the edges of
foundations/floors, triangles attach to a square's side. A TC (tool cupboard) is inside. Count carefully:
how many foundations wide and deep, which edges have doorways/doors, where the TC and loot are, how many
floors. Bases are usually symmetrical. If the video shows the base being built step by step, follow it.
Common mistakes to avoid:
- Every base has a way in: there must be a doorway (with a door) on an outside edge, usually with an
  airlock (two doors in a row) before the core.
- Honeycomb is a full ring: when triangles or squares wrap the core, include the corner pieces too so the
  outside wall has no gaps.
- List EVERY foundation/floor cell for each level, and walls between rooms as edges.
- Put the bunker/peeks/shield walls/external TCs you see in the summary (they can't be drawn yet).
For big bases, focus on the main building."""

PASS1 = """You are reading a Rust (the survival game) base-building video. Work out the base's exact layout
and fill in this JSON (comments explain the fields; output plain JSON without comments):

{schema}

{rules}

Put every moment you're NOT sure about in "uncertain" with the time in seconds where the video shows it
best, a short question, and 2-4 options. List parts the video never shows in "guessed".
Only describe the main base (ignore external walls, gates and furniture other than the listed types)."""

RECHECK = """Look closely at this short clip from a Rust base video (from {start}s to {end}s).
Question: {question}
Options: {options}
Answer as JSON: {{"answer": one of the options or "can't tell", "confident": true/false, "why": "short reason"}}"""

FIX = """Here is a Rust base layout read from a video, and answers to questions about it.
Apply the answers and return the full corrected layout in the same JSON format. Remove answered items
from "uncertain" (keep the ones answered "can't tell"). Don't change anything else.

Layout:
{layout}

Answers:
{answers}"""

REPAIR = """This Rust base layout (JSON) breaks some building rules. Fix only what's needed and return the
full corrected layout in the same format.

Problems:
{problems}

Layout:
{layout}"""


def _problems(base) -> list[str]:
    """Rule checks plus 'can you actually get in?' (a base with no way in is surely misread)."""
    from .analyze import analyze
    out = check(base)
    a = analyze(base)
    if a["raid_rockets"] is not None and a["doors_to_tc"] is None:
        out.append("There's no way in from outside to the TC without breaking a wall - a door or doorway is missing")
    return out


EXTRA_TAGS = {"bunker": "bunker", "open core": "open-core", "open-core": "open-core", "shield wall": "shield-wall",
              "external tc": "external-tc", "peek": "peeks", "wide gap": "wide-gap", "china wall": "external-walls",
              "floorstack": "floorstack", "floor stack": "floorstack", "tower": "tower"}


def _tag_from_summary(base, layout: dict) -> None:
    summary = (layout.get("summary", "") + " " + layout.get("name", "")).lower()
    base.tags = sorted(set(base.tags) | {tag for word, tag in EXTRA_TAGS.items() if word in summary})


def _asker(key: str, log=print):
    """A function that asks Gemini, moving past busy / used-up models."""
    models = pick_models(key)[:5]
    models += [m for m in pick_models(key, lite=True) if m not in models][:3]   # last resort

    def ask(parts: list, low: bool = False) -> dict:
        """Ask the first model that isn't overloaded (busy models move to the back of the line)."""
        last = None
        for m in list(models):
            try:
                out = _ask(key, m, parts, low=low)
                ask.model = m
                return out
            except VideoError as e:
                last = e
                if not any(x in str(e) for x in ("503", "high demand", "404", "no longer available", "not found", "daily free limit")):
                    raise
                models.remove(m)
                models.append(m)
                log(f"  {m} is busy, trying another model")
        raise last or VideoError("no Gemini model worked")
    ask.model = ""
    return ask


def apply_answers(layout: dict, answers: list[dict], creator: str = "", url: str = "", log=print) -> dict:
    """Apply the player's answers to the open questions (one text-only request) and rebuild the base."""
    ask = _asker(_key(), log)
    layout = ask([{"text": FIX.format(layout=json.dumps(layout), answers=json.dumps(answers))}])
    base, notes = to_base(layout, author=creator, source=url)
    _tag_from_summary(base, layout)
    base.tags = sorted(set(base.tags) | {"imported", "unverified"})
    return {"base": base, "layout": layout, "questions": layout.get("uncertain", []), "answers": answers,
            "notes": notes, "problems": _problems(base), "model": ask.model}


def read_video(url: str, creator: str = "", log=print) -> dict:
    if not re.search(r"(youtube\.com/(watch|shorts)|youtu\.be/)", url):
        raise VideoError("That doesn't look like a YouTube link")
    key = _key()
    video = {"fileData": {"fileUri": url, "mimeType": "video/*"}}
    ask = _asker(key, log)

    vid = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{6,})", url)
    cache = os.path.join(DRAFTS, "_cache", (vid.group(1) if vid else "video") + ".pass1.json")
    if os.path.exists(cache):
        log("Pass 1: using the saved reading of this video")
        with open(cache, encoding="utf-8") as f:
            layout = json.load(f)
    else:
        log("Pass 1: watching the whole video...")
        try:
            layout = ask([video, {"text": PASS1.format(schema=SCHEMA, rules=RULES)}])
        except VideoError as e:
            if "token" not in str(e).lower() and "too large" not in str(e).lower():
                raise
            log("  video too long for full detail, re-watching at lower resolution")
            layout = ask([video, {"text": PASS1.format(schema=SCHEMA, rules=RULES)}], low=True)
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump(layout, f)
    unsure = list(layout.get("uncertain", []))[:MAX_RECHECKS]
    log(f"  got {len(layout.get('levels', []))} floor(s), {len(layout.get('uncertain', []))} unsure spot(s)")

    answers = []
    for n, u in enumerate(unsure, 1):
        t = int(u.get("time_s", 0))
        start, end = max(0, t - 5), t + 8
        log(f"Pass 2.{n}: re-checking {start}-{end}s: {u.get('question', '')}")
        clip = {"fileData": {"fileUri": url, "mimeType": "video/*"},
                "videoMetadata": {"startOffset": f"{start}s", "endOffset": f"{end}s", "fps": 4}}
        try:
            a = ask([clip, {"text": RECHECK.format(start=start, end=end, question=u.get("question"),
                                                              options=u.get("options"))}])
        except VideoError as e:
            log(f"  couldn't re-check: {e}")
            continue
        log(f"  -> {a.get('answer')} ({'sure' if a.get('confident') else 'not sure'}): {a.get('why', '')}")
        answers.append({"question": u.get("question"), "about": u.get("about"), **a})

    if answers:
        log("Pass 3: applying the answers...")
        layout = ask([{"text": FIX.format(layout=json.dumps(layout), answers=json.dumps(answers))}])

    base, notes = to_base(layout, author=creator, source=url)
    _tag_from_summary(base, layout)
    problems = _problems(base)
    if problems:
        log(f"Pass 4: fixing {len(problems)} rule problem(s)...")
        try:
            fixed = ask([{"text": REPAIR.format(problems="\n".join(problems), layout=json.dumps(layout))}])
            b2, n2 = to_base(fixed, author=creator, source=url)
            if len(_problems(b2)) < len(problems):
                layout, base, notes = fixed, b2, n2
        except VideoError as e:
            log(f"  repair failed: {e}")
    questions = [u for u in layout.get("uncertain", [])]
    base.tags = sorted(set(base.tags) | {"imported", "unverified"})
    return {"base": base, "layout": layout, "questions": questions, "answers": answers, "notes": notes,
            "problems": _problems(base), "model": ask.model}


def save_draft(res: dict) -> dict:
    os.makedirs(DRAFTS, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", res["base"].name.lower()).strip("_")[:50] or "imported"
    path = os.path.join(DRAFTS, slug + ".json")
    res["base"].save(path)
    with open(os.path.join(DRAFTS, slug + ".review.json"), "w", encoding="utf-8") as f:
        json.dump({k: res[k] for k in ("layout", "questions", "answers", "notes", "problems", "model")}, f, indent=1)
    from .viewer import write
    return {"base": path, "viewer": write(path)}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m basebuilder.video <youtube url> [creator]")
    r = read_video(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
    out = save_draft(r)
    print("\nSaved:", out["viewer"])
    print("Problems:", r["problems"] or "none")
    print("Questions for you:", json.dumps(r["questions"], indent=1) if r["questions"] else "none")
    print("Fixes made:", r["notes"] or "none")
