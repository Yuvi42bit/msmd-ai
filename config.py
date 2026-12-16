"""Settings shared by the whole bot."""

import os

VERSION = "1.0 (MVP)"

from dotenv import load_dotenv

CHAT_MODEL = "openai/gpt-6.1-terra"
# Which OpenRouter endpoint serves CHAT_MODEL. OpenRouter normally prefers the
# cheapest one (terra's "flex" tier is half price but about 5x slower), so ask
# for OpenAI's "fast" tier first: about half the time per step, at twice the
# price. If it's down, OpenRouter falls back to the other endpoints.
CHAT_PROVIDER = {"order": ["openai/fast"]}
WHISPER_MODEL = "openai/whisper-large-v3-turbo"
SUMMARY_MODEL = "mistralai/mistral-nemo"  # writes the short summary of old steps
OPENROUTER_URL = "https://openrouter.ai/api/v1"

# OPENROUTER_API_KEY from a .env file in this folder; a real environment
# variable wins. With no key we send no Authorization header (in Claude Code
# cloud a proxy adds it).
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def auth_headers():
    key = os.environ.get("OPENROUTER_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


# Windows marks keyboard and mouse events sent by software (i.e. by the bot
# itself) with these flags, so our hotkeys can ignore them.
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
