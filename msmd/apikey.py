"""Make sure there's a working OpenRouter API key with some balance left,
before the bot starts.

Where the key comes from, in order (the first one OpenRouter accepts wins):
  1. API-key.txt in your user settings folder (%APPDATA%\\MSMD on Windows)
  2. the OPENROUTER_API_KEY environment variable (or a .env file in the
     source folder)

With no working key it asks you to paste one and saves it to API-key.txt, so
MSMD works on any computer without editing files. If the balance is low, it
asks you to add credits first.

`msmd key` shows the key in use and lets you change it.
"""

import os

import requests

from .config import OPENROUTER_URL, key_file

KEYS_URL = "https://openrouter.ai/settings/keys"
CREDITS_URL = "https://openrouter.ai/settings/credits"
LOW_BALANCE = 0.25     # US dollars: below this, ask to add credits (a step costs well under 1 cent)
CHECK_TIMEOUT = 15


def read_saved_key():
    try:
        with open(key_file(), encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def save_key(key):
    path = key_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    return path


def check_key(key):
    """"ok" if OpenRouter accepts the key, "invalid" if it doesn't, or
    "offline" if OpenRouter couldn't be reached (we can't tell)."""
    try:
        response = requests.get(OPENROUTER_URL + "/key", timeout=CHECK_TIMEOUT,
                                headers={"Authorization": f"Bearer {key}"})
    except requests.RequestException:
        return "offline"
    if response.status_code in (401, 403):
        return "invalid"
    return "ok" if response.ok else "offline"


def balance(key):
    """Dollars left to spend with this key: the account's credits minus what
    it has used, or the key's own spending limit if that's lower. None if it
    couldn't be checked."""
    headers = {"Authorization": f"Bearer {key}"}
    try:
        credits = requests.get(OPENROUTER_URL + "/credits", headers=headers, timeout=CHECK_TIMEOUT)
        credits.raise_for_status()
        data = credits.json()["data"]
        left = float(data["total_credits"]) - float(data["total_usage"])
    except (requests.RequestException, KeyError, TypeError, ValueError):
        return None
    try:
        info = requests.get(OPENROUTER_URL + "/key", headers=headers, timeout=CHECK_TIMEOUT)
        limit_left = info.json()["data"].get("limit_remaining")
        if limit_left is not None:
            left = min(left, float(limit_left))
    except (requests.RequestException, KeyError, TypeError, ValueError):
        pass
    return left


class OpenRouterError(RuntimeError):
    """An error answer from OpenRouter; .status is the HTTP status code."""

    def __init__(self, status, text):
        super().__init__(explain_http_error(status, text))
        self.status = status


def mask(key):
    """sk-or-v1-abcd...wxyz: enough to recognise the key, not enough to use it."""
    if len(key) <= 16:
        return key[:4] + "..."
    return f"{key[:12]}...{key[-4:]}"


def _ask(prompt, cancelled="No API key, so MSMD can't start."):
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(cancelled)


def _ask_for_key(reason, cancelled="No API key, so MSMD can't start."):
    print()
    print(reason)
    print("MSMD uses OpenRouter to reach the AI model. To get an API key:")
    print(f"  1. Open {KEYS_URL} and sign in (or make a free account).")
    print("  2. Click 'Create API Key', then copy the key (it starts with sk-or-).")
    print(f"  3. Paste it below. It's saved on this computer in {key_file()}")
    while True:
        key = _ask("\nPaste your OpenRouter API key and press Enter: ",
                   cancelled).strip().strip('"').strip("'")
        if not key:
            continue
        status = check_key(key)
        if status == "invalid":
            print("OpenRouter didn't accept that key. Check you copied all of it, or make a new one.")
            continue
        if status == "offline":
            print("Couldn't reach OpenRouter to check the key; saving it anyway.")
        save_key(key)
        print("Saved. (To change it later, run:  msmd key)")
        return key


def _check_balance(key):
    while True:
        left = balance(key)
        if left is None or left >= LOW_BALANCE:
            return
        print()
        if left <= 0:
            print("Your OpenRouter account is out of credits, so the AI can't answer.")
        else:
            print(f"Your OpenRouter balance is low: ${left:.2f} left.")
        print(f"Add credits here: {CREDITS_URL}")
        answer = _ask("Press Enter once you've added credits to check again, or type 'skip' to "
                      "start anyway: ").strip().lower()
        if answer == "skip":
            return


def ensure_api_key():
    """Find a working key (asking for one if needed), check the balance, and
    put the key in OPENROUTER_API_KEY for the rest of the bot. Returns it."""
    candidates = []
    saved = read_saved_key()
    if saved:
        candidates.append(saved)
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env_key and env_key not in candidates:
        candidates.append(env_key)

    key = None
    for candidate in candidates:
        status = check_key(candidate)
        if status in ("ok", "offline"):   # offline: can't check, so try it
            key = candidate
            break
    if key is None:
        reason = ("Your saved OpenRouter API key doesn't work anymore." if candidates
                  else "MSMD needs an OpenRouter API key to run.")
        key = _ask_for_key(reason)

    os.environ["OPENROUTER_API_KEY"] = key
    _check_balance(key)
    return key


def explain_http_error(status, text):
    """A friendlier message for OpenRouter errors the user can fix."""
    if status == 402:
        return f"Your OpenRouter balance is empty. Add credits at {CREDITS_URL} (HTTP 402)"
    if status == 401:
        return ("OpenRouter rejected the API key. Run  msmd key  in another terminal to "
                f"enter a new one (get one at {KEYS_URL}) (HTTP 401)")
    return f"HTTP {status}: {text}"


def key_command():
    """`msmd key`: show the key MSMD uses and offer to change it."""
    cancelled = "Key not changed."
    saved = read_saved_key()
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    key = saved or env_key
    if not key:
        print("No OpenRouter API key is set up yet.")
        _ask_for_key("Let's add one.", cancelled)
        return 0

    where = key_file() if saved else "the OPENROUTER_API_KEY environment variable (or .env)"
    print(f"Current OpenRouter API key: {mask(key)}")
    print(f"  stored in: {where}")
    status = check_key(key)
    if status == "invalid":
        print("  status:    NOT valid - OpenRouter rejects it")
    elif status == "offline":
        print("  status:    couldn't reach OpenRouter to check it")
    else:
        left = balance(key)
        print("  status:    valid" + (f", ${left:.2f} left" if left is not None else ""))
        if left is not None and left < LOW_BALANCE:
            print(f"  Your balance is {'empty' if left <= 0 else 'low'}. Add credits at {CREDITS_URL}")

    prompt = "\nEnter a new key now? [Y/n]: " if status == "invalid" else "\nChange it? [y/N]: "
    answer = _ask(prompt, cancelled).strip().lower()
    if answer in ("y", "yes") or (status == "invalid" and answer == ""):
        _ask_for_key("Enter your new OpenRouter API key.", cancelled)
        print("A running MSMD switches to the new key on its next request.")
    else:
        print("Key not changed.")
    return 0
