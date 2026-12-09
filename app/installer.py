import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import sys
import time
import zipfile
from urllib.parse import unquote, urlparse

import requests

from . import site

CHUNK = 1024 * 256
SEVEN_ZIP_CANDIDATES = [
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
]
UNRAR_CANDIDATES = [
    r"C:\Program Files\WinRAR\UnRAR.exe",
    r"C:\Program Files (x86)\WinRAR\UnRAR.exe",
]
SETUP_HINTS = ("setup", "install", "onlinefix", "online-fix", "online_fix", "fix", "patcher", "repack")
SKIP_DIRS = {".", "__macosx", "tools", "redist", "redistributables"}
SKIP_FILES = ("unins", "vcredist", "dxsetup", "ue4prereq", "unitycrashhandler")

SETUP_SIGNATURES = (
    (b"Inno Setup", "inno"),
    (b"InnoSetup", "inno"),
    (b"Nullsoft", "nsis"),
    (b"NSIS", "nsis"),
    (b"7zSFX", "7zsfx"),
    (b"7-Zip SFX", "7zsfx"),
    (b"WinRAR SFX", "rarsfx"),
    (b"SFX module", "rarsfx"),
    (b"InstallShield", "installshield"),
    (b"Smart Install Maker", "sim"),
)

CREATE_NO_WINDOW = 0x08000000

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND),
        ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
        ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wt.LPCWSTR), ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
WM_SETTEXT = 0x000C
BM_CLICK = 0x00F5

NEXT_WORDS = ("next", "\u0434\u0430\u043b\u0435\u0435", "ok", "okay", "install", "\u0443\u0441\u0442\u0430\u043d\u043e\u0432",
              "finish", "\u0433\u043e\u0442\u043e\u0432\u043e", "yes", "\u0434\u0430", "continue", "\u043f\u0440\u043e\u0434\u043e\u043b\u0436")
FOLDER_WORDS = ("folder", "path", "directory", "select", "install", "setup", "\u043f\u0430\u043f\u043a",
                "\u0443\u0441\u0442\u0430\u043d\u043e\u0432", "\u043f\u0443\u0442\u044c", "\u0440\u0430\u0441\u043f\u043e\u043b\u043e\u0436", "\u0432\u044b\u0431\u0435\u0440")


def _window_text(hwnd):
    buffer = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buffer, 512)
    return buffer.value


def _children(hwnd):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def callback(child, _lparam):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, cls, 64)
        found.append((int(child), cls.value.lower(), _window_text(child)))
        return True

    user32.EnumChildWindows(hwnd, callback, 0)
    return found


def _dialogs():
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "#32770":
            found.append(int(hwnd))
        return True

    user32.EnumWindows(callback, 0)
    return found


def _send_key(vk, down=True, ctrl=False):
    if ctrl:
        item = _INPUT(type=1)
        item.u.ki = _KEYBDINPUT(wVk=0x11, wScan=0, dwFlags=0 if down else KEYEVENTF_KEYUP,
                                time=0, dwExtraInfo=None)
        user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))
    flags = 0 if down else KEYEVENTF_KEYUP
    item = _INPUT(type=1)
    item.u.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
    user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))
    time.sleep(0.02)


def _type_unicode(text):
    for char in text:
        for flags in (0x0004, 0x0004 | KEYEVENTF_KEYUP):
            item = _INPUT(type=1)
            item.u.ki = _KEYBDINPUT(wVk=0, wScan=ord(char), dwFlags=flags, time=0,
                                    dwExtraInfo=None)
            user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))
            time.sleep(0.004)


def _fill_dialog(hwnd, game_dir, on_log):
    """Focus the installer's path box, replace its contents, then move on."""
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    children = _children(hwnd)
    edits = [handle for handle, cls, _text in children if "edit" in cls]
    buttons = [(handle, text.strip().lower()) for handle, cls, text in children
               if "button" in cls]

    if edits:
        edit = edits[0]
        user32.SetFocus(edit)
        time.sleep(0.15)
        _send_key(0x11, down=True)          # ctrl down
        _send_key(0x41, down=True)          # a
        _send_key(0x41, down=False)
        _send_key(0x11, down=False)
        _type_unicode(game_dir)
        on_log(f"typed the folder into the installer: {game_dir}")
        time.sleep(0.3)
        _send_key(0x0D)
        return True

    for handle, text in buttons:
        if text in NEXT_WORDS:
            user32.SetFocus(handle)
            _send_key(0x20)
            return True
    _press_enter()
    return False


