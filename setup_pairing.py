"""One-time setup: link your Steam account and register this bot for Rust+ pushes.

Run:  python setup_pairing.py
  - Opens a throwaway Chrome/Edge window on the Rust+ login page.
  - You read the warning, click "Login with Steam" and sign in yourself.
  - The bot catches the Rust+ token the page hands to the app, then registers
    a fake Android device with Facepunch and saves everything to config.json.

If the browser step fails, run:  python setup_pairing.py --token <RustPlusAuthToken>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

import aiohttp
import websockets

import fcm
from config import load_config, save_config

LOGIN_URL = "https://companion-rust.facepunch.com/login"

# Runs in every page before the page's own scripts. The Rust+ login page calls
# window.ReactNativeWebView.postMessage('{"SteamId": ..., "Token": ...}') when
# login finishes (that's how the official app receives it).
INJECT = """
(() => {
  const send = (m) => { try { window.__rustbotToken(typeof m === 'string' ? m : JSON.stringify(m)); } catch (e) {} };
  window.ReactNativeWebView = { postMessage: send };
})();
"""


def find_browser() -> str | None:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    for name in ("chrome", "msedge", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "microsoft-edge-stable"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def _extract_token(payload: str) -> str | None:
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return payload.strip() or None
    if isinstance(data, str):
        return _extract_token(data)
    if isinstance(data, dict):
        for k in ("Token", "token", "AuthToken"):
            if data.get(k):
                return str(data[k])
    return None


async def steam_login(timeout: float = 600) -> str:
    """Open the Rust+ login in an isolated browser driven over the DevTools protocol."""
    browser = find_browser()
    if not browser:
        raise RuntimeError("Chrome/Edge not found. Use --token instead.")
    profile = tempfile.mkdtemp(prefix="rustbot-chrome-")
    proc = subprocess.Popen([
        browser, f"--user-data-dir={profile}", "--remote-debugging-port=0",
        "--no-first-run", "--no-default-browser-check", "about:blank",
    ])
    try:
        # Chrome writes the chosen debug port to DevToolsActivePort.
        port_file = os.path.join(profile, "DevToolsActivePort")
        for _ in range(100):
            if os.path.exists(port_file) and os.path.getsize(port_file) > 0:
                break
            await asyncio.sleep(0.2)
        else:
            raise RuntimeError("Browser did not start its DevTools port")
        port = int(open(port_file).read().split()[0])

        async with aiohttp.ClientSession() as s:
            for _ in range(50):
                try:
                    async with s.get(f"http://127.0.0.1:{port}/json/list") as r:
                        pages = [t for t in await r.json() if t.get("type") == "page"]
                    if pages:
                        break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.2)
        ws_url = pages[0]["webSocketDebuggerUrl"]

        async with websockets.connect(ws_url, max_size=None) as ws:
            msg_id = 0

            async def cdp(method: str, params: dict | None = None) -> None:
                nonlocal msg_id
                msg_id += 1
                await ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))

            await cdp("Runtime.enable")
            await cdp("Page.enable")
            await cdp("Runtime.addBinding", {"name": "__rustbotToken"})
            await cdp("Page.addScriptToEvaluateOnNewDocument", {"source": INJECT})
            await cdp("Page.navigate", {"url": LOGIN_URL})
            print("Browser opened. Read the warning, click 'Login with Steam' and sign in.")

            async def wait_token() -> str:
                async for raw in ws:
                    ev = json.loads(raw)
                    method = ev.get("method")
                    p = ev.get("params", {})
                    if method == "Runtime.bindingCalled" and p.get("name") == "__rustbotToken":
                        tok = _extract_token(p.get("payload", ""))
                        if tok:
                            return tok
                        print("  got a login message without a token, still waiting...")
                    elif method == "Page.frameNavigated" and not p.get("frame", {}).get("parentId"):
                        u = urlsplit(p["frame"].get("url", ""))
                        print(f"  page: {u.netloc}{u.path}")
                raise RuntimeError("Browser closed before login finished")

            token = await asyncio.wait_for(wait_token(), timeout)
            print("Steam login captured.")
            return token
    finally:
        proc.terminate()
        await asyncio.sleep(1)
        shutil.rmtree(profile, ignore_errors=True)


async def main(token: str | None) -> None:
    cfg = load_config()

    if token:
        auth = token
    else:
        print("1/4 Linking Steam account...")
        auth = await steam_login()
    cfg["rustplus_auth_token"] = auth

    print("2/4 Registering fake Android device with Google (FCM)...")
    creds = await fcm.android_register()
    cfg["fcm_credentials"] = creds
    cfg["fcm_persistent_ids"] = []

    print("3/4 Getting Expo push token...")
    cfg["expo_push_token"] = await fcm.get_expo_token(creds["gcm"]["token"])

    print("4/4 Registering with Rust+ companion API...")
    await fcm.register_with_rustplus(auth, cfg["expo_push_token"])

    save_config(cfg)
    print("\nDone! Now run:  python bot.py")
    print("Then in Rust press ESC -> Rust+ -> Pair with Server. The bot will pick it up.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", help="Rust+ auth token (skip browser login)")
    asyncio.run(main(ap.parse_args().token))
