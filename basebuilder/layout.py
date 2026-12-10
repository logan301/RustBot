"""A simple grid "layout" format the AI fills in from a video, and the converter to a real Base.

Grid: square cells [i, j]. Stand outside looking at the FRONT of the base (main door): i increases to
the right, j increases away from you. Sides of a square: S (front), N (back), W (left), E (right).
Triangles hang off a square's side: {"id": "t1", "on": [i, j], "side": "S"}. A triangle's two outer
edges are "L" and "R" as seen from inside the square looking out through the triangle.
"""
from __future__ import annotations

from .model import Base, Shape, edge_key, square, triangle_on

SIDE = {"S": 0, "E": 1, "N": 2, "W": 3}
TRI_SIDE = {"R": 1, "L": 2, "IN": 0}
WALL_TYPES = {"wall", "doorway", "window", "wall_frame", "half_wall", "low_wall"}
DOOR_HOST = {"garage_door": "wall_frame"}

SCHEMA = """{
 "name": "short name of the base",
 "summary": "2-3 sentences: layout, where the TC is, how you get in",
 "group": "solo|duo|trio|group",
 "levels": [
  {"level": 0,                                   // 0 = ground floor (foundations), 1 = first floor ...
   "squares": [[0,0],[1,0],[0,1],[1,1]],         // cells with a foundation (level 0) or floor (level 1+)
   "triangles": [{"id":"t1","on":[0,0],"side":"S"}],
   "open": [],                                   // level 1+: cells inside the walls with NO floor (stair holes)
   "stairs": [[1,0]],                            // cells with U/L stairs going up from this level
   "grade": "stone",                             // twig|wood|stone|metal|hqm for this level
   "outer_walls": "wall",                        // what's on every outside edge unless listed in edges:
                                                 //   wall|half_wall|low_wall|none
   "edges": [                                    // inside walls, and outside edges that differ from outer_walls
     {"cell":[0,0],"side":"S","type":"doorway"},
     {"tri":"t1","side":"R","type":"doorway"},
     {"cell":[1,1],"side":"W","type":"wall","grade":"metal"}
   ]}
 ],
 "doors": [{"level":0,"cell":[0,0],"side":"S","type":"sheet_door"}],   // wood_door|sheet_door|armored_door|garage_door|double_sheet_door
 "deployables": [{"type":"tc","level":0,"cell":[1,1]}],              // tc|large_box|small_box|furnace|workbench1|bed|sleeping_bag
 "uncertain": [{"time_s": 151, "question": "Is the left wall of the TC room a door or a wall?",
                "options": ["doorway","wall"], "about": {"level":0,"cell":[1,1],"side":"W"}}],
 "guessed": [{"level":0,"cell":[1,1],"side":"N"}]   // parts the video never showed clearly
}"""


class Layout:
    def __init__(self, d: dict):
        self.d = d
        self.tris: dict[str, dict] = {}
        for lv in d.get("levels", []):
            for t in lv.get("triangles", []):
                self.tris.setdefault(t["id"], t)

    def shape(self, ref: dict) -> tuple[Shape, bool]:
        if "tri" in ref:
            t = self.tris[ref["tri"]]
            return triangle_on(square(*t["on"]), SIDE[t["side"]]), True
        return square(*ref["cell"]), False

    def edge_of(self, ref: dict) -> tuple:
        s, tri = self.shape(ref)
        side = TRI_SIDE[ref["side"].upper()] if tri else SIDE[ref["side"].upper()]
        return s.edge(side)


