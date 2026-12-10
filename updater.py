"""Update checker / installer for RustBot.

Checks the GitHub repo (config "update.repo", default logan301/RustBot) for a newer commit than the one
installed. Installing:
  * git checkout  -> `git pull --ff-only`
  * ZIP install   -> download the new version's ZIP and copy its files over this folder, never touching your
                     own files (config.json, last_push.json, items.json, .venv, references, ...)
Then reinstalls packages if requirements.txt changed. The bot restarts itself afterwards (exit code 3, which
watchdog.py treats as "restart now, no crash alert").
"""
from __future__ import annotations

import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

log = logging.getLogger("update")
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "installed.json")          # {"sha": ...} for ZIP installs (gitignored)
UA = "RustBot-updater"
RESTART_CODE = 3
# never overwritten by an update (your settings, logins, downloads and environment)
KEEP = {"config.json", "config.json.tmp", "last_push.json", "items.json", "bot.pid", "installed.json", ".env"}
KEEP_DIRS = {".venv", "venv", ".git", "references", "basebuilder", "__pycache__"}


class UpdateError(Exception):
    pass


def _get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, timeout=120,
                          check=True).stdout.strip()


def is_git() -> bool:
    return os.path.isdir(os.path.join(HERE, ".git")) and shutil.which("git") is not None


def local_sha() -> str | None:
    if is_git():
        try:
            return _git("rev-parse", "HEAD")
        except Exception:
            return None
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f).get("sha")
    except (OSError, ValueError):
        return None


def save_sha(sha: str) -> None:
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"sha": sha}, f)


def check(repo: str, branch: str = "main") -> dict | None:
    """Returns {"sha", "short", "changes": [first lines], "behind"} if there's a newer version, else None."""
    head = json.loads(_get(f"https://api.github.com/repos/{repo}/commits/{branch}"))
    remote = head["sha"]
    local = local_sha()
    if local is None:              # first run of a ZIP install: assume it's the latest, check from now on
        save_sha(remote)
        return None
    if local == remote:
        return None
    try:
        cmp = json.loads(_get(f"https://api.github.com/repos/{repo}/compare/{local}...{remote}"))
        if cmp.get("status") in ("identical", "behind"):
            return None             # local is ahead (e.g. your own unpushed commits)
        commits = cmp.get("commits", [])
        changes = [c["commit"]["message"].splitlines()[0] for c in reversed(commits)
                   if not c["commit"]["message"].startswith("Merge")]
        behind = cmp.get("ahead_by", len(commits))
    except Exception:
        changes, behind = [head["commit"]["message"].splitlines()[0]], 1
    return {"sha": remote, "short": remote[:7], "changes": changes, "behind": behind}


def _copy_tree(src: str, dst: str) -> list[str]:
    changed = []
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        top = rel.split(os.sep)[0]
        if top in KEEP_DIRS:
            dirs[:] = []
            continue
        for f in files:
            r = os.path.normpath(os.path.join(rel, f))
            if r in KEEP:
                continue
            s, d = os.path.join(root, f), os.path.join(dst, r)
            with open(s, "rb") as a:
                new = a.read()
            if os.path.exists(d):
                with open(d, "rb") as b:
                    if b.read() == new:
                        continue
            os.makedirs(os.path.dirname(d), exist_ok=True)
            with open(d, "wb") as b:
                b.write(new)
            changed.append(r)
    return changed


def install(repo: str, sha: str) -> list[str]:
    """Install version `sha`. Returns the changed files. Raises UpdateError."""
    req_before = _read(os.path.join(HERE, "requirements.txt"))
    if is_git():
        try:
            _git("fetch", "origin")
            before = _git("rev-parse", "HEAD")
            _git("merge", "--ff-only", sha)
            changed = _git("diff", "--name-only", before, "HEAD").splitlines()
        except subprocess.CalledProcessError as e:
            raise UpdateError(f"git couldn't update ({(e.stderr or '').strip()[:200]}). "
                              "Do it yourself with `git pull`.")
    else:
        try:
            data = _get(f"https://codeload.github.com/{repo}/zip/{sha}", timeout=120)
        except Exception as e:
            raise UpdateError(f"download failed: {e}")
        with tempfile.TemporaryDirectory() as tmp:
            zipfile.ZipFile(io.BytesIO(data)).extractall(tmp)
            roots = [os.path.join(tmp, d) for d in os.listdir(tmp)]
            if len(roots) != 1 or not os.path.exists(os.path.join(roots[0], "bot.py")):
                raise UpdateError("the download doesn't look like RustBot")
            changed = _copy_tree(roots[0], HERE)
        save_sha(sha)
    if _read(os.path.join(HERE, "requirements.txt")) != req_before:
        log.info("requirements.txt changed - installing packages")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"], cwd=HERE,
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise UpdateError("the new files are in, but installing packages failed - run install.bat. "
                              + (r.stderr or "")[-300:])
    return changed


def _read(p: str) -> str:
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().replace("\r\n", "\n").strip()
    except OSError:
        return ""
