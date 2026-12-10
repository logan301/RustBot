"""Map grid, monument names, item names, time formatting."""
from __future__ import annotations

import json
import math
import os
import time

GRID = 146.25

MONUMENTS = {
    "airfield_display_name": "Airfield", "arctic_base_a": "Arctic Research Base",
    "bandit_camp": "Bandit Camp", "dome_monument_name": "The Dome", "excavator": "Giant Excavator",
    "ferryterminal": "Ferry Terminal", "fishing_village_display_name": "Fishing Village",
    "gas_station": "Oxum's Gas Station", "harbor_display_name": "Harbor", "harbor_2_display_name": "Harbor",
    "junkyard_display_name": "Junkyard", "large_fishing_village_display_name": "Large Fishing Village",
    "large_oil_rig": "Large Oil Rig", "launchsite": "Launch Site", "lighthouse_display_name": "Lighthouse",
    "military_tunnels_display_name": "Military Tunnels", "missile_silo_monument": "Missile Silo",
    "mining_outpost_display_name": "Mining Outpost", "mining_quarry_hqm_display_name": "HQM Quarry",
    "mining_quarry_stone_display_name": "Stone Quarry", "mining_quarry_sulfur_display_name": "Sulfur Quarry",
    "oil_rig_small": "Oil Rig", "outpost": "Outpost", "power_plant_display_name": "Power Plant",
    "satellite_dish_display_name": "Satellite Dish", "sewer_display_name": "Sewer Branch",
    "stables_a": "Ranch", "stables_b": "Large Barn", "supermarket": "Abandoned Supermarket",
    "swamp_c": "Abandoned Cabins", "train_tunnel_display_name": "Train Tunnel",
    "train_yard_display_name": "Train Yard", "underwater_lab": "Underwater Lab",
    "water_treatment_plant_display_name": "Water Treatment Plant", "military_base_display_name": "Military Base",
    "ziggurat": "Jungle Ziggurat",
}
OIL_RIGS = {"large_oil_rig", "oil_rig_small"}
IGNORED_MONUMENTS = {"train_tunnel_display_name", "train_tunnel_link_display_name", "DungeonBase"}


def col_letters(i: int) -> str:
    s = ""
    i += 1
    while i > 0:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def grid(x: float, y: float, map_size: int) -> str:
    if x < 0 or y < 0 or x > map_size or y > map_size:
        return "off-map"
    col = int(x // GRID)
    row = int((map_size - y) // GRID)
    return f"{col_letters(col)}{row}"


def monument_name(token: str) -> str:
    return MONUMENTS.get(token) or token.replace("_display_name", "").replace("_", " ").title()


def nearest_monument(x: float, y: float, monuments, max_dist: float = 250) -> tuple[str, str] | None:
    """Return (token, pretty name) of nearest monument within max_dist, else None."""
    best, best_d = None, max_dist
    for m in monuments:
        if m.token in IGNORED_MONUMENTS:
            continue
        d = math.hypot(m.x - x, m.y - y)
        if d < best_d:
            best, best_d = m, d
    return (best.token, monument_name(best.token)) if best else None


def where(x: float, y: float, map_size: int, monuments) -> str:
    g = grid(x, y, map_size)
    m = nearest_monument(x, y, monuments)
    return f"{g} ({m[1]})" if m else g


def near_edge(x: float, y: float, map_size: int, margin: float = 300) -> bool:
    return x < margin or y < margin or x > map_size - margin or y > map_size - margin


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    d, r = divmod(seconds, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parts = [f"{d}d" if d else "", f"{h}h" if h else "", f"{m}m" if m else ""]
    out = " ".join(p for p in parts if p)
    return out or f"{s}s"


def parse_duration(s: str) -> int | None:
    """'15m', '1h30m', '90s', '2h', '1:30' (m:s) or bare '10' (minutes) -> seconds."""
    s = s.strip().lower()
    if not s:
        return None
    if s.isdigit():
        return int(s) * 60
    if ":" in s:
        parts = s.split(":")
        if all(p.isdigit() for p in parts) and len(parts) in (2, 3):
            secs = 0
            for p in parts:
                secs = secs * 60 + int(p)
            return secs
        return None
    total, num = 0, ""
    for ch in s:
        if ch.isdigit() or ch == ".":
            num += ch
        elif ch in "hms" and num:
            total += float(num) * {"h": 3600, "m": 60, "s": 1}[ch]
            num = ""
        else:
            return None
    if num:
        return None
    return int(total) or None


def fmt_game_time(t: float) -> str:
    h = int(t) % 24
    m = int((t - int(t)) * 60)
    return f"{h:02d}:{m:02d}"


def time_until(t_now: float, target: float, day_length_min: float) -> float:
    """Real seconds until in-game hour `target` (approx, assumes uniform day)."""
    hours = (target - t_now) % 24
    return hours / 24 * day_length_min * 60


def ago(ts: float) -> str:
    return fmt_duration(time.time() - ts)


# Optional item names: put {"-932201673": "Scrap", ...} in items.json
_ITEMS: dict[int, str] = {}
_items_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "items.json")
if os.path.exists(_items_path):
    with open(_items_path, encoding="utf-8") as f:
        _ITEMS = {int(k): v for k, v in json.load(f).items()}
_ITEMS.setdefault(-932201673, "Scrap")


def item_name(item_id: int) -> str:
    return _ITEMS.get(int(item_id), f"item#{item_id}")


def find_item_ids(query: str) -> set[int]:
    q = query.strip().lower()
    if q.lstrip("-").isdigit():
        return {int(q)}
    return {i for i, n in _ITEMS.items() if q in n.lower()}
