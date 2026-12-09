import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.ui import run


def _relaunch_elevated():
    """The installer writes into the game folder, so it has to be admin. Asking
    once at launch is what makes every install after it invisible - an elevated
    parent can drive an elevated wizard, a plain one cannot even read its window."""
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return None
    except Exception:  # noqa: BLE001 - no shell32 means nothing to elevate
        return None
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, sys.argv[1:]
    else:
        exe, args = sys.executable, [os.path.abspath(sys.argv[0])] + sys.argv[1:]
    params = " ".join(f'"{item}"' for item in args)
    code = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params,
                                               os.getcwd(), 1)
    if code == 1223:          # ERROR_CANCELLED - the person said no to the prompt
        return False
    return code if code > 32 else False


if __name__ == "__main__":
    launched = _relaunch_elevated()
    if launched in (None, False):
        run()
    sys.exit(0)
