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


WM_GETTEXT = 0x000D
SMTO_ABORTIFHUNG = 0x0002

# explicit prototypes: an unchecked LPARAM truncates a 64-bit pointer
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_void_p,
                                       wt.UINT, wt.UINT,
                                       ctypes.POINTER(ctypes.c_size_t)]


def _window_text(hwnd):
    """WM_GETTEXT, not GetWindowText: the caption of another process's *control*
    is only readable through the message, and a hung installer must not block us."""
    buffer = ctypes.create_unicode_buffer(1024)
    result = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, 1024,
                                    ctypes.cast(buffer, ctypes.c_void_p),
                                    SMTO_ABORTIFHUNG, 500, ctypes.byref(result))
    if ok and buffer.value:
        return buffer.value
    user32.GetWindowTextW(hwnd, buffer, 1024)
    return buffer.value


def _children(hwnd):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(child, _lparam):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, cls, 64)
        found.append((int(child), cls.value.lower(), _window_text(child)))
        return True

    user32.EnumChildWindows(hwnd, callback, 0)
    return found


def _dialogs():
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lparam):
        # hidden dialogs count too: the wizard is driven by messages, never by input,
        # so it can stay off screen while it installs
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "#32770":
            found.append(int(hwnd))
        return True

    user32.EnumWindows(callback, 0)
    return found


VK_RETURN = 0x0D
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
STILL_ACTIVE = 259
SW_HIDE = 0

SWP_HIDEWINDOW = 0x0080
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
GW_OWNER = 4

SKIP_WORDS = ("back", "\u043d\u0430\u0437\u0430\u0434", "cancel", "\u043e\u0442\u043c\u0435\u043d\u0430",
              "abort", "exit", "\u0432\u044b\u0445\u043e\u0434")
YES_WORDS = ("yes", "\u0434\u0430", "ok", "\u043e\u043a", "\u043e\u043a\u0435\u0439")


def _window_pid(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _visible(hwnd):
    return bool(user32.IsWindowVisible(hwnd))


def _enabled(hwnd):
    return bool(user32.IsWindowEnabled(hwnd))


def _buttons(hwnd):
    return [(handle, text.strip().lower()) for handle, cls, text in _children(hwnd)
            if "button" in cls and _enabled(handle)]


def _click(handle):
    return bool(user32.SendMessageW(handle, BM_CLICK, 0, None))


def _set_text(handle, value):
    """Write the folder into an edit box and confirm the control took it."""
    payload = ctypes.create_unicode_buffer(value)
    user32.SendMessageW(handle, WM_SETTEXT, 0, ctypes.cast(payload, ctypes.c_void_p))
    buffer = ctypes.create_unicode_buffer(1024)
    user32.SendMessageTimeoutW(handle, WM_GETTEXT, 1024,
                               ctypes.cast(buffer, ctypes.c_void_p),
                               SMTO_ABORTIFHUNG, 500, None)
    got = buffer.value.strip().rstrip("\\/").lower()
    return got == value.strip().rstrip("\\/").lower()


def _post_enter(hwnd):
    # posted, not injected: no foreground rights needed, so it works across integrity levels
    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_RETURN, 0)
    user32.PostMessageW(hwnd, WM_KEYUP, VK_RETURN, 0)


def _page_signature(hwnd):
    parts = [cls + ":" + text for _h, cls, text in _children(hwnd)]
    return "|".join(parts)[:4000]


def _drive(hwnd, game_dir):
    """Fill any path box on this page, then advance it. Returns what it did."""
    edits = [handle for handle, cls, _t in _children(hwnd)
             if "edit" in cls and _enabled(handle)]
    filled = False
    for edit in edits:
        if _set_text(edit, game_dir):
            filled = True
    buttons = _buttons(hwnd)
    usable = [(handle, text) for handle, text in buttons
              if text and not any(word in text for word in SKIP_WORDS)]
    for handle, text in usable:
        if any(word in text for word in NEXT_WORDS):
            _click(handle)
            return ("filled the path and clicked '%s'" if filled else "clicked '%s'") % text
    for handle, text in usable:
        if any(word in text for word in YES_WORDS):
            _click(handle)
            return ("filled the path and answered '%s'" if filled else "answered '%s'") % text
    _post_enter(hwnd)
    return "filled the path and pressed enter" if filled else "pressed enter"


TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG),
                ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]


