"""Things you can say that need no thinking: "scroll down", "press enter",
"new tab", "open notepad". They're done at once, without asking the model.

Only the exact phrases below count, with or without "please". Anything longer
("scroll down and click the third link") goes to the model as always.
"""

import ctypes
import re

SCROLL = 5            # wheel notches for "scroll down"
SCROLL_FAR = 12       # ..."scroll down a lot"
SCROLL_LITTLE = 2     # ..."scroll down a bit"

# What to press, in any app.
ANYWHERE = {
    "undo": ["Control", "z"], "redo": ["Control", "y"], "copy": ["Control", "c"],
    "paste": ["Control", "v"], "select all": ["Control", "a"],
    "page down": ["PageDown"], "page up": ["PageUp"],
}
# What to press when a web browser is in front. In another app these could do anything.
IN_BROWSER = {
    "new tab": ["Control", "t"], "open a new tab": ["Control", "t"], "open new tab": ["Control", "t"],
    "next tab": ["Control", "Tab"], "previous tab": ["Control", "Shift", "Tab"],
    "go back": ["Alt", "Left"], "go forward": ["Alt", "Right"],
    "reload": ["Control", "r"], "refresh": ["Control", "r"],
    "reload the page": ["Control", "r"], "refresh the page": ["Control", "r"],
    "zoom in": ["Control", "+"], "zoom out": ["Control", "-"],
}
BROWSERS = ("google chrome", "microsoft edge", "microsoft\u200b edge", "mozilla firefox",
            "brave", "opera", "vivaldi")
# Apps the Start menu finds by this name.
APPS = ("notepad", "calculator", "paint", "settings", "file explorer", "task manager",
        "snipping tool", "google chrome", "chrome", "microsoft edge", "edge", "firefox", "brave",
        "word", "excel", "powerpoint", "outlook", "spotify", "discord", "slack", "steam",
        "visual studio code", "vs code")
KEYS = {"enter": "Enter", "return": "Enter", "escape": "Escape", "esc": "Escape", "tab": "Tab",
        "space": "Space", "backspace": "Backspace", "delete": "Delete", "home": "Home",
        "end": "End", "page up": "PageUp", "page down": "PageDown", "up": "Up", "down": "Down",
        "left": "Left", "right": "Right"}
CLICKS = {"click": {}, "double click": {"action": "double_click"}, "right click": {"button": "right"}}


def front_window():
    """(handle, title) of the window in front, or (None, "") if we can't tell."""
    try:
        user32 = ctypes.windll.user32
        handle = user32.GetForegroundWindow()
        title = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(handle, title, 512)
        return handle, title.value
    except Exception:
        return None, ""


def match(text, title=None, cursor=None):
    """(steps, what to tell the user) for an instant command, or None.
    `title` is the title of the app in front, or None if that's MSMD's own
    terminal or unknown: then keys and clicks would go to the wrong window.
    `cursor` is the mouse position in the screenshot, or None."""
    say = " ".join(text.lower().replace("-", " ").split()).strip(" .!")
    say = re.sub(r"^please |,? please$", "", say)

    if say.startswith(("open ", "launch ", "start ")):
        app = re.sub(r"^\w+ (the |up )?", "", say).removesuffix(" app")
        if app not in APPS:
            return None
        return ([{"tool": "keypress", "keys": ["Win"]},
                 {"tool": "type", "text": app, "submit": True}], f"Opening {app.title()}.")
    if title is None:
        return None

    if say in ANYWHERE:
        return [{"tool": "keypress", "keys": ANYWHERE[say]}], "Done."
    if say in IN_BROWSER and title.lower().endswith(BROWSERS):
        return [{"tool": "keypress", "keys": IN_BROWSER[say]}], "Done."
    key = re.fullmatch(r"(?:press|hit) (?:the )?(.+?)(?: key)?", say)
    if key and key[1] in KEYS:
        return [{"tool": "keypress", "keys": [KEYS[key[1]]]}], "Done."
    if cursor is None:
        return None
    at = {"x": cursor[0], "y": cursor[1]}
    if say in CLICKS:
        return [{"tool": "click", **at, **CLICKS[say]}], "Done."
    scroll = re.fullmatch(r"scroll (up|down)( a bit| a little| a lot)?", say)
    if scroll:
        notches = {None: SCROLL, " a lot": SCROLL_FAR}.get(scroll[2], SCROLL_LITTLE)
        return ([{"tool": "scroll", **at, "delta_y": notches if scroll[1] == "down" else -notches}],
                "Done.")
    return None
