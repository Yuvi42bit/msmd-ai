"""`msmd set version 1.4.1`: install that version of MSMD, older or newer.

Every version is somewhere in the history of the main branch on GitHub, so
that's where it looks. Only MSMD itself is replaced: `msmd update` still goes
to the newest version afterwards.
"""

import re
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

from . import __version__

REPO = "Yuvi42bit/msmd-ai"
COMMITS_URL = f"https://api.github.com/repos/{REPO}/commits"
FILE_URL = f"https://raw.githubusercontent.com/{REPO}/{{commit}}/msmd/__init__.py"
ZIP_URL = f"https://github.com/{REPO}/archive/{{commit}}.zip"
TIMEOUT = 20
PER_PAGE = 100

USAGE = "Type the version you want, for example:  msmd set version 1.4.1"


def _history():
    """What main has been, newest first: the ID of each commit that was once
    its latest one (not those of the branches merged into it)."""
    parents, start, page = {}, None, 1
    while True:
        response = requests.get(COMMITS_URL, timeout=TIMEOUT,
                                params={"sha": "main", "per_page": PER_PAGE, "page": page})
        response.raise_for_status()
        commits = response.json()
        for commit in commits:
            start = start or commit["sha"]
            parents[commit["sha"]] = [p["sha"] for p in commit["parents"]]
        if len(commits) < PER_PAGE:
            break
        page += 1
    found = []
    while start in parents:
        found.append(start)
        start = parents[start][0] if parents[start] else None
    return found


def _version_at(commit):
    """MSMD's version in that commit, or None if it's too old to have one."""
    response = requests.get(FILE_URL.format(commit=commit), timeout=TIMEOUT)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    found = re.search(r'^__version__ = "(.+?)"', response.text, re.M)
    return found and found[1]


def fetch_versions():
    """Every version there is, newest first: version -> its last commit on main."""
    commits = _history()
    with ThreadPoolExecutor(8) as pool:
        versions = list(pool.map(_version_at, commits))
    found = {}
    for version, commit in zip(versions, commits):
        if version:
            found.setdefault(version, commit)
    return found


def tidy(text):
    """'v1.4' -> '1.4.0'."""
    text = text.strip().lower().removeprefix("v")
    return text + ".0" if re.fullmatch(r"\d+\.\d+", text) else text


def install_command(kind, url):
    """The command that puts the MSMD at `url` in place of this one, or None if
    a tool is missing. (`uv tool install` would make `msmd update` stay at
    that version for good.)"""
    from .updater import PACKAGE, find_uv
    if kind == "uv":
        uv = find_uv()
        return [uv, "pip", "install", "--python", sys.executable,
                "--reinstall-package", PACKAGE, f"{PACKAGE} @ {url}"] if uv else None
    # pip keeps a package that has the version it wants, so this is for sure.
    return [sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", url]


def set_version(args):
    """`msmd set version <version>`. Returns the exit code."""
    from .updater import SOURCE_DIR, _run, install_kind, installed_version, without_background

    if len(args) != 1:
        print(USAGE)
        return 2
    wanted = tidy(args[0])
    if wanted == __version__:
        print(f"MSMD is already version {wanted}.")
        return 0
    kind = install_kind()
    if kind == "git":
        print(f"This MSMD is a copy of the source code in {SOURCE_DIR}. Use git to change its version.")
        return 1
    try:
        versions = fetch_versions()
    except (requests.RequestException, KeyError, TypeError, ValueError):
        print("Couldn't get the list of versions from GitHub. Check your internet connection.")
        return 1
    if wanted not in versions:
        print(f"There's no MSMD {wanted}. These are the versions: {', '.join(versions)}")
        return 1
    url = ZIP_URL.format(commit=versions[wanted])
    command = install_command(kind, url)
    if command is None:
        print("Can't change the version: uv wasn't found on this computer.")
        return 1

    print(f"Installing MSMD {wanted}...", flush=True)
    with without_background():
        code, output = _run(command)
        if code == 0 and kind != "uv":    # the libraries that this version needs and aren't there
            code, output = _run([sys.executable, "-m", "pip", "install", url])
        if code == 0:
            code, output = installed_version()
    if code != 0 or output != wanted:
        print(output)
        print("Couldn't change the version (see above). Close every other MSMD window and try again.")
        return code or 1
    print(f"MSMD is now version {wanted}. To go back to the newest one:  msmd update")
    return 0
