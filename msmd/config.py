"""Settings shared by the whole bot."""

import json
import os

from . import __version__

VERSION = f"{__version__} (MVP)"

from dotenv import load_dotenv

# The model MSMD uses unless you chose another with `msmd model`.
DEFAULT_MODEL = "openai/gpt-6.1-terra"
# Which OpenRouter endpoint serves it. "openai/flex" is terra's
# cheapest tier (half the standard price) but can be slower at busy times;
# "openai/fast" is four times flex's price. If the chosen one is down,
# OpenRouter falls back to the other endpoints.
DEFAULT_PROVIDER = {"order": ["openai/flex"]}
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


def model_file():
    """Path of model.json, where `msmd model` saves your choice."""
    return os.path.join(os.path.dirname(key_file()), "model.json")


def save_model_choice(model, provider):
    """Save the choice and use it from the next request on. Returns the path."""
    global CHAT_MODEL, CHAT_PROVIDER
    path = model_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"model": model, "provider": provider}, f, indent=2)
    CHAT_MODEL, CHAT_PROVIDER = model, provider
    return path


def load_model_choice():
    """(model, provider) from model.json, or the defaults if there's no
    (readable) choice saved. provider {} lets OpenRouter pick."""
    try:
        with open(model_file(), encoding="utf-8") as f:
            saved = json.load(f)
        model, provider = saved["model"], saved["provider"]
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_MODEL, DEFAULT_PROVIDER
    if not (isinstance(model, str) and model and isinstance(provider, dict)):
        return DEFAULT_MODEL, DEFAULT_PROVIDER
    return model, provider


CHAT_MODEL, CHAT_PROVIDER = load_model_choice()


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
