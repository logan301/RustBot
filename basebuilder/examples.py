"""Hand-made starter bases for the shared database (run: python -m basebuilder.examples)."""
from __future__ import annotations

import os

from .model import Base, square, triangle_on

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bases")


def starter_2x2() -> Base:
    b = Base("2x2 starter with triangle airlock", author="RustBot", source="",
             tags=["solo", "duo", "2x2", "airlock", "tc-room", "shooting-roof", "cheap"],
             notes="Simple 2x2 core: triangle airlock, 3 doors to the TC, stairs, and a roof with half walls "
                   "to shoot from. Good first base for a solo or duo.")
    s00, s10, s01, s11 = square(0, 0), square(1, 0), square(0, 1), square(1, 1)
    core = [s00, s10, s01, s11]
    tri = triangle_on(s00, 0)                       # airlock in front of the south door

    # ---- floor 1 (level 0)
    f = {id(s): b.foundation(s) for s in core}
    f_tri = b.foundation(tri)
    b.walls_around(core, 0, special={(0, 0): "doorway"})             # front doorway into the core
    air_out = b.wall(tri, 1, 0, "doorway")                            # airlock outer doorway
    b.wall(tri, 2, 0)
    core_door = next(p["id"] for p in b.pieces if p["type"] == "doorway" and p["level"] == 0
                     and p["id"] != air_out)
    tc_door = b.wall(s11, 3, 0, "doorway")                            # TC room = north-east cell
    b.wall(s11, 0, 0)
    b.footprint("stairs_u", s10, 0, "stone")                          # stairs in the south-east cell

    # ---- floor 2 (level 1)
    for s in (s00, s01, s11):
        b.floor(s, 1)
    b.floor(tri, 1)                                                   # airlock ceiling
    b.walls_around(core, 1, special={(2, 3): "window"})
    b.footprint("stairs_u", s10, 1, "stone")

    # ---- roof (level 2): shooting floor with half walls, small hatch room over the stairs
    for s in (s00, s01, s11):
        b.floor(s, 2)
    b.wall(s10, 1, 2)
    b.wall(s10, 0, 2)
    b.wall(s10, 2, 2, "doorway")
    b.wall(s10, 3, 2)
    b.floor(s10, 3)
    b.wall(s00, 0, 2, "half_wall")
    b.wall(s00, 3, 2, "half_wall")
    b.wall(s01, 3, 2, "half_wall")
    b.wall(s01, 2, 2, "half_wall")
    b.wall(s11, 2, 2, "half_wall")
    b.wall(s11, 1, 2, "half_wall")
    roof_door = next(p["id"] for p in b.pieces if p["type"] == "doorway" and p["level"] == 2)

    # ---- doors and loot
    b.door(air_out, "sheet_door")
    b.door(core_door, "sheet_door")
    b.door(tc_door, "sheet_door")
    b.door(roof_door, "sheet_door")
    cx, cz = s11.centre
    b.deploy("tc", 0, (cx - 0.6, cz + 0.6), f[id(s11)])
    b.deploy("large_box", 0, (cx + 0.7, cz + 0.6), f[id(s11)], 90)
    b.deploy("large_box", 0, (cx + 0.7, cz - 0.6), f[id(s11)], 90)
    x, z = s01.centre
    b.deploy("workbench1", 0, (x - 0.6, z + 0.5), f[id(s01)])
    b.deploy("furnace", 0, (x - 0.6, z - 0.7), f[id(s01)])
    x, z = s00.centre
    b.deploy("sleeping_bag", 0, (x - 0.8, z + 0.3), f[id(s00)], 90)
    x, z = s01.centre
    b.deploy("large_box", 1, (x, z + 0.8), None)
    b.deploy("bed", 1, (x - 0.5, z - 0.5), None, 90)
    del f_tri
    return b


def main() -> None:
    os.makedirs(HERE, exist_ok=True)
    for make in (starter_2x2,):
        base = make()
        path = os.path.join(HERE, make.__name__ + ".json")
        base.save(path)
        print("saved", path)


if __name__ == "__main__":
    main()
