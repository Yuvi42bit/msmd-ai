"""Settings shared by the whole bot."""

import os

from . import __version__

VERSION = f"{__version__} (MVP)"

from dotenv import load_dotenv

CHAT_MODEL = "openai/gpt-6.1-terra"
# Which OpenRouter endpoint serves CHAT_MODEL. "openai/flex" is terra's
# cheapest tier (half the standard price) but the slowest; "openai/fast" is
# about twice as fast per step at twice the standard price. If the chosen one
# is down, OpenRouter falls back to the other endpoints.
CHAT_PROVIDER = {"order": ["openai/fast"]}
WHISPER_MODEL = "openai/whisper-large-v3-turbo"
SUMMARY_MODEL = "mistralai/mistral-nemo"  # writes the short summary of old steps
OPENROUTER_URL = "https://openrouter.ai/api/v1"

# OPENROUTER_API_KEY from a .env file in this folder; a real environment
# variable wins. With no key we send no Authorization header (in Claude Code
# cloud a proxy adds it).
# (.env sits in the project folder, one level up from this package.)
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))


def key_file():
    """Path of API-key.txt in the user's settings folder (%APPDATA%\\MSMD on
    Windows). It's outside the install, so updating MSMD keeps it."""
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "MSMD", "API-key.txt")


_key_file_seen = {"mtime": None, "checked": False}


def _key_file_mtime():
    try:
        return os.path.getmtime(key_file())
    except OSError:
        return None


def auth_headers():
    """The Authorization header. If API-key.txt changed since MSMD started
    (you ran `msmd key` in another terminal), switch to the new key."""
    mtime = _key_file_mtime()
    if not _key_file_seen["checked"]:
        _key_file_seen.update(mtime=mtime, checked=True)
    elif mtime != _key_file_seen["mtime"]:
        _key_file_seen["mtime"] = mtime
        try:
            with open(key_file(), encoding="utf-8") as f:
                new_key = f.read().strip()
        except OSError:
            new_key = ""
        if new_key:
            os.environ["OPENROUTER_API_KEY"] = new_key
    key = os.environ.get("OPENROUTER_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


# Windows marks keyboard and mouse events sent by software (i.e. by the bot
# itself) with these flags, so our hotkeys can ignore them.
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
