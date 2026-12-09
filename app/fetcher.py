import os
import shutil
import socket
import subprocess
import time
from urllib.parse import unquote, urlparse

import requests

from . import config, site

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]
PROFILE_DIR = os.path.join(config.CACHE_DIR, "browser")


def _browser_exe():
    for path in EDGE_PATHS + CHROME_PATHS:
        if os.path.isfile(path):
            return path
    return ""


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _new_download(folder, before):
    try:
        entries = [name for name in os.listdir(folder) if name not in before]
    except OSError:
        return ""
    files = []
    for name in entries:
        full = os.path.join(folder, name)
        if os.path.isfile(full) and os.path.getsize(full) > 1024 and not name.endswith(".crdownload"):
            files.append(full)
    return max(files, key=os.path.getsize) if files else ""


def fetch_gated(getfile_url, dest_dir, on_log=None, on_progress=None, timeout=180):
    """Open the mirror in a real (but off-screen) browser, let the gate clear,
    then pull the file ourselves. No page is ever shown to the user."""
    raw_log = on_log or (lambda _m: None)
    on_progress = on_progress or (lambda done, total: None)

    def on_log(message, tag=""):
        try:
            raw_log(message, tag)
        except TypeError:
            raw_log(message)

    browser = _browser_exe()
    if not browser:
        raise RuntimeError("Edge or Chrome is required for gated mirrors")
    os.makedirs(dest_dir, exist_ok=True)
    before = set(os.listdir(dest_dir))

    from selenium import webdriver
    from selenium.webdriver.edge.options import Options

    port = _free_port()
    profile = os.path.join(PROFILE_DIR, f"p{port}")
    os.makedirs(profile, exist_ok=True)
    process = subprocess.Popen([
        browser,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "--disable-features=msEdgeSplashScreen",
        "--disable-blink-features=AutomationControlled",
        "--disable-popup-blocking", "--mute-audio",
        "--window-position=-32000,-32000", "--window-size=1280,900",
        getfile_url,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    driver = None
    try:
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                options = Options()
                options.debugger_address = f"127.0.0.1:{port}"
                driver = webdriver.Edge(options=options)
                break
            except Exception:  # noqa: BLE001 - browser still booting
                time.sleep(1.5)
        if driver is None:
            raise RuntimeError("could not attach to the browser")

        try:
            driver.execute_cdp_cmd("Browser.setDownloadBehavior", {
                "behavior": "allow", "downloadPath": os.path.abspath(dest_dir),
                "eventsEnabled": True})
        except Exception:  # noqa: BLE001 - older builds
            pass

        on_log("waiting for the site gate to clear on its own")
        start = time.time()
        passed = False
        last_note = 0
        while time.time() - start < 100:
            try:
                display = driver.execute_script(
                    "var b=document.querySelector('a.dl-button'); return b?b.style.display:'missing';")
            except Exception:  # noqa: BLE001
                display = "missing"
            if display not in ("none", "missing", ""):
                passed = True
                break
            note = int(time.time() - start)
            if note - last_note >= 20:
                on_log(f"gate check {note}s / 100s")
                last_note = note
            time.sleep(2)
        if not passed:
            raise RuntimeError("the site gate did not clear in time")

        on_log("gate cleared - clicking the download button")
        for script in (
                """window.__gateResult=null;
                   if(!window.__gateHooked){window.__gateHooked=true;
                     var of=window.fetch;
                     window.fetch=function(){var p=of.apply(this,arguments);
                       p.then(function(r){try{r.clone().json().then(function(j){window.__gateResult=j;}).catch(function(){});}catch(e){}}).catch(function(){});
                       return p;};}""",
                "document.querySelector('a.dl-button').click()"):
            try:
                driver.execute_script(script)
            except Exception:  # noqa: BLE001
                pass

        download_url = ""
        file_path = ""
        deadline = time.time() + 120
        while time.time() < deadline:
            current = driver.current_url or ""
            if "do=download" in current:
                download_url = current
                break
            file_path = _new_download(dest_dir, before)
            if file_path:
                break
            try:
                answer = driver.execute_script(
                    "return window.__gateResult ? (window.__gateResult.url || '') : ''")
            except Exception:  # noqa: BLE001
                answer = ""
            if answer and "do=download" in answer:
                download_url = answer
                break
            time.sleep(1.5)

        cookies, user_agent = {}, site.UA
        try:
            cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
            user_agent = driver.execute_script("return navigator.userAgent") or site.UA
        except Exception:  # noqa: BLE001
            pass
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # noqa: BLE001
                pass
        try:
            process.terminate()
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(profile, ignore_errors=True)

    if not file_path and download_url:
        file_path = _download_with_cookies(download_url, dest_dir, cookies, user_agent,
                                           on_log, on_progress, referer=getfile_url)
    if not file_path:
        raise RuntimeError("gate cleared but the file never arrived")
    on_log(f"pulled through the gateway: {os.path.basename(file_path)}")
    on_progress(1, 1)
    return file_path


def _download_with_cookies(url, dest_dir, cookies, user_agent, on_log, on_progress, referer):
    session = requests.Session()
    session.cookies.update(cookies)
    headers = {"User-Agent": user_agent, "Referer": referer}
    with session.get(url, headers=headers, stream=True, timeout=120, allow_redirects=True) as response:
        response.raise_for_status()
        ctype = (response.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            raise RuntimeError("download link returned HTML")
        total = int(response.headers.get("Content-Length") or 0)
        name = ""
        disposition = response.headers.get("Content-Disposition", "")
        if "filename=" in disposition.lower():
            name = unquote(disposition.split("filename=")[-1].strip().strip('";'))
        if not name:
            name = unquote(os.path.basename(urlparse(response.url).path)) or "package.zip"
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|').strip() or "package.zip"
        if not os.path.splitext(name)[1]:
            name += ".zip"
        target = os.path.join(dest_dir, name)
        done = 0
        last = 0.0
        with open(target, "wb") as fh:
            for chunk in response.iter_content(256 * 1024):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last > 0.1:
                    on_progress(done, total)
                    last = now
        return target