KEYEVENTF_KEYUP = 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


def _press_enter():
    for flags in (0, KEYEVENTF_KEYUP):
        item = _INPUT(type=1)
        item.u.ki = _KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
        user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_INPUT))
        time.sleep(0.03)


def _auto_answer(game_dir, on_log, timeout=600, stop_after=6):
    deadline = time.time() + timeout
    handled = set()
    while time.time() < deadline:
        for hwnd in _dialogs():
            if hwnd in handled:
                continue
            title = _window_text(hwnd).lower()
            if "onlinefix" in title:
                continue
            handled.add(hwnd)
            if len(handled) > stop_after:
                return
            _fill_dialog(hwnd, game_dir, on_log)
            time.sleep(1.2)
        time.sleep(0.6)


def run_interactive(exe, game_dir, on_log=None, timeout=900):
    """Open the installer visibly, type the folder in, let it finish."""
    on_log = on_log or (lambda _m: None)
    on_log("opening the installer so it can take the folder itself")
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpDirectory = os.path.dirname(exe)
    info.nShow = 1
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise OSError(f"could not start the installer: {ctypes.WinError(error)}")
    threading.Thread(target=_auto_answer, args=(game_dir, on_log, timeout), daemon=True).start()
    kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000))
    code = wt.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return int(code.value)


def snapshot(root, limit=4000):
    seen = set()
    if not root or not os.path.isdir(root):
        return seen
    for base, _dirs, files in os.walk(root):
        for name in files:
            seen.add(os.path.relpath(os.path.join(base, name), root).lower())
            if len(seen) >= limit:
                return seen
    return seen


def is_elevated():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def run_elevated_wait(exe, args, workdir, timeout=1800):
    """Run an installer as administrator (one UAC prompt) and wait for its exit code."""
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040
    info.lpVerb = "runas"
    info.lpFile = "cmd.exe"
    info.lpParameters = f'/c ""{exe}" {args}"'
    info.lpDirectory = workdir
    info.nShow = 1
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise OSError(f"elevation failed: {ctypes.WinError(error)}")
    wait_ms = 0 if timeout is None else int(timeout * 1000)
    kernel32.WaitForSingleObject(info.hProcess, wait_ms)
    code = wt.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return int(code.value)


def human_size(num):
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return f"{num:.1f} GB"


# ---------------------------------------------------------------- download
def download(url, dest_dir, on_progress=None, on_log=None, referer=None):
    on_progress = on_progress or (lambda done, total: None)
    on_log = on_log or (lambda _m: None)
    os.makedirs(dest_dir, exist_ok=True)
    headers = {"User-Agent": site.UA}
    if referer:
        headers["Referer"] = referer
    session = requests.Session()
    with session.get(url, headers=headers, stream=True, timeout=60, allow_redirects=True) as response:
        response.raise_for_status()
        ctype = response.headers.get("Content-Type", "").lower()
        if "text/html" in ctype:
            raise RuntimeError("server returned an HTML page, not a file (link is gated)")
        total = int(response.headers.get("Content-Length") or 0)
        name = ""
        disposition = response.headers.get("Content-Disposition", "")
        if "filename=" in disposition.lower():
            raw = disposition.split("filename=")[-1].strip().strip('";')
            name = unquote(raw)
        if not name:
            name = unquote(os.path.basename(urlparse(response.url).path)) or "download.bin"
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|').strip() or "download.bin"
        target = os.path.join(dest_dir, name)
        if os.path.exists(target):
            target = os.path.join(dest_dir, f"{int(time.time())}_{name}")
        done = 0
        last_emit = 0.0
        with open(target, "wb") as fh:
            for chunk in response.iter_content(CHUNK):
                if not chunk:
                    continue
                fh.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last_emit > 0.08:
                    on_progress(done, total)
                    last_emit = now
        on_progress(done, total or done)
        on_log(f"saved {os.path.basename(target)} ({human_size(done)})")
        return target


