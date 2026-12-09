import os
import re
import string
import winreg
from dataclasses import dataclass

NON_WORD = re.compile(r"[^a-z0-9]+")
STOPWORDS = {"the", "a", "an", "of", "and", "edition", "goty", "repack", "game", "pc"}
DRIVE_ROOTS = ["C:", "D:", "E:", "F:", "G:"]
COMMON_SUBPATHS = [r"Games", r"Games\Steam", r"Program Files (x86)\Steam\steamapps\common",
                   r"Program Files\Steam\steamapps\common", r"XboxGames"]


@dataclass
class Install:
    name: str
    path: str
    source: str
    score: float = 0.0
    exe: str = ""


def normalize(text):
    return NON_WORD.sub(" ", (text or "").lower()).strip()


def tokens(text):
    return {t for t in normalize(text).split() if t and t not in STOPWORDS and len(t) > 1}


def similarity(query, candidate):
    a, b = tokens(query), tokens(candidate)
    if not a or not b:
        return 0.0
    overlap = len(a & b) / max(len(a), 1)
    contained = 1.0 if (normalize(query) and normalize(query) in normalize(candidate)) else 0.0
    return round(overlap * 0.7 + contained * 0.3, 3)


def _registry_value(root, path, name):
    try:
        with winreg.OpenKey(root, path, 0, winreg.KEY_READ) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def steam_libraries():
    paths = []
    for root, key_path in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                           (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
        steam_path = _registry_value(root, key_path, "SteamPath") or _registry_value(root, key_path, "InstallPath")
        if steam_path and os.path.isdir(steam_path):
            paths.append(steam_path)
            vdf = os.path.join(steam_path, "steamapps", "libraryfolders.vdf")
            if os.path.isfile(vdf):
                try:
                    with open(vdf, "r", encoding="utf-8", errors="ignore") as fh:
                        for line in fh:
                            match = re.search(r'"path"\s+"([^"]+)"', line, re.I)
                            if match:
                                paths.append(match.group(1).replace("\\\\", "\\"))
                except OSError:
                    pass
    unique = []
    seen = set()
    for path in paths:
        key = os.path.normcase(os.path.normpath(path))
        if key in seen or not os.path.isdir(path):
            continue
        seen.add(key)
        unique.append(path)
    return unique


def steam_games():
    found = []
    for library in steam_libraries():
        common = os.path.join(library, "steamapps", "common")
        if not os.path.isdir(common):
            continue
        try:
            for entry in os.scandir(common):
                if entry.is_dir():
                    found.append(Install(entry.name, entry.path, "steam"))
        except OSError:
            continue
    return found


UNINSTALL_KEYS = [
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
]


def installed_apps():
    found = []
    for root, key_path in UNINSTALL_KEYS:
        try:
            with winreg.OpenKey(root, key_path, 0, winreg.KEY_READ) as parent:
                count = winreg.QueryInfoKey(parent)[0]
                for index in range(count):
                    try:
                        sub_name = winreg.EnumKey(parent, index)
                        with winreg.OpenKey(parent, sub_name) as sub:
                            display = None
                            location = None
                            for value_name in ("DisplayName", "InstallLocation", "DisplayIcon"):
                                try:
                                    value = winreg.QueryValueEx(sub, value_name)[0]
                                except OSError:
                                    continue
                                if value_name == "DisplayName":
                                    display = value
                                elif value_name == "InstallLocation":
                                    location = value
                                elif not location and value:
                                    location = os.path.dirname(value.strip('"'))
                            if display and location and os.path.isdir(location):
                                found.append(Install(display, location, "registry"))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def scan_common_roots():
    found = []
    for drive in DRIVE_ROOTS:
        for sub in COMMON_SUBPATHS:
            base = os.path.join(drive + os.sep, sub)
            if not os.path.isdir(base):
                continue
            try:
                for entry in os.scandir(base):
                    if entry.is_dir():
                        found.append(Install(entry.name, entry.path, "disk"))
            except OSError:
                continue
    return found


def biggest_exe(path, limit=4000):
    best = ("", -1)
    seen = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            if not name.lower().endswith(".exe"):
                continue
            seen += 1
            if seen > limit:
                return best[0]
            full = os.path.join(root, name)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            low = name.lower()
            if any(bad in low for bad in ("unins", "setup", "redist", "vcredist", "dxsetup", "crashreport")):
                continue
            if size > best[1]:
                best = (full, size)
    return best[0]


DEEP_SKIP = {"windows", "programdata", "$recycle.bin", "system volume information",
             "appdata", "node_modules", "python312", "python311", "python313",
             "windowsapps", "microsoft", "nvidia", "installer", "temp", "tmp"}


def deep_find(game_title, budget_seconds=25, max_dirs=25000):
    """Last-resort scan: look a few levels deep on every drive for a matching folder."""
    import time
    deadline = time.time() + budget_seconds
    best = None
    visited = 0
    queue = []
    for drive in DRIVE_ROOTS:
        root = drive + os.sep
        if os.path.isdir(root):
            queue.append((root, 0))
    while queue and time.time() < deadline and visited < max_dirs:
        folder, depth = queue.pop(0)
        if depth > 5:
            continue
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            visited += 1
            lowered = entry.name.strip().lower()
            if lowered in DEEP_SKIP or lowered.startswith("$"):
                continue
            score = similarity(game_title, entry.name)
            if score >= 0.6 and (best is None or score > best.score):
                exe = biggest_exe(entry.path, limit=300)
                if exe:
                    best = Install(entry.name, entry.path, "disk scan", score)
                    best.exe = exe
                    if score >= 0.85:
                        return [best]
                    continue
            queue.append((entry.path, depth + 1))
    if best:
        best.exe = biggest_exe(best.path)
        return [best]
    return []


SCAFFOLDING = {"steam controller configs", "steamworks shared", "steam library",
              "steamworks common redistributables", "steamvr", "proton"}


def find_installs(game_title, min_score=0.3):
    candidates = steam_games() + installed_apps() + scan_common_roots()
    scored = []
    seen_paths = set()
    for item in candidates:
        key = os.path.normcase(os.path.normpath(item.path))
        if key in seen_paths or item.name.strip().lower() in SCAFFOLDING:
            continue
        seen_paths.add(key)
        item.score = similarity(game_title, item.name)
        if item.score >= min_score:
            scored.append(item)
    scored.sort(key=lambda i: (-i.score, i.name.lower()))
    for item in scored[:8]:
        item.exe = biggest_exe(item.path)
    return scored[:8]
