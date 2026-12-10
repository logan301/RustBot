"""Make a self-contained 3D viewer page for a base (run: python -m basebuilder.viewer <base.json> [out.html]).

The page uses three.js from a CDN, so it needs internet the first time it opens. It works on phones.
"""
from __future__ import annotations

import json
import os
import sys

from . import rustdata as R
from .analyze import analyze
from .model import Base, build_steps, check, costs

HERE = os.path.dirname(os.path.abspath(__file__))


def page(base: Base) -> str:
    data = {
        "base": base.to_json(),
        "steps": build_steps(base),
        "costs": costs(base),
        "problems": check(base),
        "analysis": analyze(base),
        "names": {k: v[0] for k, v in R.BLOCKS.items()} | {k: v[0] for k, v in R.DEPLOYABLES.items()},
        "grades": R.GRADE_NAMES,
        "res": R.RESOURCE_NAMES,
        "blockCost": {t: {g: R.block_cost(t, g) for g in R.GRADES} for t in R.BLOCKS},
    }
    with open(os.path.join(HERE, "viewer_template.html"), encoding="utf-8") as f:
        tpl = f.read()
    blob = json.dumps(data).replace("</", "<\\/")
    return tpl.replace("__TITLE__", base.name.replace("<", "")).replace("__DATA__", blob)


def write(base_path: str, out: str | None = None) -> str:
    base = Base.load(base_path)
    out = out or os.path.splitext(base_path)[0] + ".html"
    with open(out, "w", encoding="utf-8") as f:
        f.write(page(base))
    return out


if __name__ == "__main__":
    print(write(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