def extract(archive, dest_dir, on_log=None):
    on_log = on_log or (lambda _m: None)
    os.makedirs(dest_dir, exist_ok=True)
    low = archive.lower()
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive) as zf:
                root = os.path.abspath(dest_dir)
                for member in zf.infolist():
                    target = os.path.abspath(os.path.join(dest_dir, member.filename))
                    if not target.startswith(root):
                        raise RuntimeError("archive contains an unsafe path")
                zf.extractall(dest_dir)
            on_log("unpacked zip")
            return dest_dir
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"corrupt zip: {exc}") from exc
    seven = find_tool(SEVEN_ZIP_CANDIDATES, "7z.exe")
    if seven:
        on_log("unpacking with 7-Zip")
        result = subprocess.run([seven, "x", "-y", f"-o{dest_dir}", archive],
                                capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if result.returncode != 0:
            raise RuntimeError(f"7z failed: {result.stderr.strip()[:300]}")
        return dest_dir
    unrar = find_tool(UNRAR_CANDIDATES, "unrar.exe")
    if unrar and low.endswith(".rar"):
        on_log("unpacking with UnRAR")
        result = subprocess.run([unrar, "x", "-o+", archive, dest_dir + os.sep],
                                capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if result.returncode != 0:
            raise RuntimeError(f"unrar failed: {result.stderr.strip()[:300]}")
        return dest_dir
    raise RuntimeError("no extractor for this archive (install 7-Zip or WinRAR)")


def find_tool(explicit_paths, exe_name):
    for path in explicit_paths:
        if os.path.isfile(path):
            return path
    return shutil.which(exe_name)


def asset_path(name):
    """Resolve a bundled file from the source tree or a PyInstaller build."""
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        candidate = os.path.join(frozen, "assets", name)
        if os.path.isfile(candidate):
            return candidate
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "assets", name)


def aria2_path():
    bundled = asset_path("aria2c.exe")
    if os.path.isfile(bundled):
        return bundled
    return shutil.which("aria2c") or ""


def package_root(folder):
    entries = [e for e in os.scandir(folder)]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0].path
    return folder


