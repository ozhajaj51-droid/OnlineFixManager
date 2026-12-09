import os
import shutil
import socket
import subprocess
import time
from urllib.parse import unquote, urljoin, urlparse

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
PROFILE_DIR = os.path.join(config.CACHE_DIR, "browser", "profile")


def _browser_exe():
    for path in EDGE_PATHS + CHROME_PATHS:
        if os.path.isfile(path):
            return path
    return ""


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _watch_dirs(dest_dir):
    folders = [dest_dir, os.path.join(os.path.expanduser("~"), "Downloads")]
    unique = []
    for folder in folders:
        if folder and os.path.isdir(folder) and folder not in unique:
            unique.append(folder)
    return unique


def _snap(folders):
    state = {}
    for folder in folders:
        try:
            state[folder] = set(os.listdir(folder))
        except OSError:
            state[folder] = set()
    return state


def _newest(folders, before):
    best = ""
    best_time = 0.0
    for folder in folders:
        candidate = _new_download(folder, before.get(folder, set()))
        if not candidate:
            continue
        try:
            stamp = os.path.getmtime(candidate)
        except OSError:
            continue
        if stamp > best_time:
            best, best_time = candidate, stamp
    return best


def _any_partial(folders):
    for folder in folders:
        try:
            if any(name.endswith(".crdownload") for name in os.listdir(folder)):
                return True
        except OSError:
            continue
    return False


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


def _click_widget(driver):
    """Scroll the Turnstile widget into view and click its checkbox like a person:
    a move first, then press and release on the box."""
    try:
        rect = driver.execute_script("""
            var f = document.querySelector('iframe[src*="challenges.cloudflare.com"]')
                 || document.querySelector('.ftp-dl-action iframe')
                 || document.querySelector('iframe');
            if (!f) return null;
            f.scrollIntoView({block: 'center', inline: 'center'});
            var r = f.getBoundingClientRect();
            return [r.left, r.top, r.width, r.height];
        """)
        if not rect:
            return False
        left, top, width, height = rect
        for x, y in ((left + 26, top + height / 2), (left + width / 2, top + height / 2)):
            driver.execute_cdp_cmd("Input.dispatchMouseEvent",
                                   {"type": "mouseMoved", "x": int(x), "y": int(y)})
            time.sleep(0.25)
            for kind in ("mousePressed", "mouseReleased"):
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                    "type": kind, "x": int(x), "y": int(y),
                    "button": "left", "clickCount": 1})
            time.sleep(0.8)
        return True
    except Exception:  # noqa: BLE001
        return False


def _turnstile_state(driver):
    try:
        return driver.execute_script(
            "var i=document.querySelector('input[name=cf-turnstile-response]');"
            "var f=document.querySelector('iframe[src]');"
            "f=(f && f.src.indexOf('challenges.cloudflare.com')>=0)?f:null;"
            "return (i ? 'token ' + i.value.length + ' chars' : 'no token field')"
            " + (f ? ', widget shown' : ', no widget');")
    except Exception:  # noqa: BLE001
        return "state unknown"


def _gate_ready(driver):
    try:
        return driver.execute_script(
            "var b=document.querySelector('a.dl-button'); return b?b.style.display:'missing';")
    except Exception:  # noqa: BLE001
        return "missing"


def _session(driver):
    cookies, user_agent = {}, site.UA
    try:
        cookies = {c["name"]: c["value"] for c in driver.get_cookies()}
        user_agent = driver.execute_script("return navigator.userAgent") or site.UA
    except Exception:  # noqa: BLE001
        pass
    return cookies, user_agent


