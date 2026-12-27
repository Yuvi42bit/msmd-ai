"""`msmd model`: choose which AI model MSMD uses.

It asks for an OpenRouter model ID and checks it against OpenRouter's list
(suggesting the closest one if it isn't there), checks the model can do what
MSMD needs, asks which tier to use, and tries it on a sample screen to see
whether it clicks in the right places. The choice is saved in model.json,
next to the API key, so updating MSMD keeps it.
"""

import base64
import difflib
import io
import os
import re

import requests

from .config import (CHAT_MODEL, CHAT_PROVIDER, DEFAULT_MODEL, DEFAULT_PROVIDER, OPENROUTER_URL,
                     save_model_choice)

MODELS_URL = "https://openrouter.ai/models"
TIMEOUT = 20
MIN_CONTEXT = 32_000      # the instructions, a screenshot and a long task's history, with room to spare
MIN_SIMILARITY = 0.5      # below this, nothing on the list is close enough to suggest
# The last part of an endpoint's name when it's a tier ("openai/flex"). Other
# endpoints ("azure") are just other companies running the model.
TIERS = {
    "flex": "cheaper, can be slower",
    "fast": "usually quickest",
    "priority": "usually quickest",
}
CANCELLED = "Model not changed."


# --- looking things up on OpenRouter (neither needs an API key) ---
def fetch_models():
    """Every model on OpenRouter: id -> its details."""
    response = requests.get(OPENROUTER_URL + "/models", timeout=TIMEOUT)
    response.raise_for_status()
    return {m["id"]: m for m in response.json()["data"]}


def fetch_tiers(model_id):
    """The model's tiers that support tools: [(name, pricing)], cheapest first."""
    response = requests.get(f"{OPENROUTER_URL}/models/{model_id}/endpoints", timeout=TIMEOUT)
    response.raise_for_status()
    tiers = [(e["tag"], e["pricing"]) for e in response.json()["data"]["endpoints"]
             if e.get("tag", "").split("/")[-1] in TIERS
             and "tools" in (e.get("supported_parameters") or [])]
    return sorted(tiers, key=lambda t: float(t[1]["completion"]))


def _simplify(text):
    return re.sub(r"[^a-z0-9.:/]+", "-", text.lower()).strip("-")


def tidy_id(text):
    """What the user typed or pasted, as an ID: no quotes, spaces or web address."""
    text = text.strip().strip("\"'").strip()
    return re.sub(r"^(https?://)?openrouter\.ai/", "", text, flags=re.I).strip("/")


def closest(typed, models):
    """The ID most like what was typed ("gpt 6 luna" works too), or None."""
    typed = _simplify(typed)

    def similarity(model):
        full = _simplify(model["id"])
        names = (full, full.split("/")[-1], _simplify(model.get("name", "").split(": ")[-1]))
        return max(difflib.SequenceMatcher(None, typed, name).ratio() for name in names)

    candidates = [m for m in models.values() if not m["id"].endswith(":batch")]
    if not typed or not candidates:
        return None
    best = max(candidates, key=lambda m: (similarity(m), -len(m["id"])))
    return best["id"] if similarity(best) >= MIN_SIMILARITY else None


def missing_requirements(model):
    """What MSMD needs that this model doesn't have, as readable lines."""
    looks = model.get("architecture") or {}
    supports = model.get("supported_parameters") or []
    context = model.get("context_length") or 0
    problems = []
    if model["id"].endswith(":batch"):
        problems.append("it's a batch version, for delayed jobs rather than live use")
    if "image" not in (looks.get("input_modalities") or []):
        problems.append("it can't see images, so it can't see your screen")
    if "text" not in (looks.get("output_modalities") or []):
        problems.append("it can't answer in text")
    if "tools" not in supports:
        problems.append("it can't use tools, so it can't click or type")
    if "structured_outputs" not in supports:
        problems.append("it can't follow a strict format, so its actions could be malformed")
    if context < MIN_CONTEXT:
        problems.append(f"its context window is too small ({context:,} tokens; "
                        f"MSMD needs {MIN_CONTEXT:,})")
    return problems


