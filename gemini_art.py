"""Optional AI restyle for /camera style:ai.

Sends the bot's accurate render + a text description of what Rust+ says is in view to a Google Gemini
image model, asking it to repaint the picture as a Rust screenshot WITHOUT changing the layout.
The result can still invent details, so Discord labels it as AI-enhanced.
Key: config.json -> "gemini": {"api_key": "..."} (from https://aistudio.google.com/apikey).
"""
from __future__ import annotations

import base64

import aiohttp

API = "https://generativelanguage.googleapis.com/v1beta"
_model_cache: dict[str, str] = {}


class GeminiError(Exception):
    pass


GRADES = {0: "twig", 1: "wood", 2: "stone", 3: "sheet metal", 4: "armoured (high quality metal)"}
WALL_LOOK = {0: "flimsy walls woven from twigs and sticks", 1: "wooden plank walls",
             2: "grey stone brick walls", 3: "rusty corrugated sheet metal walls",
             4: "heavy dark armoured metal plate walls"}
POSE_LOOK = {"sleeping": "lying curled up asleep on the floor", "wounded": "lying wounded on the ground",
             "crouching": "crouching", "standing": "standing", "mounted": "sitting",
             "swimming": "swimming"}


def describe(entities: dict, details: list[dict], hour, kind: str) -> str:
    """Plain-language scene description for the image model. details may carry "where" (left/middle/right)."""
    grades: dict[int, int] = {}
    deployables = 0
    for e in entities.values():
        if e.HasField("player"):
            continue
        if e.HasField("grade"):
            grades[e.grade] = grades.get(e.grade, 0) + 1
        else:
            deployables += 1
    parts = []
    if grades:
        main = max(grades, key=grades.get)
        parts.append(f"Inside a Rust base with {WALL_LOOK.get(main, 'walls')} and a matching floor.")
    if deployables:
        parts.append("The boxes and blocky shapes are storage boxes and base furniture.")
    for d in details:
        gear = ", ".join(d["gear"][:5]) if d["gear"] else "ragged cloth clothes"
        where = d.get("where")
        spot = (" in the middle of the picture" if where == "middle" else f" on the {where} of the picture") if where else ""
        parts.append(f"The red rounded shape{spot} is a survivor: draw a person wearing {gear}, "
                     f"{POSE_LOOK.get(d['pose'], d['pose'])}, in that exact spot, not a ball.")
    if hour is not None:
        h = float(hour)
        parts.append("Night time, dark with moonlight." if h < 6 or h >= 20 else
                     "Early morning light." if h < 9 else "Bright midday sun." if h < 15 else
                     "Afternoon sunlight." if h < 18 else "Warm evening light.")
    return " ".join(parts)


# ---------------------------------------------------------------- reference screenshots
# Drop your own Rust screenshots into references/, named by what they show, e.g. sheet_metal_wall.png,
# sleeper.png, stone_base_night.png, hazmat_suit.png. Up to 3 that match the scene are sent along.
import os as _os
import re as _re

REF_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "references")
_GRADE_WORDS = {0: {"twig", "twigs"}, 1: {"wood", "wooden"}, 2: {"stone"},
                3: {"sheet", "metal", "sheetmetal"}, 4: {"armored", "armoured", "hqm"}}
_STOP = {"png", "jpg", "jpeg", "webp", "the", "a", "of", "and", "in", "on", "ref", "reference", "rust"}


def _words(text: str) -> set[str]:
    return {w for w in _re.split(r"[^a-z0-9]+", text.lower()) if w and w not in _STOP and not w.isdigit()}


def scene_keywords(entities: dict, details: list[dict], hour) -> set[str]:
    kw = {"base"}
    for e in entities.values():
        if e.HasField("grade") and not e.HasField("player"):
            kw |= _GRADE_WORDS.get(e.grade, set()) | {"wall", "walls", "floor"}
    for d in details:
        kw |= {"player", "person", "survivor"}
        if d["pose"] == "sleeping":
            kw |= {"sleeper", "sleeping", "sleep", "asleep"}
        else:
            kw |= _words(d["pose"])
        for g in d["gear"]:
            kw |= _words(g)
        if not d["gear"]:
            kw |= {"naked", "fresh", "spawn"}
    if hour is not None and (hour < 6 or hour >= 20):
        kw.add("night")
    return kw


