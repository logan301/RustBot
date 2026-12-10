"""Pick bases from the database that fit a player's preferences, adapt them, and make 2-3 options.

    python -m basebuilder.recommend "duo, cheap, want a shooting floor"

Each option is saved as a base file plus a viewer page in basebuilder/out/.
"""
from __future__ import annotations

import copy
import glob
import os
import re
import sys

from . import rustdata as R
from .analyze import GROUP_ORDER, analyze, cell_of
from .model import Base, costs, edge_key
from .prefs import describe, parse

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "bases")
OUT = os.path.join(HERE, "out")
ADAPTABLE = {"shooting_floor"}            # features the bot can add to a base itself
REMOVABLE = {"shooting_floor"}            # features the bot can take off a base


def load_db() -> list[Base]:
    return [Base.load(p) for p in sorted(glob.glob(os.path.join(DB, "*.json")))]


# ====================================================================== adapting
def _footprint_edges(base: Base, level: int) -> dict[tuple, int]:
    count: dict[tuple, int] = {}
    for p in base.pieces:
        if p["level"] == level and "verts" in p and not p["type"].startswith("stairs"):
            v = p["verts"]
            for i in range(len(v)):
                k = edge_key(tuple(v[i]), tuple(v[(i + 1) % len(v)]), level)
                count[k] = count.get(k, 0) + 1
    return count


def add_shooting_floor(base: Base) -> str | None:
    """Half walls around the outside of the highest floor that has no walls on it yet."""
    floors = [p["level"] for p in base.pieces if "verts" in p and p["level"] > 0]
    if not floors:
        return None
    top = max(floors)
    walls = {edge_key(tuple(p["edge"][0]), tuple(p["edge"][1]), p["level"]) for p in base.pieces if "edge" in p}
    added = 0
    for k, n in _footprint_edges(base, top).items():
        if n == 1 and k not in walls:
            (ax, az), (bx, bz) = k[1], k[2]
            base.pieces.append({"id": f"p{len(base.pieces) + len(base.deployables) + 1}", "type": "half_wall",
                                "grade": "stone", "level": top, "edge": [[ax, az], [bx, bz]]})
            added += 1
    return f"added {added} half walls on the roof to shoot from" if added else None


def remove_shooting_floor(base: Base) -> str | None:
    top = max((p["level"] for p in base.pieces if "edge" in p), default=0)
    gone = [p for p in base.pieces if p["level"] == top and p["type"] in ("half_wall", "low_wall")]
    base.pieces = [p for p in base.pieces if p not in gone]
    return f"removed the shooting floor ({len(gone)} half walls)" if gone else None


def _wall_roles(base: Base) -> dict[str, str]:
    """piece id -> 'outside' / 'tc' / 'inside' for walls."""
    tc = next((d for d in base.deployables if d["type"] == "tc"), None)
    tc_cell = cell_of(base, tc["level"], *tc["pos"]) if tc else None
    tc_edges = set()
    if tc_cell:
        v = next(p for p in base.pieces if p["id"] == tc_cell)["verts"]
        tc_edges = {edge_key(tuple(v[i]), tuple(v[(i + 1) % len(v)]), tc["level"]) for i in range(len(v))}
    roles = {}
    counts = {lvl: _footprint_edges(base, lvl) for lvl in {p["level"] for p in base.pieces}}
    for p in base.pieces:
        if "edge" not in p:
            continue
        k = edge_key(tuple(p["edge"][0]), tuple(p["edge"][1]), p["level"])
        below = counts.get(p["level"], {}).get(k, 0)
        roles[p["id"]] = "tc" if k in tc_edges else "outside" if below <= 1 else "inside"
    return roles


VARIANTS = {
    # name: (outside walls grade, TC-room walls grade, door type for TC-room doors, other doors, blurb)
    "cheap": ("stone", "stone", "sheet_door", "sheet_door", "all stone with sheet metal doors"),
    "balanced": ("metal", "metal", "armored_door", "sheet_door",
                 "sheet metal outside and around the TC, armored door on the TC room"),
    "tanky": ("metal", "hqm", "armored_door", "armored_door",
              "sheet metal outside, armoured around the TC, armored doors everywhere"),
}


def make_variant(base: Base, variant: str) -> tuple[Base, list[str]]:
    b = copy.deepcopy(base)
    out_g, tc_g, tc_door, door, blurb = VARIANTS[variant]
    roles = _wall_roles(b)
    for p in b.pieces:
        if p["id"] in roles:
            role = roles[p["id"]]
            p["grade"] = tc_g if role == "tc" else out_g if role == "outside" else "stone"
        elif p["type"] in ("foundation", "tri_foundation") and variant != "cheap":
            p["grade"] = out_g
        else:
            p["grade"] = "stone"
    for d in b.deployables:
        if d["type"] in ("sheet_door", "armored_door", "wood_door"):
            d["type"] = tc_door if roles.get(d.get("on")) == "tc" else door
    return b, [blurb]


