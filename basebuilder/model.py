"""Base data format, a small builder for writing bases in code, rule checks, costs and build order.

A base is plain JSON so it can live in the shared database:

    {"name", "author", "source", "tags": [...], "notes",
     "pieces": [{"id", "type", "grade", "level", "verts": [[x, z], ...]}      # foundations / floors / stairs
                {"id", "type", "grade", "level", "edge": [[x, z], [x, z]]}],  # walls, doorways ...
     "deployables": [{"id", "type", "level", "pos": [x, z], "on": piece id or null, "rot": deg}],
     "guessed": [piece ids the video didn't show clearly]}

Coordinates are metres on the ground plane (x right, z forward); level 0 is the foundation storey
and each level is one wall height (3 m) higher.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from . import rustdata as R

Vec = tuple[float, float]


def _r(v: float) -> float:
    return round(v, 3) + 0.0


def edge_key(a: Vec, b: Vec, level: int) -> tuple:
    pa, pb = (_r(a[0]), _r(a[1])), (_r(b[0]), _r(b[1]))
    return (level,) + tuple(sorted([pa, pb]))


# ====================================================================== builder
@dataclass
class Shape:
    """A square or triangle footprint, used to place foundations/floors and find wall edges."""
    verts: list[Vec]            # counter-clockwise

    def edges(self) -> list[tuple[Vec, Vec]]:
        n = len(self.verts)
        return [(self.verts[i], self.verts[(i + 1) % n]) for i in range(n)]

    def edge(self, side: int) -> tuple[Vec, Vec]:
        return self.edges()[side % len(self.verts)]

    @property
    def centre(self) -> Vec:
        return (sum(v[0] for v in self.verts) / len(self.verts), sum(v[1] for v in self.verts) / len(self.verts))


def square(i: int, j: int) -> Shape:
    """Grid cell (i, j). Sides: 0 = south (-z), 1 = east (+x), 2 = north (+z), 3 = west (-x)."""
    g, x, z = R.GRID, i * R.GRID, j * R.GRID
    return Shape([(x - g / 2, z - g / 2), (x + g / 2, z - g / 2), (x + g / 2, z + g / 2), (x - g / 2, z + g / 2)])


def triangle_on(shape: Shape, side: int) -> Shape:
    """Triangle attached outward on a side of another shape. Its side 0 is the shared edge,
    side 1 and 2 are the two outer edges (going counter-clockwise)."""
    a, b = shape.edge(side)
    mx, mz = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dz = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(dx, dz)
    nx, nz = dz / ln, -dx / ln                        # outward normal for a CCW polygon
    c = (mx + nx * R.TRI_H, mz + nz * R.TRI_H)
    return Shape([b, a, c])


def square_on(shape: Shape, side: int) -> Shape:
    """Square attached outward on a side of another shape (works on triangles too). Side 0 is shared."""
    a, b = shape.edge(side)
    dx, dz = b[0] - a[0], b[1] - a[1]
    ln = math.hypot(dx, dz)
    nx, nz = dz / ln * R.GRID, -dx / ln * R.GRID
    return Shape([b, a, (a[0] + nx, a[1] + nz), (b[0] + nx, b[1] + nz)])


@dataclass
class Base:
    name: str
    author: str = ""
    source: str = ""
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    pieces: list[dict] = field(default_factory=list)
    deployables: list[dict] = field(default_factory=list)
    guessed: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- adding things
    def _id(self, prefix: str) -> str:
        return f"{prefix}{len(self.pieces) + len(self.deployables) + 1}"

    def footprint(self, btype: str, shape: Shape, level: int, grade: str) -> str:
        pid = self._id("p")
        self.pieces.append({"id": pid, "type": btype, "grade": grade, "level": level,
                            "verts": [[_r(x), _r(z)] for x, z in shape.verts]})
        return pid

    def foundation(self, shape: Shape, grade: str = "stone") -> str:
        return self.footprint("foundation" if len(shape.verts) == 4 else "tri_foundation", shape, 0, grade)

    def floor(self, shape: Shape, level: int, grade: str = "stone") -> str:
        return self.footprint("floor" if len(shape.verts) == 4 else "tri_floor", shape, level, grade)

    def wall(self, shape: Shape, side: int, level: int, btype: str = "wall", grade: str = "stone") -> str:
        a, b = shape.edge(side)
        pid = self._id("p")
        self.pieces.append({"id": pid, "type": btype, "grade": grade, "level": level,
                            "edge": [[_r(a[0]), _r(a[1])], [_r(b[0]), _r(b[1])]]})
        return pid

    def walls_around(self, shapes: list[Shape], level: int, grade: str = "stone",
                     special: dict | None = None) -> list[str]:
        """Walls on every outside edge of a group of shapes (edges not shared by two of them).
        special maps (shape index, side) -> block type, e.g. {(0, 0): "doorway"}."""
        count: dict[tuple, int] = {}
        for s in shapes:
            for a, b in s.edges():
                k = edge_key(a, b, level)
                count[k] = count.get(k, 0) + 1
        ids = []
        for n, s in enumerate(shapes):
            for side, (a, b) in enumerate(s.edges()):
                if count[edge_key(a, b, level)] == 1:
                    ids.append(self.wall(s, side, level, (special or {}).get((n, side), "wall"), grade))
        return ids

    def deploy(self, dtype: str, level: int, pos: Vec, on: str | None = None, rot: float = 0) -> str:
        did = self._id("d")
        self.deployables.append({"id": did, "type": dtype, "level": level, "pos": [_r(pos[0]), _r(pos[1])],
                                 "on": on, "rot": rot})
        return did

    def door(self, doorway_id: str, dtype: str = "sheet_door", lock: bool = True) -> str:
        p = self.piece(doorway_id)
        (ax, az), (bx, bz) = p["edge"]
        rot = math.degrees(math.atan2(bz - az, bx - ax))
        did = self.deploy(dtype, p["level"], ((ax + bx) / 2, (az + bz) / 2), doorway_id, rot)
        if lock:
            self.deploy("code_lock", p["level"], ((ax + bx) / 2, (az + bz) / 2), did, rot)
        return did

    def piece(self, pid: str) -> dict:
        return next(p for p in self.pieces if p["id"] == pid)

    # ---------------------------------------------------------------- save / load
    def to_json(self) -> dict:
        return {"format": 1, "name": self.name, "author": self.author, "source": self.source, "tags": self.tags,
                "notes": self.notes, "pieces": self.pieces, "deployables": self.deployables,
                "guessed": self.guessed}

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_json(), f, indent=1)

    @classmethod
    def load(cls, path: str) -> "Base":
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls(d["name"], d.get("author", ""), d.get("source", ""), d.get("tags", []), d.get("notes", ""),
                   d.get("pieces", []), d.get("deployables", []), d.get("guessed", []))


# ====================================================================== checks
def _edges_of(p: dict) -> list[tuple]:
    v = p["verts"]
    return [edge_key(tuple(v[i]), tuple(v[(i + 1) % len(v)]), p["level"]) for i in range(len(v))]


def check(base: Base) -> list[str]:
    """Rust building-rule problems found in the base (empty list = looks buildable).
    Simplified: real Rust stability is more detailed than this."""
    problems = []
    kind = {p["id"]: R.BLOCKS[p["type"]][2] for p in base.pieces if p["type"] in R.BLOCKS}
    for p in base.pieces:
        if p["type"] not in R.BLOCKS:
            problems.append(f"{p['id']}: unknown piece type '{p['type']}'")
        if p.get("grade") not in R.GRADES:
            problems.append(f"{p['id']}: unknown grade '{p.get('grade')}'")
    # edges that can hold a wall: footprint edges at each level
    holders: dict[tuple, list[str]] = {}
    for p in base.pieces:
        if "verts" in p:
            for k in _edges_of(p):
                holders.setdefault(k, []).append(p["id"])
    walls: dict[tuple, str] = {}
    walls_by_key: dict[tuple, dict] = {}
    for p in base.pieces:
        if "edge" not in p:
            continue
        k = edge_key(tuple(p["edge"][0]), tuple(p["edge"][1]), p["level"])
        if k in walls:
            problems.append(f"{p['id']}: two walls in the same spot (also {walls[k]})")
        walls[k] = p["id"]
        walls_by_key[k] = p
    for k, p in walls_by_key.items():
        below = walls_by_key.get((k[0] - 1,) + k[1:])
        stacked = below is not None and below["type"] in R.SUPPORTS_FLOOR
        if k not in holders and not stacked:
            problems.append(f"{p['id']}: {R.BLOCKS[p['type']][0].lower()} has no foundation, floor or wall under it")
    # foundations only on level 0; floors above need a supporting wall under at least one edge
    for p in base.pieces:
        k = kind.get(p["id"])
        if k == "base" and p["level"] != 0 and not p["type"].startswith("stairs"):
            problems.append(f"{p['id']}: foundations must be on the ground (level 0)")
        if k == "floor":
            if p["level"] == 0:
                problems.append(f"{p['id']}: floors go on top of walls, not on the ground")
                continue
            below = [walls.get((p["level"] - 1,) + e[1:]) for e in _edges_of(p)]
            if not any(w and base.piece(w)["type"] in R.SUPPORTS_FLOOR for w in below):
                # can still hang off a neighbouring floor, but it's weak
                neighbours = [h for e in _edges_of(p) for h in holders.get(e, []) if h != p["id"]]
                if not neighbours:
                    problems.append(f"{p['id']}: floor has nothing holding it up")
    # deployables
    for d in base.deployables:
        need = R.DEPLOYABLES.get(d["type"], (None, None, None))[2]
        if need is None:
            problems.append(f"{d['id']}: unknown deployable '{d['type']}'")
        elif need in ("doorway", "wall_frame", "window"):
            host = next((p for p in base.pieces if p["id"] == d.get("on")), None)
            if not host or host["type"] != need:
                problems.append(f"{d['id']}: {R.DEPLOYABLES[d['type']][0]} must go in a {need.replace('_', ' ')}")
        elif need == "door":
            host = next((x for x in base.deployables if x["id"] == d.get("on")), None)
            if not host or "door" not in host["type"]:
                problems.append(f"{d['id']}: lock must go on a door")
    tcs = [d for d in base.deployables if d["type"] == "tc"]
    if not tcs:
        problems.append("No Tool Cupboard - the base will decay and anyone can build on it")
    return problems


# ====================================================================== costs
def costs(base: Base) -> dict:
    """Total materials (including the twig you place first), per grade, and upkeep per 24 h."""
    build: dict[str, float] = {}
    twig: dict[str, float] = {}
    for p in base.pieces:
        R.add(twig, R.block_cost(p["type"], "twig"))
        if p["grade"] != "twig":
            R.add(build, R.block_cost(p["type"], p["grade"]))
    deploy: dict[str, float] = {}
    for d in base.deployables:
        R.add(deploy, R.DEPLOYABLES[d["type"]][1])
    # upkeep: blocks in build order, the share rising with the number of blocks
    upkeep: dict[str, float] = {}
    for n, p in enumerate(sorted(base.pieces, key=lambda p: (p["level"], R.BLOCKS[p["type"]][2] != "base"))):
        rate = next(r for limit, r in R.UPKEEP_TIERS if n < limit)
        R.add(upkeep, R.block_cost(p["type"], p["grade"]), rate)
    total = R.add(R.add(R.add({}, twig), build), deploy)
    rnd = lambda d: {k: math.ceil(v) for k, v in sorted(d.items())}
    return {"twig": rnd(twig), "upgrades": rnd(build), "deployables": rnd(deploy), "total": rnd(total),
            "upkeep_day": rnd(upkeep), "blocks": len(base.pieces)}


# ====================================================================== build order
def build_steps(base: Base) -> list[dict]:
    """The order to build it in, as steps for the viewer / build-along video.
    Each step: {"text", "show": [ids now visible], "grade": {id: grade shown}, "focus": [ids]}"""
    steps = []
    shown: list[str] = []
    grade: dict[str, str] = {}

    def step(text: str, ids: list[str], new_grade: str | None = None) -> None:
        for i in ids:
            if i not in shown:
                shown.append(i)
            if new_grade:
                grade[i] = new_grade
            elif i in {p["id"] for p in base.pieces}:
                grade.setdefault(i, "twig")
        steps.append({"text": text, "show": list(shown), "grade": dict(grade), "focus": list(ids)})

    by_level: dict[int, list[dict]] = {}
    for p in base.pieces:
        by_level.setdefault(p["level"], []).append(p)
    found = [p for p in by_level.get(0, []) if R.BLOCKS[p["type"]][2] == "base" and not p["type"].startswith("stairs")]
    sq = [p["id"] for p in found if p["type"] == "foundation"]
    tri = [p["id"] for p in found if p["type"] == "tri_foundation"]
    if sq:
        step(f"Place {len(sq)} square foundation{'s' * (len(sq) > 1)} in twig", sq)
    if tri:
        step(f"Add {len(tri)} triangle foundation{'s' * (len(tri) > 1)} in twig", tri)
    tc = [d for d in base.deployables if d["type"] == "tc"]
    if tc:
        step("Place the Tool Cupboard now so nobody can build on your base", [d["id"] for d in tc[:1]])
    for lvl in sorted(by_level):
        walls = [p for p in by_level[lvl] if R.BLOCKS[p["type"]][2] == "wall"]
        floors = [p for p in by_level[lvl] if R.BLOCKS[p["type"]][2] == "floor"]
        stairs = [p for p in by_level[lvl] if p["type"].startswith("stairs")]
        if floors:
            step(f"Floor {lvl + 1}: place {len(floors)} floor piece{'s' * (len(floors) > 1)} in twig",
                 [p["id"] for p in floors])
        if stairs:
            step(f"Floor {lvl + 1}: place the stairs", [p["id"] for p in stairs])
        for t in ("wall", "doorway", "window", "wall_frame", "half_wall", "low_wall"):
            ids = [p["id"] for p in walls if p["type"] == t]
            if ids:
                step(f"Floor {lvl + 1}: place {len(ids)} {R.BLOCKS[t][0].lower()}{'s' * (len(ids) > 1)} in twig", ids)
    # upgrades: outside first (so you're protected sooner), by level
    for lvl in sorted(by_level):
        for g in R.GRADES[1:]:
            ids = [p["id"] for p in by_level[lvl] if p["grade"] == g]
            if ids:
                step(f"Upgrade floor {lvl + 1} to {R.GRADE_NAMES[g].lower()} ({len(ids)} pieces)", ids, g)
    doors = [d for d in base.deployables if d["type"] in R.DEPLOYABLES and R.DEPLOYABLES[d["type"]][2]
             in ("doorway", "wall_frame")]
    for d in doors:
        lock = [x["id"] for x in base.deployables if x.get("on") == d["id"]]
        step(f"Put a {R.DEPLOYABLES[d['type']][0].lower()} on floor {d['level'] + 1}"
             + (" and lock it" if lock else ""), [d["id"]] + lock)
    rest = [d for d in base.deployables if d["id"] not in shown]
    if rest:
        step("Add the rest: " + ", ".join(sorted({R.DEPLOYABLES[d['type']][0].lower() for d in rest})),
             [d["id"] for d in rest])
    return steps