def _attempt(getfile_url, dest_dir, profile, on_log, wait_seconds):
    from selenium import webdriver
    from selenium.webdriver.edge.options import Options

    browser = _browser_exe()
    if not browser:
        raise RuntimeError("Edge or Chrome is required for gated mirrors")
    port = _free_port()
    process = subprocess.Popen([
        browser,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
        "--disable-popup-blocking", "--mute-audio",
        "--window-position=-32000,-32000", "--window-size=1280,900",
        site.BASE + "/",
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
            except Exception:  # noqa: BLE001
                time.sleep(1.5)
        if driver is None:
            raise RuntimeError("could not attach to the browser")

        try:
            driver.execute_cdp_cmd("Browser.setDownloadBehavior", {
                "behavior": "allow", "downloadPath": os.path.abspath(dest_dir),
                "eventsEnabled": True})
        except Exception:  # noqa: BLE001
            pass

        time.sleep(1.5)
        driver.get(getfile_url)
        time.sleep(0.8)

        start = time.time()
        last_click = 0
        last_note = 0
        reloaded = False
        while time.time() - start < wait_seconds:
            display = _gate_ready(driver)
            if display not in ("none", "missing", ""):
                return driver, process
            elapsed = int(time.time() - start)
            if elapsed >= 25 and not reloaded and "no widget" in _turnstile_state(driver):
                reloaded = True
                on_log("the verification widget never rendered - reloading the gate page")
                driver.get(getfile_url)
                time.sleep(2)
                continue
            if elapsed >= 3 and elapsed - last_click >= 12:
                last_click = elapsed
                if _click_widget(driver):
                    on_log(f"clicked the verification box ({_turnstile_state(driver)})")
            if elapsed - last_note >= 15:
                on_log(f"gate check {elapsed}s / {wait_seconds}s ({_turnstile_state(driver)})")
                last_note = elapsed
            time.sleep(0.5)
        try:
            driver.save_screenshot(os.path.join(config.CACHE_DIR, "gate_last.png"))
            with open(os.path.join(config.CACHE_DIR, "gate_last.html"), "w",
                      encoding="utf-8") as fh:
                fh.write(driver.page_source or "")
            on_log(f"gate page saved for inspection: {driver.current_url}")
        except Exception:  # noqa: BLE001
            pass
        return driver, process
    except Exception:
        _kill(process)
        if driver is not None:
            try:
                driver.quit()
            except Exception:  # noqa: BLE001
                pass
        raise


def _kill_profile(profile):
    """Kill only the browser processes that belong to one of our profiles."""
    if not profile:
        return
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -like '*" + profile.replace("'", "''") + "*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    for exe in ("powershell", "pwsh"):
        try:
            subprocess.run([exe, "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
                           timeout=25, creationflags=CREATE_NO_WINDOW,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:  # noqa: BLE001
            continue


def _kill(process):
    try:
        process.terminate()
        process.wait(timeout=8)
    except Exception:  # noqa: BLE001
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass


def fetch_gated(getfile_url, dest_dir, on_log=None, on_progress=None, timeout=200):
    """Clear the site's download gate in an invisible browser, then take the file."""
    raw_log = on_log or (lambda _m: None)
    on_progress = on_progress or (lambda done, total: None)

    def on_log(message, tag=""):
        try:
            raw_log(message, tag)
        except TypeError:
            raw_log(message)

    os.makedirs(dest_dir, exist_ok=True)
    before = set(os.listdir(dest_dir))
    os.makedirs(PROFILE_DIR, exist_ok=True)

    driver = process = None
    # a fresh profile per run: reusing one across many automated visits got it
    # flagged, and a flagged profile stops rendering the verification widget at all
    profiles = (os.path.join(config.CACHE_DIR, "browser", f"run{int(time.time())}"),)
    for attempt, profile in enumerate(profiles, start=1):
        on_log(f"opening the mirror gate (attempt {attempt}, hidden browser)")
        try:
            driver, process = _attempt(getfile_url, dest_dir, profile, on_log,
                                       wait_seconds=120)
        except Exception as exc:  # noqa: BLE001 - a locked profile should not end the attempt
            on_log(f"browser attempt {attempt} failed: {exc}", "warn")
            driver = process = None
            _kill_profile(profile)
            shutil.rmtree(profile, ignore_errors=True)
            continue
        if _gate_ready(driver) not in ("none", "missing", ""):
            break
        on_log("gate did not clear this round", "warn")
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass
        _kill(process)
        _kill_profile(profile)
        driver = process = None
        shutil.rmtree(profile, ignore_errors=True)
    else:
        raise RuntimeError("the site gate did not clear - try again in a minute or use LOCAL")

    if driver is None:
        raise RuntimeError("the site gate did not clear")

    try:
        on_log("gate cleared - requesting the file")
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
        folders = _watch_dirs(dest_dir)
        state = _snap(folders)
        deadline = time.time() + 900
        last_size = -1
        stable_since = time.time()
        last_note = 0
        seen_partial = False
        while time.time() < deadline:
            if _any_partial(folders):
                seen_partial = True
            candidate = _newest(folders, state)
            if candidate:
                try:
                    size = os.path.getsize(candidate)
                except OSError:
                    size = 0
                if size != last_size:
                    last_size = size
                    stable_since = time.time()
                elif not _any_partial(folders) and time.time() - stable_since > 6:
                    file_path = candidate
                    break
                elif time.time() - last_note > 12:
                    last_note = time.time()
                    on_log(f"browser download {size / 1024 / 1024:.1f} MB")
            if not download_url:
                try:
                    answer = driver.execute_script(
                        "return window.__gateResult ? (window.__gateResult.url || '') : ''")
                except Exception:  # noqa: BLE001
                    answer = ""
                if answer and "do=download" in answer:
                    download_url = urljoin(site.BASE + "/", answer)
                    on_log("gate handed out a signed link")
            time.sleep(1)

        cookies, user_agent = _session(driver)
    finally:
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass
        _kill(process)
        _kill_profile(profiles[0] if profiles else "")

    if not file_path and download_url:
        try:
            file_path = _download_with_cookies(download_url, dest_dir, cookies, user_agent,
                                               on_log, on_progress, referer=getfile_url)
        except Exception as exc:  # noqa: BLE001
            on_log(f"signed link refused ({exc}) - waiting for the browser copy", "warn")
            file_path = _wait_browser_file(dest_dir, before, on_log, timeout=1800)
    if not file_path:
        raise RuntimeError("gate cleared but the file never arrived")
    on_log(f"pulled through the gateway: {os.path.basename(file_path)}")
    on_progress(1, 1)
    return file_path


def _wait_browser_file(dest_dir, before, on_log, timeout=1800):
    """Let the browser finish writing its own copy of the file."""
    deadline = time.time() + timeout
    last_size = -1
    stable = time.time()
    while time.time() < deadline:
        candidate = _new_download(dest_dir, before)
        partial = [n for n in os.listdir(dest_dir) if n.endswith(".crdownload")]
        if candidate:
            size = os.path.getsize(candidate)
            if size != last_size:
                last_size = size
                stable = time.time()
            elif not partial and time.time() - stable > 8:
                return candidate
        time.sleep(1)
    return ""


def _download_with_cookies(url, dest_dir, cookies, user_agent, on_log, on_progress, referer):
    url = urljoin(site.BASE + "/", url)
    session = requests.Session()
    session.cookies.update(cookies)
    headers = {"User-Agent": user_agent, "Referer": referer}
    with session.get(url, headers=headers, stream=True, timeout=120, allow_redirects=True) as response:
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code} from the signed link")
        response.raise_for_status()
        ctype = (response.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            raise RuntimeError("download link returned an HTML page")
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
