"""Design brand-new bases for a player's preferences, using the database for inspiration.

How it works:
  1. Look at the database bases for this group size and learn their style: how often they use
     honeycomb, which airlock, how many floors, a roof to shoot from, bunkers, open cores...
  2. Build many new candidate bases from proven parts (core size, honeycomb ring, triangle or square
     airlock, TC room in the middle, stairs, roof hatch, shooting floor) in every combination.
  3. Check each one against the building rules and work out cost, upkeep and raid cost.
  4. Score them on the player's wishes plus how well they match the style of the database bases, and
     return the best 3 that are clearly different from each other.

    python -m basebuilder.generator "duo, cheap, want a shooting floor"
"""
from __future__ import annotations

import itertools
import os
import re
import sys

from . import rustdata as R
from .analyze import GROUP_ORDER, analyze
from .model import Base, check, costs, edge_key, square, triangle_on
from .prefs import describe, parse
from .recommend import OUT, load_db, make_variant

PLAYERS = {"solo": 1, "duo": 2, "trio": 3, "group": 5}
CORES = {"solo": [(1, 1), (2, 1)], "duo": [(2, 1), (2, 2)], "trio": [(2, 2), (3, 2)], "group": [(3, 2), (3, 3), (4, 3)]}
SIDES = ("S", "E", "N", "W")


# ====================================================================== learning the database's style
def inspiration(group: str) -> dict:
    """Style stats from database bases for this group size (and the sizes next to it)."""
    gi = GROUP_ORDER.index(group)
    picked = []
    for b in load_db():
        a = analyze(b)
        dist = abs(GROUP_ORDER.index(a["group"]) - gi)
        if dist <= 1:
            weight = (2 if dist == 0 else 1) * (0.6 if "unverified" in b.tags else 1)
            picked.append((b, a, weight))
    total = sum(w for _, _, w in picked) or 1

    def freq(test) -> float:
        return sum(w for b, a, w in picked if test(b, a)) / total
    storeys = sorted(picked, key=lambda x: -x[2])
    return {
        "bases": picked,
        "honeycomb": freq(lambda b, a: a["features"]["honeycomb"] or "honeycomb" in b.tags),
        "airlock": freq(lambda b, a: a["features"]["airlock"]),
        "tri_airlock": freq(lambda b, a: a["features"]["triangles"]),
        "shooting_floor": freq(lambda b, a: a["features"]["shooting_floor"] or "peeks" in b.tags),
        "storeys": round(sum(a["storeys"] * w for _, a, w in picked) / total) if picked else 2,
        "unbuildable": {t: freq(lambda b, a, t=t: t in b.tags)
                        for t in ("bunker", "open-core", "shield-wall", "external-tc", "wide-gap", "floorstack")},
        "count": len(picked),
        "top": [b.name for b, _, _ in storeys[:5]],
    }


# ====================================================================== building one design
class _Edges:
    """Wall plan for one level: edge -> (type, a, b). Later writes win."""

    def __init__(self, level: int):
        self.level, self.e = level, {}

    def set(self, shape, side: int, typ: str) -> None:
        a, b = shape.edge(side)
        self.e[edge_key(a, b, self.level)] = (typ, a, b)

    def set_ab(self, a, b, typ: str) -> None:
        self.e[edge_key(a, b, self.level)] = (typ, a, b)