def pick_refs(keywords: set[str], n: int = 3) -> list[tuple[str, str]]:
    """Best-matching reference images -> [(path, label)]."""
    if not _os.path.isdir(REF_DIR):
        return []
    scored = []
    for f in sorted(_os.listdir(REF_DIR)):
        if not f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            continue
        words = _words(_os.path.splitext(f)[0])
        score = len(words & keywords) / max(1, len(words)) ** 0.5
        if score > 0:
            scored.append((score, f))
    scored.sort(key=lambda t: -t[0])
    return [(_os.path.join(REF_DIR, f), _os.path.splitext(f)[0].replace("_", " ").replace("-", " "))
            for _, f in scored[:n]]


def _ref_text(refs) -> str:
    if not refs:
        return ""
    parts = [f"image {i} is a real Rust screenshot showing {label}" for i, (_, label) in enumerate(refs, 1)]
    return (" Reference images: " + "; ".join(parts) +
            ". Use them only for how those things look in Rust, never for the layout - the layout comes from image 0.")


def _small_png(data: bytes, limit: int = 508) -> bytes:
    import io as _io
    from PIL import Image
    im = Image.open(_io.BytesIO(data)).convert("RGB")
    s = min(1.0, limit / max(im.size))
    im = im.resize((max(16, int(im.width * s)), max(16, int(im.height * s))), Image.LANCZOS)
    buf = _io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


PROMPT = (
    "The attached image is a rough 3D reconstruction of a security camera view in the video game Rust. "
    "Repaint it so it looks like a real in-game Rust screenshot: realistic Rust textures, lighting and "
    "atmosphere. Keep EXACTLY the same camera angle, composition, layout and the position and size of every "
    "wall, floor, object and player. Do not add, remove or move anything, do not add doors, windows, people "
    "or text. Red rounded shapes are players (sleeping players lie on the floor). "
    "Scene information from the game: {desc}"
)


async def _pick_model(session: aiohttp.ClientSession, key: str) -> str:
    if key in _model_cache:
        return _model_cache[key]
    async with session.get(f"{API}/models", params={"pageSize": 200}, headers={"x-goog-api-key": key}) as r:
        data = await r.json(content_type=None)
        if r.status != 200:
            raise GeminiError(_err(r.status, data))
    names = [m["name"].split("/", 1)[1] for m in data.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])
             and "image" in m["name"] and "imagen" not in m["name"]]
    if not names:
        raise GeminiError("your Google key has no Gemini image model available")
    # prefer stable flash models, newest first
    names.sort(key=lambda n: ("preview" in n or "exp" in n, "flash" not in n, "lite" in n,
                             [-ord(c) for c in n]))
    _model_cache[key] = names[0]
    return names[0]


def _err(status: int, data) -> str:
    msg = ""
    if isinstance(data, dict):
        msg = (data.get("error") or {}).get("message", "")
    if status in (400, 401, 403) and ("API key" in msg or "PERMISSION" in msg.upper() or status != 400):
        return "Google rejected the API key - check gemini.api_key in config.json"
    if status == 429:
        if "limit: 0" in msg or "free_tier" in msg.lower():
            return ("Google gives this key no free image-generation quota - turn on billing for the key's "
                    "project in Google AI Studio to use style:ai")
        return "Google rate limit hit - try again in a minute"
    return f"Google error {status}: {msg[:200]}"


