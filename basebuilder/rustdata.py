"""Rust building numbers used by the base builder.

Costs are the commonly published Rust values (approximate: Facepunch tweaks them now and then, so
treat these as a guide and fix them here if a patch changes them). Everything else reads from here.
"""
from __future__ import annotations

import math

GRID = 3.0                    # square foundation / wall width in metres
WALL_H = 3.0                  # wall height (one storey)
TRI_H = GRID * math.sqrt(3) / 2   # height of a triangle foundation

GRADES = ["twig", "wood", "stone", "metal", "hqm"]
GRADE_NAMES = {"twig": "Twig", "wood": "Wood", "stone": "Stone", "metal": "Sheet metal", "hqm": "Armoured"}

# cost of one "full" block (a square foundation or a wall) per grade
FULL_COST = {
    "twig": {"wood": 50},
    "wood": {"wood": 200},
    "stone": {"stones": 300},
    "metal": {"metal_fragments": 200},
    "hqm": {"hqm": 25},
}

# health of a full wall per grade (used later for raid cost)
HP = {"twig": 10, "wood": 250, "stone": 500, "metal": 1000, "hqm": 2000}

# building block types: (display name, share of a full block's cost, kind)
#   kind: "base" = foundation-like (has a footprint), "floor" = floor-like, "wall" = sits on an edge
BLOCKS = {
    "foundation":       ("Square foundation", 1.0, "base"),
    "tri_foundation":   ("Triangle foundation", 0.5, "base"),
    "floor":            ("Square floor", 0.5, "floor"),
    "tri_floor":        ("Triangle floor", 0.25, "floor"),
    "floor_frame":      ("Floor frame", 0.5, "floor"),
    "tri_floor_frame":  ("Triangle floor frame", 0.25, "floor"),
    "roof":             ("Roof", 1.0, "floor"),
    "tri_roof":         ("Triangle roof", 0.5, "floor"),
    "wall":             ("Wall", 1.0, "wall"),
    "doorway":          ("Doorway", 0.7, "wall"),
    "window":           ("Window", 0.7, "wall"),
    "wall_frame":       ("Wall frame", 0.5, "wall"),
    "half_wall":        ("Half wall", 0.5, "wall"),
    "low_wall":         ("Low wall", 0.25, "wall"),
    "stairs_u":         ("U-shaped stairs", 1.0, "base"),
    "stairs_l":         ("L-shaped stairs", 1.0, "base"),
}
SUPPORTS_FLOOR = {"wall", "doorway", "window", "wall_frame"}   # walls that hold up the floor above

# deployables: (display name, cost, needs)   needs = what it must be placed in/on
DEPLOYABLES = {
    "tc":            ("Tool Cupboard", {"wood": 1000}, "floor"),
    "wood_door":     ("Wooden door", {"wood": 300}, "doorway"),
    "sheet_door":    ("Sheet metal door", {"metal_fragments": 150}, "doorway"),
    "armored_door":  ("Armored door", {"hqm": 20, "gears": 5}, "doorway"),
    "double_sheet_door": ("Sheet metal double door", {"metal_fragments": 200}, "doorway"),
    "garage_door":   ("Garage door", {"metal_fragments": 300, "gears": 2}, "wall_frame"),
    "code_lock":     ("Code lock", {"metal_fragments": 100}, "door"),
    "large_box":     ("Large wood box", {"wood": 250, "metal_fragments": 50}, "floor"),
    "small_box":     ("Small wood box", {"wood": 100}, "floor"),
    "furnace":       ("Furnace", {"stones": 200, "wood": 100, "low_grade_fuel": 50}, "floor"),
    "workbench1":    ("Workbench level 1", {"wood": 500, "metal_fragments": 100, "scrap": 50}, "floor"),
    "sleeping_bag":  ("Sleeping bag", {"cloth": 30}, "floor"),
    "bed":           ("Bed", {"cloth": 30, "wood": 100, "metal_fragments": 50}, "floor"),
    "window_bars":   ("Metal window bars", {"metal_fragments": 25}, "window"),
}

RESOURCE_NAMES = {"wood": "Wood", "stones": "Stone", "metal_fragments": "Metal frags", "hqm": "HQM",
                  "gears": "Gears", "scrap": "Scrap", "cloth": "Cloth", "low_grade_fuel": "Low grade"}

# Upkeep per 24 h is a share of each block's cost; the share rises as the base gets bigger.
UPKEEP_TIERS = [(15, 0.10), (50, 0.15), (125, 0.20), (math.inf, 1 / 3)]


def block_cost(btype: str, grade: str) -> dict[str, int]:
    share = BLOCKS[btype][1]
    return {res: math.ceil(n * share) for res, n in FULL_COST[grade].items()}


def add(total: dict[str, float], cost: dict[str, float], times: float = 1) -> dict[str, float]:
    for k, v in cost.items():
        total[k] = total.get(k, 0) + v * times
    return total