def build(group: str, core: tuple[int, int], honeycomb: bool, airlock: str, storeys: int, roof_peek: bool,
          name: str = "") -> Base:
    cw, cd = core
    ring = 1 if honeycomb else 0
    W, D = cw + 2 * ring, cd + 2 * ring
    cells = {(i, j): square(i, j) for i in range(W) for j in range(D)}
    core_cells = [(i, j) for i in range(ring, ring + cw) for j in range(ring, ring + cd)]
    ex = ring + (cw - 1) // 2                                    # entrance column (front = south)
    front = (ex, 0)
    core_front = (ex, ring)
    # TC in the core cell furthest from the entrance; stairs in the core cell next to the entrance
    tc = max(core_cells, key=lambda c: (c[1] - ring) * 3 + abs(c[0] - ex) * 2 + c[0] * 0.1)
    stairs = None
    if storeys > 1 or roof_peek:
        options = [c for c in core_cells if c != tc] or [c for c in cells if c not in core_cells]
        stairs = min(options, key=lambda c: (abs(c[0] - ex) + c[1], c[0])) if options else None
        if stairs == core_front and len(options) > 1 and not honeycomb:
            stairs = min([c for c in options if c != core_front], key=lambda c: (abs(c[0] - ex) + c[1], c[0]))
    if stairs is None and (storeys > 1 or roof_peek):
        return None                                   # no room for stairs: this combination can't exist

    b = Base(name or "New base", author="RustBot designer")
    shapes = list(cells.values())
    # airlock shape (ground floor only)
    if airlock == "triangle":
        air = triangle_on(cells[front], 0)
    elif airlock == "square":
        air = square(front[0], -1)
    else:
        air = None
    floor_ids = {}
    tc_room = len(core_cells) >= 3
    doorways: list[tuple[int, tuple]] = []           # (level, edge key) that get a door

    for lvl in range(storeys):
        E = _Edges(lvl)
        level_shapes = shapes + ([air] if air is not None and lvl == 0 else [])
        if lvl == 0:
            for c, s in cells.items():
                floor_ids[(0, c)] = b.foundation(s)
            if air is not None:
                floor_ids[(0, "air")] = b.foundation(air)
        else:
            for c, s in cells.items():
                if c != stairs:
                    floor_ids[(lvl, c)] = b.floor(s, lvl)
            if lvl == 1 and air is not None:
                b.floor(air, 1)                                  # airlock ceiling
        # outside walls
        count: dict[tuple, int] = {}
        for s in level_shapes:
            for a, c in s.edges():
                count[edge_key(a, c, lvl)] = count.get(edge_key(a, c, lvl), 0) + 1
        for s in level_shapes:
            for a, c in s.edges():
                if count[edge_key(a, c, lvl)] == 1:
                    E.set_ab(a, c, "wall")
        # honeycomb: wall between ring and core
        if honeycomb:
            core_set = set(core_cells)
            for c in core_cells:
                for side, (di, dj) in enumerate(((0, -1), (1, 0), (0, 1), (-1, 0))):
                    if (c[0] + di, c[1] + dj) not in core_set:
                        E.set(cells[c], side, "wall")
        # TC room inside the core
        if tc_room:
            core_set = set(core_cells)
            inner = [(side, (tc[0] + di, tc[1] + dj)) for side, (di, dj) in enumerate(((0, -1), (1, 0), (0, 1), (-1, 0)))
                     if (tc[0] + di, tc[1] + dj) in core_set]
            for side, nb in inner:
                E.set(cells[tc], side, "wall")
            if lvl == 0 and inner:
                side, _ = min(inner, key=lambda x: (x[1] == stairs, x[0] != 0))   # prefer the front side
                E.set(cells[tc], side, "doorway")
                a, c = cells[tc].edge(side)
                doorways.append((0, edge_key(a, c, 0)))
        if lvl == 0:
            # way in: outside -> airlock -> (ring) -> core
            if air is not None:
                out_side = 1 if airlock == "triangle" else 0
                E.set(air, out_side, "doorway")
                a, c = air.edge(out_side)
                doorways.append((0, edge_key(a, c, 0)))
            E.set(cells[front], 0, "doorway")
            a, c = cells[front].edge(0)
            doorways.append((0, edge_key(a, c, 0)))
            if honeycomb:
                E.set(cells[core_front], 0, "doorway")
                a, c = cells[core_front].edge(0)
                doorways.append((0, edge_key(a, c, 0)))
        for k, (typ, a, c) in E.e.items():
            _put(b, a, c, lvl, typ)
        if stairs is not None and (lvl < storeys - 1 or roof_peek):
            b.footprint("stairs_u", cells[stairs], lvl, "stone")

    # roof: floors over everything (except the hatch), half walls to shoot from
    top = storeys
    for c, s in cells.items():
        if not (roof_peek and c == stairs):
            b.floor(s, top)
    if roof_peek:
        hatch = cells[stairs]
        E = _Edges(top)
        for side in range(4):
            E.set(hatch, side, "wall")
        inward = 2 if stairs[1] < D - 1 else 0
        E.set(hatch, inward, "doorway")
        a, c = hatch.edge(inward)
        doorways.append((top, edge_key(a, c, top)))
        count = {}
        for s in shapes:
            for a, c in s.edges():
                count[edge_key(a, c, top)] = count.get(edge_key(a, c, top), 0) + 1
        for s in shapes:
            for a, c in s.edges():
                k = edge_key(a, c, top)
                if count[k] == 1 and k not in E.e:
                    E.set_ab(a, c, "half_wall")
        for k, (typ, a, c) in E.e.items():
            _put(b, a, c, top, typ)
        b.floor(hatch, top + 1)

    # doors on every doorway we planned
    by_key = {edge_key(tuple(p["edge"][0]), tuple(p["edge"][1]), p["level"]): p["id"] for p in b.pieces if "edge" in p}
    for lvl, k in doorways:
        pid = by_key.get(k)
        if pid and b.piece(pid)["type"] == "doorway":
            b.door(pid, "sheet_door")

    # furniture: TC room gets the TC and loot, the rest of the core gets beds, crafting and furnaces
    players = PLAYERS[group]
    x, z = cells[tc].centre
    b.deploy("tc", 0, (x + 0.7, z + 0.7), floor_ids[(0, tc)], 180)
    b.deploy("large_box", 0, (x - 0.7, z + 0.8), floor_ids[(0, tc)])
    b.deploy("large_box", 0, (x + 0.8, z - 0.6), floor_ids[(0, tc)], 90)
    free = [c for c in core_cells if c not in (tc, stairs)]
    spots = [(lvl, c) for lvl in range(storeys) for c in free] or [(0, tc)]
    items = ["workbench1", "furnace"] + ["bed"] * players + ["large_box"] * max(0, players - 1) + ["furnace"] * (players // 2)
    used: dict = {}
    offsets = [(-0.7, 0.7), (0.7, -0.7), (-0.7, -0.7), (0.7, 0.7)]
    for n, item in enumerate(items):
        lvl, c = spots[n % len(spots)]
        k = used.get((lvl, c), 0)
        if k >= len(offsets):
            continue
        used[(lvl, c)] = k + 1
        ox, oz = offsets[k]
        x, z = cells[c].centre
        b.deploy(item, lvl, (x + ox, z + oz), floor_ids.get((lvl, c)), 90 if item == "bed" else 0)
    return b


def _put(b: Base, a, c, level: int, typ: str) -> str:
    pid = f"p{len(b.pieces) + len(b.deployables) + 1}"
    b.pieces.append({"id": pid, "type": typ, "grade": "stone", "level": level,
                     "edge": [[round(a[0], 3), round(a[1], 3)], [round(c[0], 3), round(c[1], 3)]]})
    return pid


# ====================================================================== choosing designs
def _name(group: str, core, honeycomb: bool, airlock: str, storeys: int, roof: bool, variant: str) -> str:
    bits = [f"{core[0]}x{core[1]}"]
    if honeycomb:
        bits.append("honeycomb")
    if airlock != "none":
        bits.append(f"{airlock} airlock")
    bits.append(f"{storeys} floor{'s' * (storeys > 1)}")
    if roof:
        bits.append("shooting roof")
    return f"{variant.capitalize()} {group} {' · '.join(bits)}"


def design(text: str, save: bool = True, count: int = 3) -> dict:
    prefs = parse(text)
    group = prefs["group"] or "duo"
    style = inspiration(group)
    want, avoid = set(prefs["want"]), set(prefs["avoid"])
    cands = []
    for core, honey, air, storeys, roof, variant in itertools.product(
            CORES[group], (False, True), ("triangle", "square", "none"), (1, 2, 3), (False, True),
            ("cheap", "balanced", "tanky")):
        if "honeycomb" in avoid and honey or "honeycomb" in want and not honey:
            continue
        if "shooting_floor" in avoid and roof or "shooting_floor" in want and not roof:
            continue
        if "airlock" in want and air == "none":
            continue
        if air == "none" and group != "solo":
            continue                                  # every real base past solo-day-one has an airlock
        if storeys == 3 and group == "solo" or storeys == 1 and group == "group":
            continue
        cands.append((core, honey, air, storeys, roof, variant))

    scored = []
    for core, honey, air, storeys, roof, variant in cands:
        raw = build(group, core, honey, air, storeys, roof)
        if raw is None:
            continue
        base, _ = make_variant(raw, variant)
        if check(base):
            continue
        a, c = analyze(base), costs(base)
        stone = c["total"].get("stones", 0) + c["total"].get("metal_fragments", 0) * 1.5 + c["total"].get("hqm", 0) * 40
        rockets = a["raid_rockets"] or 0
        s = 0.0
        why = []
        # player's wishes
        if prefs["budget"] == "cheap":
            s -= stone / 4000 + {"cheap": 0, "balanced": 3, "tanky": 8}[variant]
        elif prefs["budget"] == "tanky":
            s += rockets / 2 - {"cheap": 6, "balanced": 2, "tanky": 0}[variant]
        else:
            s += rockets / 4 - stone / 12000
        if prefs["max_stone"] and c["total"].get("stones", 0) > prefs["max_stone"]:
            s -= 8
        if prefs["offline_a_lot"]:
            s -= sum(c["upkeep_day"].values()) / 600
        s += rockets / max(stone, 1) * 3000          # value for money
        # the database's style
        s += 2 * (style["honeycomb"] if honey else 1 - style["honeycomb"])
        s += 1.5 * (style["tri_airlock"] if air == "triangle" else 1 - style["tri_airlock"]) if air != "none" else 0
        s += 1.5 * (style["shooting_floor"] if roof else 1 - style["shooting_floor"])
        s -= abs(storeys - style["storeys"]) * 1.0
        s -= 0.5 * abs(core[0] * core[1] - CORES[group][-1][0] * CORES[group][-1][1]) / 4
        scored.append((s, (core, honey, air, storeys, roof, variant), base, a, c, why))
    scored.sort(key=lambda x: -x[0])

    # 3 clearly different options: no budget given -> one cheap, one balanced, one tanky
    wanted = {"cheap": ["cheap", "cheap", "balanced"], "tanky": ["tanky", "tanky", "balanced"]}.get(
        prefs["budget"], ["cheap", "balanced", "tanky"])
    picks, seen = [], set()
    for v in wanted[:count]:
        for s, params, base, a, c, why in scored:
            shape_key = params[:5]
            if params[5] != v or shape_key in seen:
                continue
            seen.add(shape_key)
            picks.append((s, params, base, a, c))
            break

    options = []
    for s, (core, honey, air, storeys, roof, variant), base, a, c in picks:
        base.name = _name(group, core, honey, air, storeys, roof, variant)
        base.tags = sorted({group, variant, "rustbot-design"} | {k.replace("_", "-") for k, v in a["features"].items() if v and k != "triangles"})
        base.notes = _explain(group, core, honey, air, storeys, roof, variant, a, style)
        opt = {"title": base.name, "variant": variant, "base": base, "info": a, "costs": c,
               "inspired": _inspired_by(style, honey, air, roof, storeys),
               "missing": _cant_draw(prefs, style), "changes": [base.notes]}
        if save:
            os.makedirs(OUT, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "_", base.name.lower()).strip("_")
            path = os.path.join(OUT, "design_" + slug + ".json")
            base.save(path)
            from .viewer import write
            opt["file"], opt["viewer"] = path, write(path)
        options.append(opt)
    return {"prefs": prefs, "understood": describe(prefs) if prefs["group"] else describe(prefs) + " (assumed duo)",
            "style": style, "options": options, "tried": len(cands), "valid": len(scored)}


def _explain(group, core, honey, air, storeys, roof, variant, a, style) -> str:
    parts = [f"A {core[0]}x{core[1]} core for a {group}"]
    if honey:
        parts.append("wrapped in a ring of honeycomb so raiders hit empty rooms first")
    if air != "none":
        parts.append(f"a {air} airlock so the door is never open to the outside")
    if a["features"]["tc_room"]:
        parts.append("the TC in its own room at the back")
    parts.append(f"{storeys} floor{'s' * (storeys > 1)}")
    if roof:
        parts.append("a roof hatch and half walls to shoot from")
    grade = {"cheap": "all stone", "balanced": "sheet metal outside and around the TC",
             "tanky": "sheet metal outside and armoured around the TC"}[variant]
    return ", ".join(parts) + f". Built in {grade}."


def _inspired_by(style: dict, honey: bool, air: str, roof: bool, storeys: int) -> list[str]:
    """Database bases that share this design's main ideas (for credit)."""
    out = []
    for b, a, w in sorted(style["bases"], key=lambda x: -x[2]):
        shared = []
        if honey and (a["features"]["honeycomb"] or "honeycomb" in b.tags):
            shared.append("honeycomb")
        if air == "triangle" and a["features"]["triangles"]:
            shared.append("triangle airlock")
        if roof and a["features"]["shooting_floor"]:
            shared.append("shooting roof")
        if a["storeys"] == storeys:
            shared.append(f"{storeys} floors")
        if len(shared) >= 2:
            by = f" by {b.author}" if b.author and b.author not in ("RustBot", "RustBot designer") else ""
            out.append(f"{b.name}{by} ({', '.join(shared)})")
    return out[:3]


def _cant_draw(prefs: dict, style: dict) -> list[str]:
    notes = []
    if "bunker" in prefs["want"]:
        notes.append("Bunkers can't be designed yet - add one by hand where the TC room is.")
    pop = [f"{t.replace('-', ' ')} ({round(f * 100)}%)" for t, f in style["unbuildable"].items() if f >= 0.3]
    if pop:
        notes.append("Popular in the database but not designed yet: " + ", ".join(pop))
    return notes


def summary(res: dict) -> str:
    st = res["style"]
    lines = [f"Understood: {res['understood']}",
             f"Learned from {st['count']} database base(s): honeycomb {st['honeycomb']:.0%}, airlock {st['airlock']:.0%}, "
             f"shooting roof {st['shooting_floor']:.0%}, usually {st['storeys']} floor(s)",
             f"Tried {res['tried']} designs, {res['valid']} passed the building rules.", ""]
    for n, o in enumerate(res["options"], 1):
        c, i = o["costs"], o["info"]
        lines += [f"{n}. {o['title']}", f"   {o['changes'][0]}",
                  "   cost: " + ", ".join(f"{v:,} {R.RESOURCE_NAMES.get(k, k)}" for k, v in c["total"].items()
                                          if k in ("stones", "metal_fragments", "hqm", "wood")),
                  "   upkeep/day: " + ", ".join(f"{v:,} {R.RESOURCE_NAMES.get(k, k)}" for k, v in c["upkeep_day"].items()),
                  f"   {i['doors_to_tc']} doors to TC; raid from outside ~{i['raid_rockets']} rockets / {i['raid_c4']} C4"]
        if o["inspired"]:
            lines.append("   inspired by: " + "; ".join(o["inspired"]))
        lines += [f"   note: {m}" for m in o["missing"]]
        if o.get("viewer"):
            lines.append(f"   viewer: {o['viewer']}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary(design(" ".join(sys.argv[1:]) or "duo")))