async def restyle(png: bytes, desc: str, key: str, model: str = "auto", timeout: float = 90,
                  refs=()) -> tuple[bytes, str]:
    """Returns (image bytes, model used)."""
    if not key:
        raise GeminiError("no Gemini API key - paste one into config.json under \"gemini\": {\"api_key\": ...}")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        if not model or model == "auto":
            model = await _pick_model(s, key)
        body = {
            "contents": [{"parts": [
                {"text": PROMPT.format(desc=desc) + _ref_text(refs).replace("image 0", "the first image")},
                {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(png).decode()}},
            ] + [{"inline_data": {"mime_type": "image/png",
                                  "data": base64.b64encode(_small_png(open(p_, "rb").read(), 1024)).decode()}}
                 for p_, _ in refs]}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        async with s.post(f"{API}/models/{model}:generateContent", json=body,
                          headers={"x-goog-api-key": key}) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                raise GeminiError(_err(r.status, data))
    for cand in data.get("candidates", []):
        for part in (cand.get("content") or {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"]), model
    reason = (data.get("candidates") or [{}])[0].get("finishReason") or \
        (data.get("promptFeedback") or {}).get("blockReason") or "no image returned"
    raise GeminiError(f"Gemini didn't return an image ({reason})")


# ---------------------------------------------------------------- Cloudflare Workers AI (free tier)
CF_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
CF_PROMPT = (
    "A clean in-game photo from the video game Rust, taken from a mounted security camera, with no user "
    "interface, no HUD, no text and no watermark. Rebuild image 0 with realistic Rust textures and lighting, "
    "keeping the exact same composition, camera angle and the size and place of every wall, floor and "
    "object. {desc}"
)


async def restyle_cloudflare(png: bytes, desc: str, account: str, token: str, model: str = "",
                             timeout: float = 90, refs=()) -> tuple[bytes, str]:
    """FLUX.2 [klein] image edit on Cloudflare Workers AI. Returns (image bytes, model)."""
    import io as _io
    import re
    from PIL import Image
    if not account or not token:
        raise GeminiError("no Cloudflare account ID / API token - paste them into config.json under \"cloudflare\"")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", account):
        raise GeminiError("the Cloudflare account ID should be 32 letters/digits (Dashboard > Workers AI)")
    model = model or CF_MODEL
    im = Image.open(_io.BytesIO(png)).convert("RGB")
    w, h = im.size
    s = 508 / max(w, h)                                     # inputs must be smaller than 512x512
    small = im.resize((max(16, int(w * s)), max(16, int(h * s))), Image.LANCZOS)
    buf = _io.BytesIO()
    small.save(buf, "PNG")
    out_w = 1024
    out_h = max(256, min(1920, round(out_w * h / w / 16) * 16))
    form = aiohttp.FormData()
    form.add_field("prompt", (CF_PROMPT.format(desc=desc) + _ref_text(refs[:3]))[:2000])
    form.add_field("input_image_0", buf.getvalue(), filename="camera.png", content_type="image/png")
    for i, (path, _) in enumerate(refs[:3], 1):
        with open(path, "rb") as f:
            form.add_field(f"input_image_{i}", _small_png(f.read()), filename=f"ref{i}.png",
                           content_type="image/png")
    form.add_field("width", str(out_w))
    form.add_field("height", str(out_h))
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as sess:
        async with sess.post(url, data=form, headers={"Authorization": f"Bearer {token}"}) as r:
            data = await r.json(content_type=None)
            if r.status != 200 or (isinstance(data, dict) and data.get("success") is False):
                errs = data.get("errors") if isinstance(data, dict) else None
                msg = "; ".join(str(e.get("message", e)) for e in errs) if errs else str(data)[:200]
                if r.status in (401, 403):
                    msg = "Cloudflare rejected the API token (it needs Workers AI permission)"
                elif r.status == 429 or "neuron" in msg.lower() or "limit" in msg.lower():
                    msg = f"Cloudflare free daily limit reached - resets at midnight UTC ({msg[:120]})"
                raise GeminiError(f"Cloudflare error {r.status}: {msg}"[:300])
    res = data.get("result", data) if isinstance(data, dict) else {}
    img = res.get("image") if isinstance(res, dict) else None
    if not img:
        raise GeminiError("Cloudflare didn't return an image")
    return base64.b64decode(img), model.rsplit("/", 1)[-1]


async def restyle_auto(png: bytes, desc: str, cfg: dict, refs=()) -> tuple[bytes, str]:
    """Cloudflare if its credentials are set (free), else Gemini. refs: [(path, label)] from pick_refs."""
    cf = cfg.get("cloudflare") or {}
    if (cf.get("account_id") or "").strip() or (cf.get("api_token") or "").strip():
        return await restyle_cloudflare(png, desc, (cf.get("account_id") or "").strip(),
                                        (cf.get("api_token") or "").strip(), cf.get("model") or CF_MODEL,
                                        refs=list(refs))
    g = cfg.get("gemini") or {}
    return await restyle(png, desc, (g.get("api_key") or "").strip(), g.get("model", "auto"), refs=list(refs))
