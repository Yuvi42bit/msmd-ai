"""Makes the `msmd` command start through Python (Windows, installed with uv).

uv creates a small msmd.exe on each PC. It isn't signed, so Windows' Smart App
Control can block it ("An Application Control policy has blocked this file").
This puts an msmd.cmd next to it that starts MSMD with Python instead, and
removes msmd.exe, which would otherwise be picked first.

The installer and `msmd update` run it, always with Python itself:

    python -I -m msmd install-launcher
"""

import os
import subprocess
import sys


def launcher_text(python, appdata=None):
    """What msmd.cmd holds. A path inside %APPDATA% is written that way, so
    user names with accents or other special letters work too."""
    if appdata and python.lower().startswith(appdata.lower().rstrip("\\") + "\\"):
        python = "%APPDATA%" + python[len(appdata.rstrip("\\")):]
    else:
        python = python.replace("%", "%%")
    # The failing goto ends the batch file before Python starts (npm's
    # launchers do the same). Without it, Ctrl+C asks "Terminate batch job?".
    # -I: always run the installed MSMD, even in a folder with a copy of its source.
    return ("@echo off\r\n"
            f'goto #_undefined_# 2>NUL || title MSMD & "{python}" -I -m msmd %*\r\n')


def install_launcher(bin_dir, python=None):
    """Write msmd.cmd in bin_dir and remove msmd.exe. Returns msmd.cmd's path."""
    path = os.path.join(bin_dir, "msmd.cmd")
    text = launcher_text(python or sys.executable, os.environ.get("APPDATA"))
    # cmd reads batch files in the console's OEM code page.
    with open(path, "w", encoding="oem" if sys.platform == "win32" else "utf-8", newline="") as f:
        f.write(text)
    try:
        os.remove(os.path.join(bin_dir, "msmd.exe"))
    except FileNotFoundError:
        pass
    return path


def launcher_command():
    """`msmd install-launcher`. Returns the exit code."""
    from .updater import find_uv, install_kind

    if sys.platform != "win32" or install_kind() != "uv":
        print("Nothing to do: this is only for MSMD installed with uv on Windows.")
        return 0
    uv = find_uv()
    if uv is None:
        print("Can't set up the msmd command: uv wasn't found.")
        return 1
    try:
        bin_dir = subprocess.run([uv, "tool", "dir", "--bin"], capture_output=True, text=True,
                                 encoding="utf-8", check=True).stdout.strip()
        path = install_launcher(bin_dir)
    except (OSError, UnicodeError, subprocess.CalledProcessError) as e:
        print(f"Couldn't set up the msmd command: {e}")
        print("Close every MSMD window and try again.")
        return 1
    print(f"The msmd command starts through Python: {path}")
    return 0
