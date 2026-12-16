"""Make sure there's a working OpenRouter API key with some balance left,
before the bot starts.

Where the key comes from, in order (the first one OpenRouter accepts wins):
  1. the OPENROUTER_API_KEY environment variable (or a .env file in this folder)
  2. API-key.txt in your user settings folder (%APPDATA%\\MSMD on Windows)

With no working key it asks you to paste one and saves it to API-key.txt, so
MSMD works on any computer without editing files. If the balance is low, it
asks you to add credits first.
"""

import os

import requests

from .config import OPENROUTER_URL

KEYS_URL = "https://openrouter.ai/settings/keys"
CREDITS_URL = "https://openrouter.ai/settings/credits"
LOW_BALANCE = 0.25     # US dollars: below this, ask to add credits (a step costs well under 1 cent)
CHECK_TIMEOUT = 15


def key_file():
    """Path of API-key.txt in the user's settings folder."""
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "MSMD", "API-key.txt")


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


def _ask(prompt):
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit("No API key, so MSMD can't start.")


def _ask_for_key(reason):
    print()
    print(reason)
    print("MSMD uses OpenRouter to reach the AI model. To get an API key:")
    print(f"  1. Open {KEYS_URL} and sign in (or make a free account).")
    print("  2. Click 'Create API Key', then copy the key (it starts with sk-or-).")
    print(f"  3. Paste it below. It's saved on this computer in {key_file()}")
    while True:
        key = _ask("\nPaste your OpenRouter API key and press Enter: ").strip().strip('"').strip("'")
        if not key:
            continue
        status = check_key(key)
        if status == "invalid":
            print("OpenRouter didn't accept that key. Check you copied all of it, or make a new one.")
            continue
        if status == "offline":
            print("Couldn't reach OpenRouter to check the key; saving it anyway.")
        path = save_key(key)
        print(f"Saved. (To change it later, edit or delete {path})")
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
    if os.environ.get("OPENROUTER_API_KEY"):
        candidates.append(os.environ["OPENROUTER_API_KEY"].strip())
    saved = read_saved_key()
    if saved and saved not in candidates:
        candidates.append(saved)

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
        return f"Not enough OpenRouter credits. Add some at {CREDITS_URL} (HTTP 402)"
    if status == 401:
        return ("OpenRouter rejected the API key. Restart MSMD to enter a new one, or "
                f"get one at {KEYS_URL} (HTTP 401)")
    return f"HTTP {status}: {text}"
