"""`msmd model`, or /model while MSMD is running: choose which AI model it uses.

It asks for an OpenRouter model ID and checks it against OpenRouter's list
(suggesting the closest one if it isn't there), checks the model can do what
MSMD needs, and asks which tier to use. The choice is saved in model.json, next
to the API key, so updating MSMD keeps it.

/model default goes back to the standard model and tier, and /tier changes only
the tier.
"""

import contextlib
import difflib
import re

import requests

from . import config
from .apikey import _ask as ask_user
from .config import DEFAULT_MODEL, DEFAULT_PROVIDER, OPENROUTER_URL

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

say = print     # how the questions below talk to the user; see talking_through()


@contextlib.contextmanager
def talking_through(new_say, new_ask):
    """Ask the questions somewhere else than in a plain terminal: in the chat."""
    global say, ask_user
    before = say, ask_user
    say, ask_user = new_say, new_ask
    try:
        yield
    finally:
        say, ask_user = before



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
    """Ask until there's a model MSMD can use. Returns its ID, "default" to go
    back to the standard one, or None to keep the current one."""
    by_lowercase = {model_id.lower(): model_id for model_id in models}
    while True:
        typed = tidy_id(ask("\nOpenRouter model ID (Enter to keep the current one): ", CANCELLED))
        if not typed:
            return None
        if typed.lower() == "default":
            return "default"
        model_id = by_lowercase.get(typed.lower())
        if model_id is None:
            model_id = closest(typed, models)
            if model_id is None:
                say(f"There's no model like {typed!r} on OpenRouter. See the list at {MODELS_URL}")
                continue
            say(f"{typed!r} isn't on OpenRouter.")
            if not _yes(ask(f"Did you mean {model_id}? [Y/n]: ", CANCELLED), True):
                continue
        problems = missing_requirements(models[model_id])
        if problems:
            say(f"MSMD can't use {model_id}:")
            for problem in problems:
                say(f"  - {problem}")
            continue
        say(f"{model_id} has what MSMD needs.")
        return model_id


def _ask_tier(model, tiers, ask, can_keep=False):
    """Ask which of `tiers` to use. Returns the provider setting ({}: Default),
    or None to keep the current one (Enter, if can_keep)."""
    options = [("Default", model["pricing"], "default provider")]
    options += [(name, pricing, TIERS[name.split("/")[-1]]) for name, pricing in tiers]
    now = tier_name(config.CHAT_PROVIDER) if model["id"] == config.CHAT_MODEL else None
    width = max(len(name) for name, _, _ in options)
    say("\nTiers (price per million tokens, in / out):")
    for i, (name, pricing, note) in enumerate(options, 1):
        say(f"  {i}. {name:<{width}}  {_price(pricing):<18} {note}"
              + ("  <- you use this now" if name == now else ""))
    while True:
        answer = ask("Choose a tier (Enter to keep the current one): " if can_keep
                     else "Choose a tier [1]: ", CANCELLED).strip()
        if not answer:
            if can_keep:
                return None
            answer = "1"
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            name = options[int(answer) - 1][0]
            return {} if name == "Default" else {"order": [name]}
        say(f"Type a number from 1 to {len(options)}.")


def _use(model_id, provider, running):
    """Save the choice and say so. Returns the exit code."""
    try:
        path = config.save_model_choice(model_id, provider)
    except OSError as e:
        say(f"Couldn't save your choice: {e}")
        return 1
    say(f"\nMSMD now uses {model_id}, tier: {tier_name(provider)}")
    say(f"Saved in {path}")
    if not running:
        say("If MSMD is already running, restart it to switch (or type /model there instead).")
    return 0


def use_default(running=False):
    """/model default: back to the standard model and tier, no questions."""
    return _use(DEFAULT_MODEL, DEFAULT_PROVIDER, running)


def tier_command(running=False):
    """/tier: keep the model, choose its tier. Returns the exit code."""
    model_id = config.CHAT_MODEL
    say(f"Current model: {model_id}, tier: {tier_name(config.CHAT_PROVIDER)}")
    try:
        model, tiers = fetch_models().get(model_id), fetch_tiers(model_id)
    except (requests.RequestException, KeyError, TypeError, ValueError):
        say("Couldn't look up its tiers on OpenRouter. Tier not changed.")
        return 1
    if model is None:
        say(f"{model_id} isn't on OpenRouter any more. Choose another one with /model.")
        return 1
    if not tiers and not config.CHAT_PROVIDER:
        say("It has no other tiers.")
        return 0
    provider = _ask_tier(model, tiers, ask_user, can_keep=True)
    if provider is None:
        say("Tier not changed.")
        return 0
    return _use(model_id, provider, running)


def model_command(running=False):
    """`msmd model`, or /model in a running MSMD. Returns the exit code."""
    say(f"Current model: {config.CHAT_MODEL}, tier: {tier_name(config.CHAT_PROVIDER)}")
    if (config.CHAT_MODEL, config.CHAT_PROVIDER) != (DEFAULT_MODEL, DEFAULT_PROVIDER):
        say(f"(Type  default  to go back to {DEFAULT_MODEL}, tier: {tier_name(DEFAULT_PROVIDER)}.)")
    try:
        models = fetch_models()
    except (requests.RequestException, KeyError, TypeError, ValueError):
        say("Couldn't get the list of models from OpenRouter. Check your internet connection.")
        return 1

    model_id = _ask_model(models, ask_user)
    if model_id is None:
        say(CANCELLED)
        return 0
    if model_id == "default":
        return use_default(running)

    provider = {}
    try:
        tiers = fetch_tiers(model_id)
        if tiers:
            provider = _ask_tier(models[model_id], tiers, ask_user)
        else:
            say("It has no other tiers, so MSMD will use the default one.")
    except (requests.RequestException, KeyError, TypeError, ValueError):
        say("Couldn't look up its tiers, so MSMD will use the default one.")
    return _use(model_id, provider, running)
