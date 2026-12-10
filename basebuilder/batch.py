"""Read a list of YouTube base videos into the shared database (tagged "unverified" until checked).

    python -m basebuilder.batch
Stops early when every Gemini model's free daily limit is used up; run it again tomorrow to continue
(videos already done are skipped).
"""
from __future__ import annotations

import json
import os
import re
import urllib.request

from .video import DRAFTS, VideoError, read_video, save_draft

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "bases")

VIDEOS = [  # (video id, creator) - newest full base designs (Sep-Dec 2026), creators checked with YouTube
    ("p0V9P0zfRQg", "spinky."),     # The Pinacle - group, open core + wide gap + shield wall (2026-12-03)
    ("HAX8UPcos3U", "Faded"),       # KRAKEN 2 - solo/duo (2026-12-02)
    ("jwKAqNqQW1c", "Nini Rust"),   # THE INVICTUS - trio/small group, 5 bunkers (2026-12-02)
    ("mxw9qlbbRkU", "spinky."),     # The Limit - meta 2x2 (2026-11-11)
    ("uKaB2-qmqM0", "Faded"),       # AEGIS - solo/duo/trio, 5+ bunkers (2026-10-22)
    ("UK_OziKOi5A", "Nini Rust"),   # THE SIEGE - solo/duo, 2 bunkers (2026-11-17)
    ("ZhDfOvfr-7E", "spinky."),     # The Clarity - team base, 4 bunkers (2026-10-21)
    ("To795XhsprE", "Faded"),       # ZEUS - solo/duo/trio tower (2026-10-08)
    ("HQ33BUfOCrY", "Nini Rust"),   # THE ECLIPSE - duo/trio/quad floorstack, 6 bunkers (2026-11-04)
    ("u8e9DNQOV_w", "spinky."),     # The Brand - solo/duo, simple (2026-09-03)
    ("arK2PsScudc", "Faded"),       # HADES - 2x1 (2026-09-17)
    ("TbM6VbnQRbo", "Nini Rust"),   # THE ARMOR - solo/duo/trio, 8 bunkers (2026-09-30)
]


def title_of(vid: str) -> str:
    try:
        with urllib.request.urlopen(f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json",
                                    timeout=15) as r:
            return json.loads(r.read())["title"]
    except Exception:
        return ""


def main() -> None:
    done_file = os.path.join(DRAFTS, "_cache", "batch_done.json")
    done = json.load(open(done_file)) if os.path.exists(done_file) else {}
    for vid, creator in VIDEOS:
        if vid in done:
            print(f"skip {vid} (already added as {done[vid]})")
            continue
        url = f"https://www.youtube.com/watch?v={vid}"
        title = title_of(vid)
        print(f"\n=== {creator}: {title[:70]}")
        try:
            res = read_video(url, creator, log=lambda m: print("  " + m))
        except VideoError as e:
            print(f"  FAILED: {e}")
            if "daily free limit" in str(e) or "busy" in str(e):
                print("Out of free Gemini requests for today - run again tomorrow to continue.")
                break
            continue
        base = res["base"]
        short = re.split(r"\s+[-|•\u2022]\s+|\u2022|\s-\s", title)[0].strip() or base.name
        base.name = f"{short} ({creator})"
        base.notes = (base.notes + f"\n\nOriginal video: {title}").strip()
        save_draft(res)
        slug = re.sub(r"[^a-z0-9]+", "_", f"{creator}_{short}".lower()).strip("_")
        path = os.path.join(DB, slug + ".json")
        base.save(path)
        done[vid] = os.path.basename(path)
        os.makedirs(os.path.dirname(done_file), exist_ok=True)
        json.dump(done, open(done_file, "w"), indent=1)
        print(f"  added {os.path.basename(path)} | problems: {len(res['problems'])} | questions: {len(res['questions'])}")


if __name__ == "__main__":
    main()