def process_tree(root_pid):
    """Every pid the installer spawned - some builders unpack themselves into %TEMP%
    and re-launch, and those copies own the windows we have to drive."""
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    invalid = ctypes.c_void_p(-1).value
    if not snapshot or snapshot == invalid:
        return {root_pid}
    table = {}
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
        while True:
            table[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    kernel32.CloseHandle(snapshot)

    family = {root_pid}
    for _ in range(6):                      # depth guard, not a hop limit guess
        added = {pid for pid, parent in table.items()
                 if parent in family and pid not in family}
        if not added:
            break
        family |= added
    return family


def _launch_installer(exe, elevated, args="", workdir=None):
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040          # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas" if elevated else "open"
    info.lpFile = exe
    info.lpParameters = args or None
    info.lpDirectory = workdir or os.path.dirname(exe)
    info.nShow = SW_HIDE
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise OSError(f"could not start the installer: {ctypes.WinError(error)}")
    return info.hProcess


def _exit_state(handle):
    code = wt.DWORD()
    if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
        return False, -1
    return code.value == STILL_ACTIVE, int(code.value)


def _dir_weight(root, since=0.0):
    """How much the installer has written into the folder - bytes, not just names -
    counting only entries touched since it started, so a pre-existing library
    cannot mask a slow copy."""
    weight = 0
    if not root or not os.path.isdir(root):
        return 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            try:
                stat = os.stat(os.path.join(base, name))
            except OSError:
                continue
            if stat.st_mtime >= since:
                weight += 1 + stat.st_size // (1024 * 1024)
    return weight


def run_interactive(exe, game_dir, on_log=None, timeout=900, stall_after=180, args="",
                    workdir=None):
    """Open the installer and hand it the game folder: fill the path box, click
    through every page, and stop it if it sits still. Bounded on every axis so the
    app can never hang waiting for a wizard."""
    on_log = on_log or (lambda _m: None)
    elevated_session = is_elevated()
    on_log("opening the installer with admin rights already in hand" if elevated_session
           else "opening the installer - windows will ask once for admin")
    handle = _launch_installer(exe, not elevated_session, args, workdir)
    pid = int(kernel32.GetProcessId(handle))
    hint = "".join(ch for ch in os.path.splitext(os.path.basename(exe))[0].lower()
                   if ch.isalnum())[:12]
    started = time.time()
    deadline = started + timeout
    weight = _dir_weight(game_dir, since=started)
    signature, changed_at = "", time.time()
    driven = {}
    code = 0

    while True:
        alive, exit_code = _exit_state(handle)
        if not alive:
            code = exit_code
            break
        if time.time() > deadline:
            on_log("the installer would not close - stopping it so the install can finish",
                   "warn")
            kernel32.TerminateProcess(handle, 1)
            code = -1
            break

        owned = process_tree(pid)
        windows = []
        for hwnd in _dialogs():
            owner = _window_pid(hwnd)
            if owner in owned:
                windows.append(hwnd)
            else:
                title = "".join(ch for ch in _window_text(hwnd).lower() if ch.isalnum())
                if hint and hint in title:
                    windows.append(hwnd)  # the builder detached from its parent

        current = signature
        for hwnd in windows:
            page_signature = _page_signature(hwnd)
            current = f"{hwnd}|{hash(page_signature)}"
            if driven.get(hwnd) == page_signature:
                continue          # same page, already answered - let the installer work
            driven[hwnd] = page_signature
            on_log("installer page: " + _drive(hwnd, game_dir))
            time.sleep(0.4)
        if not windows:
            current = f"waiting|{weight}"

        grown = _dir_weight(game_dir, since=started)
        if current != signature or grown != weight:
            signature, weight, changed_at = current, grown, time.time()
        elif time.time() - changed_at > stall_after:
            on_log("the installer stopped reacting - closing it", "warn")
            kernel32.TerminateProcess(handle, 1)
            code = -1
            break
        time.sleep(1.0)

    kernel32.CloseHandle(handle)
    return code

def snapshot(root, limit=4000):
    """Files by path with size and mtime - an overwritten file is a change too."""
    seen = set()
    if not root or not os.path.isdir(root):
        return seen
    for base, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(base, name)
            try:
                stat = os.stat(full)
            except OSError:
                continue
            seen.add(f"{os.path.relpath(full, root).lower()}:{stat.st_size}:{int(stat.st_mtime)}")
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
def _try_interactive(setup, game_dir, on_log, timeout, workdir):
    """run_interactive, but a refused elevation is a result, not a crash."""
    try:
        return run_interactive(setup, game_dir, on_log, timeout=timeout, workdir=workdir)
    except OSError as exc:
        on_log(f"could not open the installer: {exc}", "warn")
        return None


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
        code = _try_interactive(setup, game_dir, on_log, timeout, workdir)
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
        code2 = _try_interactive(setup, game_dir, on_log, timeout, workdir)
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
