"""`msmd update`: update MSMD the same way it was installed.

Your API key and model choice live in your settings folder (%APPDATA%\\MSMD on
Windows), outside the install, so updating never touches them.

  installed with the one-line installer or uv  ->  uv tool upgrade msmd-ai
  installed with pipx                          ->  pipx upgrade msmd-ai
  a git copy of the source code                ->  git pull
  installed with pip                           ->  pip install --upgrade msmd-ai

It runs in the same terminal. Windows can't replace a program or library that's
in use, but this command only loads .py files, which can be. With uv only MSMD
itself is reinstalled, not libraries that another MSMD window may be using, and
then the msmd command is set up again (see launcher.py), because uv may bring
back msmd.exe.
"""

import contextlib
import os
import shutil
import subprocess
import sys

from . import __version__, background

PACKAGE = "msmd-ai"
SOURCE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def install_kind():
    """How this copy of MSMD was installed: "uv", "pipx", "git" or "pip"."""
    if os.path.exists(os.path.join(sys.prefix, "uv-receipt.toml")):
        return "uv"
    if "pipx" in sys.prefix.lower().replace("\\", "/").split("/"):
        return "pipx"
    if os.path.isdir(os.path.join(SOURCE_DIR, ".git")):
        return "git"
    return "pip"


def find_uv():
    found = shutil.which("uv")
    if found:
        return found
    home = os.path.expanduser("~")
    for path in (os.path.join(home, ".local", "bin", "uv.exe"),
                 os.path.join(home, ".local", "bin", "uv"),
                 os.path.join(home, ".cargo", "bin", "uv.exe")):
        if os.path.exists(path):
            return path
    return None


def update_command(kind):
    """The command that updates MSMD, as a list, or None if a tool is missing."""
    if kind == "uv":
        uv = find_uv()
        return [uv, "tool", "upgrade", PACKAGE, "--reinstall-package", PACKAGE] if uv else None
    if kind == "pipx":
        pipx = shutil.which("pipx")
        return [pipx, "upgrade", PACKAGE] if pipx else [sys.executable, "-m", "pipx", "upgrade", PACKAGE]
    if kind == "git":
        git = shutil.which("git")
        return [git, "-C", SOURCE_DIR, "pull", "--ff-only"] if git else None
    return [sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE]


def _run(command, **options):
    """Run a command quietly. Returns (exit code, everything it printed)."""
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", **options)
    except OSError as e:
        return 1, str(e)
    return result.returncode, result.stdout.strip()


@contextlib.contextmanager
def without_background():
    """Close the MSMD in the background, as it would keep files in use and run
    the old version, and start it again afterwards."""
    try:
        was_running = background.stop()
    except Exception:
        was_running = False
    try:
        yield
    finally:
        if was_running:
            background.start()


def _folder():
    """Where to run Python so that it finds the installed MSMD. It looks for msmd
    in the current folder first, and the user may be in one that has another
    copy of it."""
    return SOURCE_DIR if install_kind() == "git" else os.path.dirname(sys.executable)


def installed_version():
    """Ask the installed MSMD, in a new Python: this one still has the old code
    loaded. Returns (exit code, its version or what went wrong)."""
    code, output = _run([sys.executable, "-m", "msmd", "version"], cwd=_folder())
    return code, output.split()[-1] if code == 0 and output else output


def update():
    """Run `msmd update`. Returns the exit code."""
    # Once the files are replaced, everything about the new version runs in a
    # new Python: this one still has the old code loaded.
    kind = install_kind()
    command = update_command(kind)
    if command is None:
        print(f"Can't update: {'uv' if kind == 'uv' else 'git'} wasn't found on this computer.")
        if kind == "uv":
            print("Run the one-line installer again instead.")
        return 1

    print("Updating MSMD...", flush=True)
    with without_background():
        return _update(kind, command)


def _update(kind, command):
    """The part of update() that changes things. Returns the exit code."""
    code, output = _run(command)
    if code == 0 and kind == "uv":
        code, output = _run([sys.executable, "-m", "msmd", "install-launcher"], cwd=_folder())
    if code == 0 and kind == "git":
        code, output = _run([sys.executable, "-m", "pip", "install", "-q", "-r",
                             os.path.join(SOURCE_DIR, "requirements.txt")])
    if code == 0:
        code, output = installed_version()
    if code != 0:
        print(output)
        print("The update failed (see above). Close every other MSMD window and try again.")
        return code
    version = output
    if version == __version__:
        print(f"You already have the newest version, {version}.")
    else:
        print(f"Updated to {version}")
    return 0
