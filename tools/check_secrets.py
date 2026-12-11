"""Pre-commit check: make sure no value from your config.json / last_push.json is in the staged files.

Run before committing:  .venv\\Scripts\\python tools\\check_secrets.py   (exit code 1 = something leaked)
Values are never printed, only which file contains one.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from fcm import EXPO_PROJECT_ID, GCM_SENDER_ID, GMS_APP_ID  # noqa: E402  public Rust+ app constants

PRIVATE_FILES = ("config.json", "last_push.json")
NEVER_COMMIT = {"config.json", "last_push.json", "items.json", "bot.pid"}


PUBLIC_KEYS = {"update"}   # config sections with no secrets (e.g. the public GitHub repo name)


def collect(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if k not in PUBLIC_KEYS:
                collect(v, out)
    elif isinstance(o, list):
        for v in o:
            collect(v, out)
    elif isinstance(o, (str, int)) and not isinstance(o, bool) and len(str(o)) >= 8:
        out.add(str(o))


def main() -> int:
    secrets: set[str] = set()
    for f in PRIVATE_FILES:
        try:
            with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
                collect(json.load(fh), secrets)
        except (OSError, ValueError):
            pass
    secrets -= {str(GCM_SENDER_ID), str(GMS_APP_ID), str(EXPO_PROJECT_ID)}
    secrets = {s for s in secrets if " " not in s and not s.startswith("@cf/")}
    staged = subprocess.run(["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
                            cwd=ROOT, capture_output=True, text=True).stdout.split("\0")
    problems = []
    for f in filter(None, staged):
        name = os.path.basename(f)
        if name in NEVER_COMMIT or (f.startswith("references/") and name != "README.md"):
            problems.append(f"{f}: private file")
            continue
        try:
            with open(os.path.join(ROOT, f), encoding="utf-8", errors="ignore") as fh:
                data = fh.read()
        except OSError:
            continue
        if any(s in data for s in secrets):
            problems.append(f"{f}: contains a value from your private config")
    if problems:
        print("STOP - private data staged:\n  " + "\n  ".join(problems))
        return 1
    print(f"Secret check CLEAN ({len(secrets)} private values vs {len([f for f in staged if f])} staged files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