def to_base(d: dict, author: str = "", source: str = "") -> tuple[Base, list[str]]:
    """Build a Base from a layout. Returns (base, notes about anything it had to fix)."""
    L = Layout(d)
    notes: list[str] = []
    b = Base(d.get("name", "Imported base"), author=author, source=source,
             tags=[d["group"]] if d.get("group") else [], notes=d.get("summary", ""))
    walls_at: dict[tuple, str] = {}
    floor_ids: dict[tuple, str] = {}            # (level, cell key) -> piece id
    for lv in sorted(d.get("levels", []), key=lambda x: x["level"]):
        n, grade = lv["level"], lv.get("grade", "stone")
        refs = [{"cell": c} for c in lv.get("squares", [])] + [{"tri": t["id"]} for t in lv.get("triangles", [])]
        open_cells = {tuple(c) for c in lv.get("open", [])}
        shapes = []
        for r in refs:
            s, _ = L.shape(r)
            shapes.append(s)
            key = tuple(r.get("cell", [])) or r["tri"]
            if n == 0:
                floor_ids[(n, key)] = b.foundation(s, grade)
            elif key not in open_cells:
                floor_ids[(n, key)] = b.floor(s, n, grade)
        for c in lv.get("stairs", []):
            b.footprint("stairs_u", square(*c), n, grade)
        # outside edges get the default outer wall, unless edges says otherwise
        overrides = {}
        for e in lv.get("edges", []):
            try:
                a, c = L.edge_of(e)
            except (KeyError, IndexError):
                notes.append(f"skipped an edge I couldn't place: {e}")
                continue
            overrides[edge_key(a, c, n)] = (e["type"], e.get("grade", grade), a, c)
        count: dict[tuple, int] = {}
        for s in shapes:
            for a, c in s.edges():
                count[edge_key(a, c, n)] = count.get(edge_key(a, c, n), 0) + 1
        outer = lv.get("outer_walls", "wall")
        placed = set()
        for s in shapes:
            for a, c in s.edges():
                k = edge_key(a, c, n)
                if k in placed:
                    continue
                placed.add(k)
                typ, g = (outer, grade) if count[k] == 1 else (None, grade)
                if k in overrides:
                    typ, g = overrides[k][0], overrides[k][1]
                if typ in WALL_TYPES:
                    walls_at[k] = _wall(b, a, c, n, typ, g)
        for k, (typ, g, a, c) in overrides.items():          # edges outside this level's footprint
            if k not in placed and typ in WALL_TYPES:
                walls_at[k] = _wall(b, a, c, n, typ, g)
    # doors
    for dr in d.get("doors", []):
        try:
            a, c = L.edge_of(dr)
        except (KeyError, IndexError):
            notes.append(f"skipped a door I couldn't place: {dr}")
            continue
        k = edge_key(a, c, dr.get("level", 0))
        need = DOOR_HOST.get(dr["type"], "doorway")
        pid = walls_at.get(k) or _wall(b, a, c, dr.get("level", 0), need, "stone")
        walls_at[k] = pid
        p = b.piece(pid)
        if p["type"] != need:
            notes.append(f"changed a {p['type'].replace('_', ' ')} to a {need.replace('_', ' ')} to fit a door")
            p["type"] = need
        b.door(pid, dr["type"])
    # deployables: spread out inside their cell
    per_cell: dict[tuple, int] = {}
    offsets = [(0.6, 0.6), (-0.6, 0.6), (0.6, -0.6), (-0.6, -0.6), (0, 0)]
    for dp in sorted(d.get("deployables", []), key=lambda x: x["type"] != "tc"):
        try:
            s, _ = L.shape(dp)
        except (KeyError, IndexError):
            notes.append(f"skipped {dp.get('type')}: couldn't find its cell")
            continue
        key = (dp.get("level", 0), tuple(dp.get("cell", [])) or dp.get("tri"))
        i = per_cell.get(key, 0)
        per_cell[key] = i + 1
        ox, oz = offsets[i % len(offsets)]
        x, z = s.centre
        b.deploy(dp["type"], dp.get("level", 0), (x + ox, z + oz), floor_ids.get(key))
    # guessed parts
    for gp in d.get("guessed", []):
        try:
            if "side" in gp:
                a, c = L.edge_of(gp)
                pid = walls_at.get(edge_key(a, c, gp.get("level", 0)))
            else:
                pid = floor_ids.get((gp.get("level", 0), tuple(gp.get("cell", [])) or gp.get("tri")))
            if pid:
                b.guessed.append(pid)
        except (KeyError, IndexError):
            pass
    return b, notes


def _wall(b: Base, a, c, level: int, typ: str, grade: str) -> str:
    pid = f"p{len(b.pieces) + len(b.deployables) + 1}"
    b.pieces.append({"id": pid, "type": typ, "grade": grade, "level": level,
                     "edge": [[round(a[0], 3), round(a[1], 3)], [round(c[0], 3), round(c[1], 3)]]})
    return pid
