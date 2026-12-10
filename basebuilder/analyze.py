"""Work out what a base is like: doors to the TC, raid cost, size and features (used for auto tags,
matching preferences and the viewer).

Raid cost looks at the ground floor only (the cheapest way in from outside to the TC room), using
commonly quoted rocket / C4 numbers. It's a guide, not exact: real raids can also come from the roof.
"""
from __future__ import annotations

import heapq

from . import rustdata as R
from .model import Base, edge_key

# explosives needed to break one piece (approximate)
WALL_ROCKETS = {"twig": 0, "wood": 2, "stone": 4, "metal": 8, "hqm": 15}
WALL_C4 = {"twig": 0, "wood": 1, "stone": 2, "metal": 4, "hqm": 8}
DOOR_ROCKETS = {"wood_door": 1, "sheet_door": 2, "double_sheet_door": 3, "garage_door": 3, "armored_door": 4}
DOOR_C4 = {"wood_door": 1, "sheet_door": 1, "double_sheet_door": 2, "garage_door": 2, "armored_door": 2}
SOLID = {"wall", "window", "half_wall"}          # can't walk through (half walls are too tall to jump)
OPENING = {"doorway", "wall_frame"}               # walk-through unless a door is in it
INF = float("inf")


def _point_in(poly: list, x: float, z: float) -> bool:
    inside = False
    for i in range(len(poly)):
        (x1, z1), (x2, z2) = poly[i], poly[(i + 1) % len(poly)]
        if (z1 > z) != (z2 > z) and x < (x2 - x1) * (z - z1) / (z2 - z1) + x1:
            inside = not inside
    return inside


def cell_of(base: Base, level: int, x: float, z: float) -> str | None:
    for p in base.pieces:
        if p["level"] == level and "verts" in p and not p["type"].startswith("stairs") and _point_in(p["verts"], x, z):
            return p["id"]
    return None


def _barriers(base: Base) -> dict[tuple, dict]:
    """Edge key -> {"wall": piece, "door": deployable or None}."""
    doors = {d["on"]: d for d in base.deployables if d["type"] in DOOR_ROCKETS}
    out = {}
    for p in base.pieces:
        if "edge" in p:
            k = edge_key(tuple(p["edge"][0]), tuple(p["edge"][1]), p["level"])
            out[k] = {"wall": p, "door": doors.get(p["id"])}
    return out


def _cost(b: dict | None, table: str) -> tuple[float, int]:
    """(explosives to get through this edge, doors you'd open walking through it)."""
    if b is None:
        return 0, 0
    w, d = b["wall"], b["door"]
    wall_x = (WALL_ROCKETS if table == "rockets" else WALL_C4)[w["grade"]]
    if w["type"] in OPENING:
        if d is None:
            return 0, 0
        door_x = (DOOR_ROCKETS if table == "rockets" else DOOR_C4)[d["type"]]
        return min(door_x, wall_x), 1
    if w["type"] in SOLID:
        return wall_x, INF
    return 0, 0                                     # low wall: jump over it


def _graph(base: Base, level: int = 0):
    cells = [p for p in base.pieces if p["level"] == level and "verts" in p and not p["type"].startswith("stairs")]
    by_edge: dict[tuple, list[str]] = {}
    for c in cells:
        v = c["verts"]
        for i in range(len(v)):
            by_edge.setdefault(edge_key(tuple(v[i]), tuple(v[(i + 1) % len(v)]), level), []).append(c["id"])
    return cells, by_edge


def _shortest(base: Base, target: str, weight) -> float:
    """Cheapest way from outside to the target cell on the ground floor."""
    _, by_edge = _graph(base)
    bars = _barriers(base)
    adj: dict[str, list] = {"outside": []}
    for k, cs in by_edge.items():
        w = weight(bars.get(k))
        if w == INF:
            continue
        pair = cs if len(cs) == 2 else (cs[0], "outside")
        for a, b in (pair, pair[::-1]):
            adj.setdefault(a, []).append((b, w))
    dist = {"outside": 0.0}
    q = [(0.0, "outside")]
    while q:
        d, n = heapq.heappop(q)
        if n == target:
            return d
        if d > dist.get(n, INF):
            continue
        for m, w in adj.get(n, []):
            if d + w < dist.get(m, INF):
                dist[m] = d + w
                heapq.heappush(q, (d + w, m))
    return INF


def analyze(base: Base) -> dict:
    tc = next((d for d in base.deployables if d["type"] == "tc"), None)
    tc_cell = cell_of(base, 0, *tc["pos"]) if tc and tc["level"] == 0 else None
    res: dict = {}
    if tc_cell:
        doors = _shortest(base, tc_cell, lambda b: _cost(b, "rockets")[1])
        res["doors_to_tc"] = None if doors == INF else int(doors)
        res["raid_rockets"] = int(_shortest(base, tc_cell, lambda b: _cost(b, "rockets")[0]))
        res["raid_c4"] = int(_shortest(base, tc_cell, lambda b: _cost(b, "c4")[0]))
    else:
        res["doors_to_tc"] = res["raid_rockets"] = res["raid_c4"] = None

    cells, by_edge = _graph(base)
    area = sum(1 if c["type"] == "foundation" else 0.5 for c in cells)
    levels = max((p["level"] for p in base.pieces if "edge" in p), default=0) + 1
    top = max((p["level"] for p in base.pieces if "edge" in p), default=0)
    occupied = {cell_of(base, d["level"], *d["pos"]) for d in base.deployables if d["level"] == 0}
    perimeter = {cs[0] for cs in by_edge.values() if len(cs) == 1}
    empty_ring = [c for c in perimeter if c not in occupied]
    feats = {
        "airlock": (res["doors_to_tc"] or 0) >= 2,
        "tc_room": (res["doors_to_tc"] or 0) >= 3,
        "shooting_floor": sum(1 for p in base.pieces if p["level"] == top and p["type"] in ("half_wall", "low_wall", "window")) >= 2,
        "honeycomb": bool(tc_cell) and tc_cell not in perimeter and len(empty_ring) >= 4,
        "garage_door": any(d["type"] == "garage_door" for d in base.deployables),
        "armored_door": any(d["type"] == "armored_door" for d in base.deployables),
        "triangles": any(p["type"] in ("tri_foundation",) for p in base.pieces),
        "bunker": "bunker" in base.tags,
    }
    living = area - sum(1 if c["type"] == "foundation" else 0.5 for c in cells if c["id"] in empty_ring)
    group = "solo" if living <= 1.5 else "duo" if living <= 5 else "trio" if living <= 10 else "group"
    res.update({"area": area, "storeys": levels, "features": feats, "group": group})
    return res


def auto_tags(base: Base, info: dict | None = None) -> list[str]:
    info = info or analyze(base)
    tags = [info["group"], f"{info['storeys']}-storey"]
    tags += [k.replace("_", "-") for k, v in info["features"].items() if v and k != "triangles"]
    return tags


GROUP_ORDER = ["solo", "duo", "trio", "group"]
__all__ = ["analyze", "auto_tags", "cell_of", "GROUP_ORDER", "R"]
