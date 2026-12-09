import json
import os

APP_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "OnlineFixTool")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
DOWNLOAD_DIR = os.path.join(APP_DIR, "downloads")
WORK_DIR = os.path.join(APP_DIR, "work")
CACHE_DIR = os.path.join(APP_DIR, "cache")
LOG_PATH = os.path.join(APP_DIR, "activity.log")

DEFAULTS = {
    "download_dir": DOWNLOAD_DIR,
    "last_install_dir": "",
    "auto_run_setup": True,
    "auto_answer_folder": False,
    "ghost_install": True,
    "auto_launch": True,
    "check_updates": True,
    "auto_install_updates": True,
    "silent_setup_flags": True,
    "elevate": True,
    "copy_leftovers": True,
    "geometry": "1460x900",
}


def ensure_dirs():
    for d in (APP_DIR, DOWNLOAD_DIR, WORK_DIR, CACHE_DIR):
        os.makedirs(d, exist_ok=True)


def load():
    ensure_dirs()
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            for key, value in stored.items():
                if key in DEFAULTS:
                    cfg[key] = value
    except (OSError, ValueError):
        pass
    return cfg


def save(cfg):
    ensure_dirs()
    clean = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)