def download_torrent(torrent, dest_dir, on_log=None, on_progress=None,
                     idle_timeout=900, max_seconds=6 * 3600):
    """Pull a .torrent with the bundled aria2 client, reporting percent done."""
    on_log = on_log or (lambda _m: None)
    on_progress = on_progress or (lambda done, total: None)
    client = aria2_path()
    if not client:
        raise RuntimeError("aria2c is missing from the package")
    os.makedirs(dest_dir, exist_ok=True)
    command = [
        client,
        "--torrent-file", os.path.abspath(torrent),
        "--dir", os.path.abspath(dest_dir),
        "--seed-time=0",
        "--continue=true",
        "--file-allocation=none",
        "--max-connection-per-server=8",
        "--bt-stop-timeout=300",
        "--summary-interval=5",
        "--console-log-level=notice",
        "--show-console-readout=true",
        "--download-result=hide",
        "--auto-file-renaming=false",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace",
                               creationflags=CREATE_NO_WINDOW)
    started = time.time()
    last_change = time.time()
    last_percent = -1
    last_logged = 0
    try:
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            percent = None
            marker = line.find("(")
            if "%" in line:
                chunk = line[: line.find("%")]
                digits = ""
                for ch in reversed(chunk):
                    if ch.isdigit():
                        digits = ch + digits
                    else:
                        break
                if digits:
                    percent = int(digits)
            if percent is not None and percent != last_percent:
                last_percent = percent
                last_change = time.time()
                on_progress(percent / 100.0, 1.0)
            if "ERR" in line or "error" in line.lower():
                on_log(line[:160])
            if time.time() - last_logged > 20:
                last_logged = time.time()
                if last_percent >= 0:
                    on_log(f"torrent {last_percent}% ({int(time.time() - started)}s)")
            if time.time() - started > max_seconds:
                raise RuntimeError("torrent download ran past the time limit")
            if last_percent >= 0 and time.time() - last_change > idle_timeout:
                raise RuntimeError("torrent stalled - no peers responding")
        process.wait(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
    if process.returncode not in (0, None):
        raise RuntimeError(f"aria2 exited with {process.returncode}")
    on_progress(1.0, 1.0)
    on_log("torrent finished")
    return dest_dir


def find_setup(root):
    best = None
    best_rank = -1
    for base, _dirs, files in os.walk(root):
        depth = base[len(root):].count(os.sep)
        for name in files:
            if not name.lower().endswith(".exe"):
                continue
            low = name.lower()
            if any(bad in low for bad in ("unins", "vcredist", "dxsetup")):
                continue
            rank = 10 if any(hint in low for hint in SETUP_HINTS) else 0
            rank += max(0, 3 - depth)
            if rank > best_rank:
                best_rank = rank
                best = os.path.join(base, name)
    return best


# ---------------------------------------------------------------- installer types
def detect_setup_type(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024 * 1024)
            if os.path.getsize(path) > 4 * 1024 * 1024:
                fh.seek(-256 * 1024, os.SEEK_END)
                head += fh.read()
    except OSError:
        return "unknown"
    for marker, kind in SETUP_SIGNATURES:
        if marker in head:
            return kind
    return "unknown"


def silent_arguments(kind, game_dir):
    """Command line that installs without a single window or question."""
    if not game_dir:
        return None
    if kind == "inno":
        return f'/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCANCEL /SP- /DIR="{game_dir}"'
    if kind == "nsis":
        return f"/S /D={game_dir}"
    if kind == "7zsfx":
        return f'-y -gm2 -o"{game_dir}"'
    if kind == "rarsfx":
        return f'-s -y -d"{game_dir}"'
    if kind == "sim":
        return f'/VERYSILENT /DIR="{game_dir}"'
    return None


# ---------------------------------------------------------------- hidden process
def is_writable(folder):
    probe = os.path.join(folder, ".oft_write_test")
    try:
        with open(probe, "wb") as fh:
            fh.write(b"1")
        os.remove(probe)
        return True
    except OSError:
        return False


def run_hidden(cmdline, timeout=600, workdir=None):
    """Run a command line with no window at all and wait for it."""
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0  # SW_HIDE
    process = subprocess.Popen(cmdline, cwd=workdir, shell=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               stdin=subprocess.DEVNULL, startupinfo=startup,
                               creationflags=CREATE_NO_WINDOW)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        return -9


# ---------------------------------------------------------------- payload copy
def copy_tree(src_root, game_dir, on_log=None, skip_paths=()):
    """Mirror everything the package carries into the game folder."""
    on_log = on_log or (lambda _m: None)
    if not game_dir or not os.path.isdir(game_dir):
        return 0
    root = os.path.abspath(src_root)
    skipped = {os.path.abspath(p).lower() for p in skip_paths if p}
    copied = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        for name in files:
            source = os.path.join(base, name)
            low = name.lower()
            if os.path.abspath(source).lower() in skipped:
                continue
            if low.endswith(".exe") and any(bad in low for bad in SKIP_FILES):
                continue
            relative = os.path.relpath(source, root)
            target = os.path.join(game_dir, relative)
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(source, target)
                copied += 1
            except OSError as exc:
                on_log(f"copy failed {relative}: {exc}")
    if copied:
        on_log(f"copied {copied} file(s) into the game folder")
    return copied


# ---------------------------------------------------------------- ghost install
def ghost_install(setup, game_dir, on_log=None, workdir=None, timeout=600, payload_copied=0,
                  interactive_fallback=True):
    """Run the package installer with the game folder supplied - silently when the
    builder allows it, otherwise by opening it and filling the path field."""
    on_log = on_log or (lambda _m: None)
    if not setup or not os.path.isfile(setup):
        on_log("no installer in the package - files were copied directly")
        return {"ran": False, "kind": "none", "code": None, "mode": "copy-only"}
    if not game_dir or not os.path.isdir(game_dir):
        on_log("no game folder to target - package files were copied only", "warn")
        return {"ran": False, "kind": "none", "code": None, "mode": "no-folder"}

    before = snapshot(game_dir)
    kind = detect_setup_type(setup)
    args = silent_arguments(kind, game_dir)
    on_log(f"installer: {os.path.basename(setup)} [{kind}]")

    if not args:
        if not interactive_fallback:
            on_log(f"{kind} installers cannot run headless", "warn")
            return {"ran": False, "kind": kind, "code": None, "mode": "copy-only"}
        on_log("no silent switches for this one - opening it with the folder ready")
        code = run_interactive(setup, game_dir, on_log, timeout=timeout)
        added = len(snapshot(game_dir) - before)
        on_log(f"installer finished (code {code}), {added} new file(s)", "ok" if added else "warn")
        return {"ran": added > 0, "kind": kind, "code": code, "mode": "interactive"}

    cmdline = f'"{setup}" {args}'
    on_log(f"running hidden: {args}")
    started = time.time()
    try:
        code = run_hidden(cmdline, timeout=timeout, workdir=workdir or game_dir)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740 or "requires elevation" in str(exc):
            if is_elevated():
                on_log("elevated session but the installer still refused", "warn")
                return {"ran": False, "kind": kind, "code": None, "mode": "failed"}
            on_log("installer needs admin - one Windows prompt, then it runs hidden", "warn")
            try:
                code = run_elevated_wait(setup, args, workdir or game_dir, timeout=1800)
            except OSError as inner:
                on_log(f"elevated launch failed: {inner}", "warn")
                return {"ran": False, "kind": kind, "code": None, "mode": "failed"}
        else:
            on_log(f"hidden launch failed: {exc}", "warn")
            return {"ran": False, "kind": kind, "code": None, "mode": "failed"}
    elapsed = time.time() - started
    added = len(snapshot(game_dir) - before)
    on_log(f"installer exited with code {code} after {elapsed:.0f}s, {added} new file(s)")

    if code in (0, 3010) and (added or payload_copied):
        return {"ran": True, "kind": kind, "code": code, "mode": "silent"}

    if interactive_fallback and added == 0:
        on_log("silent run changed nothing - opening the installer so it can take the path",
               "warn")
        code2 = run_interactive(setup, game_dir, on_log, timeout=timeout)
        added2 = len(snapshot(game_dir) - before)
        on_log(f"open installer finished (code {code2}), {added2} new file(s)",
               "ok" if added2 else "warn")
        if added2:
            return {"ran": True, "kind": kind, "code": code2, "mode": "interactive"}
        return {"ran": False, "kind": kind, "code": code2, "mode": "failed"}

    if payload_copied:
        on_log("installer reported an error, package files were already copied", "warn")
        return {"ran": False, "kind": kind, "code": code, "mode": "copy-only"}
    return {"ran": False, "kind": kind, "code": code, "mode": "failed"}


# ---------------------------------------------------------------- after install
GAME_EXE_BLOCK = ("unins", "setup", "install", "vcredist", "dxsetup", "crash", "report",
                  "ue4prereq", "unitycrashhandler", "dotnet", "redist")


def find_game_exe(game_dir, game_name=""):
    if not game_dir or not os.path.isdir(game_dir):
        return ""
    candidates = []
    for base, dirs, files in os.walk(game_dir):
        depth = base[len(game_dir):].count(os.sep)
        if depth > 2:
            dirs[:] = []
            continue
        for name in files:
            low = name.lower()
            if not low.endswith(".exe") or any(bad in low for bad in GAME_EXE_BLOCK):
                continue
            full = os.path.join(base, name)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            score = size
            stem = os.path.splitext(low)[0]
            if game_name:
                tokens = [t for t in game_name.lower().replace(":", " ").split() if len(t) > 2]
                if any(token in stem for token in tokens):
                    score += 50 * 1024 * 1024
            candidates.append((score, full))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][1]


def launch_exe(exe, on_log=None):
    on_log = on_log or (lambda _m: None)
    if not exe or not os.path.isfile(exe):
        raise RuntimeError("no executable to launch")
    subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True)
    on_log(f"launched {os.path.basename(exe)}")
    return True


def free_space(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0
