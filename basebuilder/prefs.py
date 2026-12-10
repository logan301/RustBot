"""Turn what the player types ("duo, cheap, want a shooting floor, no bunker") into preferences.

Works offline with keywords. (An AI can be added later for messier text; the output format stays the same.)
"""
from __future__ import annotations

import re

FEATURES = {
    "airlock": [r"air ?locks?"],
    "honeycomb": [r"honey ?comb(ed|ing)?"],
    "shooting_floor": [r"shoot(ing)? ?(floor|roof|deck)", r"roof ?(top|deck)", r"rooftop", r"peek(s|ing)?"],
    "bunker": [r"bunker(ed)?"],
    "tc_room": [r"tc ?room", r"loot ?room"],
    "garage_door": [r"garage ?doors?"],
    "armored_door": [r"armou?red ?doors?"],
}
GROUP_WORDS = {"solo": "solo", "alone": "solo", "duo": "duo", "trio": "trio", "quad": "group", "zerg": "group",
               "clan": "group", "group": "group"}
NEG = r"(no|not|without|don'?t want|dont want|avoid|skip|hate)\s+(an?\s+|the\s+|any\s+)?"


def parse(text: str) -> dict:
    t = text.lower()
    prefs: dict = {"text": text, "group": None, "budget": None, "max_stone": None, "want": [], "avoid": [],
                   "offline_a_lot": False}
    # group size: words or numbers ("4 man", "group of 5", "me and 2 friends")
    words = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "a": "1", "my": "1"}
    t = re.sub(r"\b(me and|with|group of|\b)\s*(one|two|three|four|five|six)\b",
               lambda m: f"{m.group(1)} {words[m.group(2)]}", t)
    t = re.sub(r"\bme and (a|my) (friend|mate|buddy|homie|brother|bro|gf|girlfriend|boyfriend|wife|husband)\b",
               "me and 1 friend", t)
    m = re.search(r"(\d+)\s*(man|men|people|players|of us)|group of (\d+)|me and (\d+)", t)
    if m:
        n = int(next(g for g in m.groups() if g and g.isdigit()))
        if m.group(4):
            n += 1
        prefs["group"] = "solo" if n <= 1 else "duo" if n == 2 else "trio" if n == 3 else "group"
    else:
        for w, g in GROUP_WORDS.items():
            if re.search(rf"\b{w}\b", t):
                prefs["group"] = g
                break
    # budget
    if re.search(r"\b(cheap|budget|low cost|low upkeep|starter|poor|broke)\b", t):
        prefs["budget"] = "cheap"
    if re.search(r"\b(tank(y)?|strong|raid ?proof|expensive|main base|end ?game|hard to raid)\b", t):
        prefs["budget"] = "tanky"
    m = re.search(r"(under|less than|max(imum)?|below|<)\s*(\d+(\.\d+)?)\s*(k)?\s*(stone|stones)?", t)
    if m:
        prefs["max_stone"] = int(float(m.group(3)) * (1000 if m.group(5) else 1))
    if re.search(r"(offline|don'?t play|only play|play \d+ days?|weekend)", t):
        prefs["offline_a_lot"] = True
    # features, with negation
    for feat, pats in FEATURES.items():
        for p in pats:
            if re.search(NEG + rf"[\w\s]{{0,12}}?{p}", t):
                prefs["avoid"].append(feat)
                break
            if re.search(p, t):
                prefs["want"].append(feat)
                break
    return prefs


def describe(p: dict) -> str:
    bits = []
    if p["group"]:
        bits.append(p["group"])
    if p["budget"]:
        bits.append(p["budget"])
    if p["max_stone"]:
        bits.append(f"under {p['max_stone']:,} stone")
    bits += [f"wants {f.replace('_', ' ')}" for f in p["want"]]
    bits += [f"no {f.replace('_', ' ')}" for f in p["avoid"]]
    if p["offline_a_lot"]:
        bits.append("offline a lot")
    return ", ".join(bits) or "no preferences found"
