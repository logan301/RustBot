"""Picture previews of a base for Discord: opens the 3D viewer in a hidden Chrome/Edge and saves a PNG.

Every Windows PC has Edge, so this works without installing anything. If no browser is found, Discord
just gets the stats without a picture.
"""
from __future__ import annotations

import asyncio
import os
import shutil

CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_browser() -> str | None:
    for p in CANDIDATES:
        if os.path.exists(p):
            return p
    for name in ("chrome", "msedge", "chromium", "google-chrome"):
        p = shutil.which(name)
        if p:
            return p
    return None


async def render(html_path: str, png_path: str, query: str = "", size: str = "1200,800",
                 timeout: float = 60) -> str | None:
    """Screenshot the viewer page. Returns the PNG path, or None if it couldn't."""
    exe = find_browser()
    if not exe:
        return None
    url = "file:///" + os.path.abspath(html_path).replace("\\", "/") + query
    proc = await asyncio.create_subprocess_exec(
        exe, "--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--hide-scrollbars",
        "--virtual-time-budget=15000", f"--window-size={size}", f"--screenshot={os.path.abspath(png_path)}", url,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return None
    return png_path if os.path.exists(png_path) else None
