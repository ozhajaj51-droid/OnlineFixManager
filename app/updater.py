import json
import os
import subprocess
import sys
import tempfile
import time

import requests

from .version import ASSET_NAME, REPO, VERSION

API = f"https://api.github.com/repos/{REPO}/releases/latest"
HEADERS = {"User-Agent": "OnlineFixManager", "Accept": "application/vnd.github+json"}


def parse_version(text):
    parts = []
    for chunk in (text or "").lstrip("vV").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def is_newer(candidate, current=None):
    return parse_version(candidate) > parse_version(current or VERSION)


def check(timeout=12):
    """Return release info when GitHub has something newer than this build."""
    try:
        response = requests.get(API, headers=HEADERS, timeout=timeout)
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    tag = data.get("tag_name") or ""
    if not is_newer(tag):
        return None
    asset = None
    for item in data.get("assets") or []:
        if item.get("name") == ASSET_NAME:
            asset = item
            break
    if not asset:
        return None
    return {
        "version": tag.lstrip("vV"),
        "url": asset.get("browser_download_url"),
        "size": int(asset.get("size") or 0),
        "notes": (data.get("body") or "")[:600],
        "published": data.get("published_at") or "",
    }


def download(info, dest_dir, on_progress=None, timeout=180):
    on_progress = on_progress or (lambda done, total: None)
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, f"OnlineFixManager-{info['version']}.exe")
    with requests.get(info["url"], headers={"User-Agent": "OnlineFixManager"},
                      stream=True, timeout=timeout) as response:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or info.get("size") or 0)
        done = 0
        with open(target, "wb") as fh:
            for chunk in response.iter_content(256 * 1024):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                on_progress(done, total or done)
    if os.path.getsize(target) < 1024 * 1024:
        raise RuntimeError("downloaded update looks too small")
    return target


def apply_and_restart(new_exe):
    """Swap the running exe for the new one through a tiny helper batch."""
    if not getattr(sys, "frozen", False):
        return False
    current = sys.executable
    if os.path.normcase(os.path.abspath(current)) == os.path.normcase(os.path.abspath(new_exe)):
        return False
    script = os.path.join(tempfile.gettempdir(), f"ofm_update_{int(time.time())}.bat")
    body = f"""@echo off
timeout /t 2 /nobreak >nul
for /l %%i in (1,1,40) do (
  copy /y "{new_exe}" "{current}" >nul 2>&1 && goto done
  timeout /t 1 /nobreak >nul
)
goto end
:done
start "" "{current}"
:end
del "%~f0"
"""
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(body)
    subprocess.Popen(["cmd", "/c", script],
                     creationflags=0x00000008 | 0x00000200,
                     close_fds=True)
    os._exit(0)