# --- trying the model out ---
def sample_screen():
    """A made-up 1920x1080 window, shrunk like a real screenshot. Returns
    (jpeg, width, height, targets); targets: label -> its box in the image."""
    from PIL import Image, ImageDraw, ImageFont

    from .screen import JPEG_QUALITY, MAX_WIDTH

    full = Image.new("RGB", (1920, 1080), "#f3f3f3")
    draw = ImageDraw.Draw(full)
    font = ImageFont.load_default(20)
    draw.rectangle((0, 0, 1920, 44), fill="#dddddd")
    draw.text((20, 10), "Settings", fill="black", font=font)
    boxes = {}
    places = {"Network": (60, 120), "Display": (60, 200), "Sound": (60, 280),
              "Reset": (900, 480), "Export": (1080, 480),
              "Cancel": (1500, 980), "Apply": (1690, 980)}
    for label, (x, y) in places.items():
        box = (x, y, x + 140, y + 44)
        draw.rounded_rectangle(box, 6, fill="white", outline="#777777", width=2)
        draw.text((x + 70, y + 22), label, fill="black", font=font, anchor="mm")
        boxes[label] = box
    scale = MAX_WIDTH / full.width
    small = full.resize((MAX_WIDTH, round(full.height * scale)), Image.LANCZOS)
    buffer = io.BytesIO()
    small.save(buffer, format="JPEG", quality=JPEG_QUALITY)
    targets = {label: tuple(v * scale for v in box) for label, box in boxes.items()}
    return buffer.getvalue(), small.width, small.height, targets


CLICK_TEST = ("Display", "Export", "Apply")


def click_test(model_id, provider):
    """Ask the model to click a few buttons on the sample screen, with MSMD's
    real instructions and actions. Returns how many of CLICK_TEST it hit."""
    from .agent import call_openrouter, parse_steps
    from .prompt import SYSTEM_PROMPT

    jpeg, width, height, targets = sample_screen()
    ask = (f"User: click {', then '.join(CLICK_TEST)}, once each and in that order. Use click "
           "with x and y for all of them, not click_element.")
    message = call_openrouter([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": [
            {"type": "text", "text": ask},
            {"type": "text", "text": f"Current screenshot: {width}x{height} pixels. Mouse cursor hidden."},
            {"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
        ]},
    ], model=model_id, provider=provider)
    clicks = []
    for call in message["tool_calls"]:
        clicks += [s for s in parse_steps(call["function"]["arguments"])[0]
                   if isinstance(s, dict) and s.get("tool") == "click"]
    hits = 0
    for label, step in zip(CLICK_TEST, clicks):
        left, top, right, bottom = targets[label]
        x, y = step.get("x"), step.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            hits += left <= x + 0.5 <= right and top <= y + 0.5 <= bottom
    return hits


# --- the questions ---
def _yes(answer, default):
    answer = answer.strip().lower()
    return default if not answer else answer in ("y", "yes")


def _price(pricing):
    """'$0.50 / $2.50': dollars per million tokens, in / out."""
    def dollars(value):
        value = float(value) * 1_000_000
        return f"${value:.2f}" if value >= 0.01 or value == 0 else f"${value:.4f}"
    return f"{dollars(pricing['prompt'])} / {dollars(pricing['completion'])}"


def tier_name(provider):
    """'openai/flex', or 'Default' when OpenRouter picks."""
    return (provider.get("order") or ["Default"])[0]


def _ask_model(models, ask):
    """Ask until there's a model MSMD can use. Returns its ID, or None to
    keep the current one."""
    by_lowercase = {model_id.lower(): model_id for model_id in models}
    while True:
        typed = tidy_id(ask("\nOpenRouter model ID (Enter to keep the current one): ", CANCELLED))
        if not typed:
            return None
        if typed.lower() == "default":
            return DEFAULT_MODEL
        model_id = by_lowercase.get(typed.lower())
        if model_id is None:
            model_id = closest(typed, models)
            if model_id is None:
                print(f"There's no model like {typed!r} on OpenRouter. See the list at {MODELS_URL}")
                continue
            print(f"{typed!r} isn't on OpenRouter.")
            if not _yes(ask(f"Did you mean {model_id}? [Y/n]: ", CANCELLED), True):
                continue
        problems = missing_requirements(models[model_id])
        if problems:
            print(f"MSMD can't use {model_id}:")
            for problem in problems:
                print(f"  - {problem}")
            continue
        print(f"{model_id} has what MSMD needs.")
        return model_id


