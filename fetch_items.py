"""Download Rust item names (id -> name) into items.json.

The list comes from the rustplusplus project (GPL-3.0), so it is downloaded on your PC instead of being
shipped in this repo. Run again after big Rust updates to get new items.
"""
import json
import sys
import urllib.request

URL = "https://raw.githubusercontent.com/alexemanuelol/rustplusplus/master/src/staticFiles/items.json"


def main() -> int:
    try:
        with urllib.request.urlopen(URL, timeout=30) as r:
            data = json.load(r)
    except Exception as e:  # noqa: BLE001
        print(f"Couldn't download the item list ({e}). The bot still works, it just shows item ids.")
        return 1
    out = {str(int(k)): str(v["name"])[:60] for k, v in data.items() if isinstance(v, dict) and v.get("name")}
    with open("items.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0, sort_keys=True)
    print(f"Saved {len(out)} item names to items.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
