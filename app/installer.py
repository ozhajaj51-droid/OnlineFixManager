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


def is_elevated():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def run_elevated_wait(cmdline, workdir, timeout=1800):
    """Run a command as administrator (one UAC prompt) and wait for its exit code."""
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040
    info.lpVerb = "runas"
    info.lpFile = "cmd.exe"
    info.lpParameters = f'/c "{cmdline}"'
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
def ghost_install(setup, game_dir, on_log=None, workdir=None, timeout=600, payload_copied=0):
    """Install the package with nothing on screen: silent flags, hidden process."""
    on_log = on_log or (lambda _m: None)
    if not setup or not os.path.isfile(setup):
        on_log("no installer in the package - files were copied directly")
        return {"ran": False, "kind": "none", "code": None, "mode": "copy-only"}
    if not game_dir or not os.path.isdir(game_dir):
        on_log("no game folder to target - package files were copied only", "warn")
        return {"ran": False, "kind": "none", "code": None, "mode": "no-folder"}

    kind = detect_setup_type(setup)
    args = silent_arguments(kind, game_dir)
    on_log(f"installer: {os.path.basename(setup)} [{kind}]")
    if not args:
        on_log(f"{kind} installers cannot run headless - package files were copied instead")
        return {"ran": False, "kind": kind, "code": None, "mode": "copy-only"}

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
                code = run_elevated_wait(f'""{setup}"" {args}', workdir or game_dir,
                                         timeout=1800)
            except OSError as inner:
                on_log(f"elevated launch failed: {inner}", "warn")
                return {"ran": False, "kind": kind, "code": None, "mode": "failed"}
        else:
            on_log(f"hidden launch failed: {exc}", "warn")
            return {"ran": False, "kind": kind, "code": None, "mode": "failed"}
    elapsed = time.time() - started
    on_log(f"installer exited with code {code} after {elapsed:.0f}s")

    if code in (0, 3010):
        return {"ran": True, "kind": kind, "code": code, "mode": "silent"}
    if payload_copied:
        on_log("silent installer returned an error, files were already copied", "warn")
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
