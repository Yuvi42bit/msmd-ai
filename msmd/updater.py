"""`msmd update`: update MSMD the same way it was installed.

Your API key is kept: it lives in API-key.txt in your settings folder
(%APPDATA%\\MSMD on Windows), outside the install, so updating never touches it.

  installed with the one-line installer or uv  ->  uv tool upgrade msmd-ai
  installed with pipx                          ->  pipx upgrade msmd-ai
  a git copy of the source code                ->  git pull
  installed with pip                           ->  pip install --upgrade msmd-ai

On Windows a running MSMD can't be replaced, so the update runs in a new
window that waits for this one to close. With uv it then sets up the msmd
command again (see launcher.py), because uv may bring back msmd.exe.
"""

import base64
import os
import shutil
import subprocess
import sys

from . import __version__
from .config import key_file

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
        return [uv, "tool", "upgrade", PACKAGE, "--reinstall"] if uv else None
    if kind == "pipx":
        pipx = shutil.which("pipx")
        return [pipx, "upgrade", PACKAGE] if pipx else [sys.executable, "-m", "pipx", "upgrade", PACKAGE]
    if kind == "git":
        git = shutil.which("git")
        return [git, "-C", SOURCE_DIR, "pull", "--ff-only"] if git else None
    return [sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE]


def _ps_quote(text):
    return "'" + text.replace("'", "''") + "'"


def _run_in_new_window(command, kind):
    """Windows: open a PowerShell window that waits for this MSMD to exit
    (and the launcher that started it), runs the update, shows the new
    version and waits for Enter."""
    python = "& " + _ps_quote(sys.executable) + " -m msmd "
    waits = f"Wait-Process -Id {os.getpid()} -Timeout 60 -ErrorAction SilentlyContinue\n"
    waits += (f"$p = Get-Process -Id {os.getppid()} -ErrorAction SilentlyContinue\n"
              "if ($p -and @('msmd', 'python') -contains $p.ProcessName) { Wait-Process -InputObject $p "
              "-Timeout 60 -ErrorAction SilentlyContinue }\n")
    script = (
        "$Host.UI.RawUI.WindowTitle = 'Updating MSMD'\n"
        "Write-Host 'Updating MSMD...'\n"
        + waits
        + "& " + " ".join(_ps_quote(part) for part in command) + "\n"
        + (f"if ($LASTEXITCODE -eq 0) {{ {python}install-launcher }}\n" if kind == "uv" else "") +
        "if ($LASTEXITCODE -eq 0) { Write-Host ''; Write-Host 'MSMD is up to date. "
        "Your API key was kept.' -ForegroundColor Green; "
        + python + "--version }\n"
        "else { Write-Host ''; Write-Host 'The update failed (see above).' -ForegroundColor Red }\n"
        "Read-Host 'Press Enter to close'\n"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                      "-EncodedCommand", encoded],
                     creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)


def update():
    """Run `msmd update`. Returns the exit code."""
    kind = install_kind()
    command = update_command(kind)
    print(f"MSMD {__version__}, installed with {kind}.")
    if command is None:
        tool = "uv" if kind == "uv" else "git"
        print(f"Can't update: {tool} isn't on this computer's PATH.")
        if kind == "uv":
            print("Run the one-line installer again instead; it keeps your API key.")
        return 1
    print(f"Your API key stays where it is: {key_file()}")

    # A git copy runs from .py files, which can be replaced while running.
    if sys.platform == "win32" and kind != "git":
        _run_in_new_window(command, kind)
        print("The update is running in a new window. Start MSMD again when it's done.")
        return 0

    print("Running: " + " ".join(command))
    result = subprocess.run(command)
    if result.returncode != 0:
        print("The update failed (see above).")
        return result.returncode
    if kind == "git" and os.path.exists(os.path.join(SOURCE_DIR, "requirements.txt")):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r",
                        os.path.join(SOURCE_DIR, "requirements.txt")])
    print("MSMD is up to date. Your API key was kept.")
    return 0