def _ask_tier(model, ask):
    """Ask which tier to use. Returns the provider setting ({}: Default)."""
    try:
        tiers = fetch_tiers(model["id"])
    except (requests.RequestException, KeyError, TypeError, ValueError):
        print("Couldn't look up its tiers, so MSMD will use the default one.")
        return {}
    if not tiers:
        print("It has no other tiers, so MSMD will use the default one.")
        return {}
    options = [("Default", model["pricing"], "OpenRouter picks the provider")]
    options += [(name, pricing, TIERS[name.split("/")[-1]]) for name, pricing in tiers]
    now = tier_name(CHAT_PROVIDER) if model["id"] == CHAT_MODEL else None
    width = max(len(name) for name, _, _ in options)
    print("\nTiers (price per million tokens, in / out):")
    for i, (name, pricing, note) in enumerate(options, 1):
        print(f"  {i}. {name:<{width}}  {_price(pricing):<18} {note}"
              + ("  <- you use this now" if name == now else ""))
    while True:
        answer = ask("Choose a tier [1]: ", CANCELLED).strip() or "1"
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            name = options[int(answer) - 1][0]
            return {} if name == "Default" else {"order": [name]}
        print(f"Type a number from 1 to {len(options)}.")


def _passes_test(model_id, provider, ask):
    """Try the model out. True if it did well or the user wants it anyway."""
    from .apikey import OpenRouterError, read_saved_key

    key = read_saved_key() or os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        print("\nSkipping the click test: there's no API key yet (MSMD asks for one when it starts).")
        return True
    os.environ["OPENROUTER_API_KEY"] = key
    print("\nTesting it on a sample screen...")
    try:
        hits = click_test(model_id, provider)
    except (OpenRouterError, requests.RequestException, RuntimeError, ValueError) as e:
        print(f"The test failed: {e}")
        return _yes(ask("Use this model anyway? [y/N]: ", CANCELLED), False)
    print(f"It hit {hits} of {len(CLICK_TEST)} buttons.")
    if hits == len(CLICK_TEST):
        return True
    print("It may often click in the wrong place.")
    return _yes(ask("Use this model anyway? [y/N]: ", CANCELLED), False)


def model_command():
    """`msmd model`. Returns the exit code."""
    from .apikey import _ask as ask

    print(f"Current model: {CHAT_MODEL}, tier: {tier_name(CHAT_PROVIDER)}")
    if (CHAT_MODEL, CHAT_PROVIDER) != (DEFAULT_MODEL, DEFAULT_PROVIDER):
        print(f"(Type  default  to go back to {DEFAULT_MODEL}.)")
    try:
        models = fetch_models()
    except (requests.RequestException, KeyError, TypeError, ValueError):
        print("Couldn't get the list of models from OpenRouter. Check your internet connection.")
        return 1

    while True:
        model_id = _ask_model(models, ask)
        if model_id is None:
            print(CANCELLED)
            return 0
        if model_id not in models:   # only the default can be missing from the list
            print(f"{model_id} isn't on OpenRouter any more. Choose another one.")
            continue
        provider = _ask_tier(models[model_id], ask)
        if _passes_test(model_id, provider, ask):
            break
        print("Choose another one.")

    try:
        path = save_model_choice(model_id, provider)
    except OSError as e:
        print(f"Couldn't save your choice: {e}")
        return 1
    print(f"\nMSMD now uses {model_id}, tier: {tier_name(provider)}")
    print(f"Saved in {path}")
    print("If MSMD is running, restart it to switch.")
    return 0