# ====================================================================== scoring
def score(info: dict, cost: dict, prefs: dict, tags: list[str] = ()) -> tuple[float, list[str]]:
    s, why = 0.0, []
    if "unverified" in tags:
        s -= 1.5                      # read from a video and not checked by a person yet
    if prefs["group"]:
        diff = abs(GROUP_ORDER.index(info["group"]) - GROUP_ORDER.index(prefs["group"]))
        s -= 2 * diff
        if diff == 0:
            why.append(f"sized for a {prefs['group']}")
    for f in prefs["want"]:
        if info["features"].get(f):
            s += 3
            why.append(f"has {f.replace('_', ' ')}")
        elif f in ADAPTABLE:
            s += 1
        else:
            s -= 3
    for f in prefs["avoid"]:
        if info["features"].get(f):
            s -= 1 if f in REMOVABLE else 4
    stone = cost["total"].get("stones", 0)
    if prefs["budget"] == "cheap" or prefs["offline_a_lot"]:
        s -= stone / 6000
    if prefs["budget"] == "tanky":
        s += (info["raid_rockets"] or 0) / 3
    if prefs["max_stone"] and stone > prefs["max_stone"]:
        s -= 5
    return s, why


def recommend(text: str, save: bool = True) -> dict:
    prefs = parse(text)
    ranked = []
    for b in load_db():
        info, c = analyze(b), costs(b)
        sc, why = score(info, c, prefs, b.tags)
        ranked.append((sc, b, why))
    ranked.sort(key=lambda r: -r[0])
    if prefs["budget"] == "tanky":
        plan = [(0, "balanced"), (0, "tanky"), (1, "tanky")]
    elif prefs["budget"] == "cheap" or prefs["offline_a_lot"]:
        plan = [(0, "cheap"), (0, "balanced"), (1, "cheap")]
    else:
        plan = [(0, "cheap"), (0, "balanced"), (1, "balanced")]
    options = []
    for idx, variant in plan:
        if idx >= len(ranked):
            continue
        sc, src, why = ranked[idx]
        b, changes = make_variant(src, variant)
        if "shooting_floor" in prefs["want"] and not analyze(b)["features"]["shooting_floor"]:
            note = add_shooting_floor(b)
            if note:
                changes.append(note)
        if "shooting_floor" in prefs["avoid"] and analyze(b)["features"]["shooting_floor"]:
            note = remove_shooting_floor(b)
            if note:
                changes.append(note)
        missing = [f for f in prefs["want"] if not analyze(b)["features"].get(f)]
        info, c = analyze(b), costs(b)
        title = f"{variant.capitalize()}: {src.name}"
        b.name, b.notes = title, src.notes
        b.tags = sorted(set(src.tags))
        tips = []
        if info["raid_rockets"] is not None and info["raid_rockets"] <= 4:
            tips.append("The TC room touches an outside wall - raiders only need to break one wall. "
                        "Honeycomb around it makes it much harder.")
        if "unverified" in src.tags:
            tips.append(f"Read from a video by {src.author or 'a creator'} and not checked yet - compare with "
                        f"the video before building: {src.source}")
        if missing:
            tips.append("Can't add yet: " + ", ".join(m.replace("_", " ") for m in missing))
        if prefs["max_stone"] and c["total"].get("stones", 0) > prefs["max_stone"]:
            tips.append(f"Over your stone budget ({c['total'].get('stones', 0):,} stone).")
        opt = {"title": title, "variant": variant, "based_on": src.name, "credit": src.author, "source": src.source,
               "why": why, "changes": changes, "tips": tips, "info": info, "costs": c, "base": b}
        if save:
            os.makedirs(OUT, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
            path = os.path.join(OUT, slug + ".json")
            b.save(path)
            from .viewer import write
            opt["file"], opt["viewer"] = path, write(path)
        options.append(opt)
    return {"prefs": prefs, "understood": describe(prefs), "options": options}


def summary(res: dict) -> str:
    lines = [f"Understood: {res['understood']}", ""]
    for n, o in enumerate(res["options"], 1):
        c, i = o["costs"], o["info"]
        res_ = ", ".join(f"{v:,} {R.RESOURCE_NAMES.get(k, k)}" for k, v in c["total"].items()
                         if k in ("stones", "metal_fragments", "hqm", "wood"))
        lines += [f"{n}. {o['title']}",
                  f"   {'; '.join(o['changes'])}",
                  f"   cost: {res_}",
                  "   upkeep/day: " + ", ".join(f"{v:,} {R.RESOURCE_NAMES.get(k, k)}" for k, v in c['upkeep_day'].items()),
                  f"   {i['doors_to_tc']} doors to TC; raid from outside ~{i['raid_rockets']} rockets / {i['raid_c4']} C4",
                  ]
        if o["why"]:
            lines.append("   why: " + ", ".join(o["why"]))
        lines += [f"   tip: {t}" for t in o["tips"]]
        if o.get("viewer"):
            lines.append(f"   viewer: {o['viewer']}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary(recommend(" ".join(sys.argv[1:]) or "duo")))
