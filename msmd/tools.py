"""Tool schemas the model sees, and the code that carries them out on Windows.

The schemas use OpenAI-style function calling with "strict": true, so the
model's arguments always match the schema exactly (every property is listed in
"required"; optional ones are nullable). So that it doesn't have to write out
unused options as null on every step, common steps also come in short forms
(SHORT_FORMS).

All coordinates the model uses are pixels in the (shrunken) screenshot it was
shown. Computer.run() converts them to real screen pixels.
"""

import threading
import time

from . import clipboard


def tool(name, description, /, **params):
    """A strict-mode function schema. A parameter is a JSON-schema dict; every
    parameter is required, so optional ones are nullable ("type": [..., "null"])."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": params,
                "required": list(params),
                "additionalProperties": False,
            },
        },
    }


INT = {"type": "integer"}

# One schema per kind of action. The model doesn't see these as separate tools:
# they are the kinds of step in the single `actions` tool below.
STEP_TOOLS = [
    tool(
        "click",
        "Move the mouse to (x, y) and click. Coordinates are pixels in the latest "
        "screenshot, origin at the top-left. Aim for the center of the target. "
        "action='click' for a normal click, 'double_click' to open files/icons or select "
        "a word, 'drag' to press at (x, y), move to (end_x, end_y) and release (sliders, "
        "moving windows, selecting text).",
        x={"type": "integer", "description": "X in screenshot pixels."},
        y={"type": "integer", "description": "Y in screenshot pixels."},
        button={"type": "string", "enum": ["left", "right", "middle"]},
        action={"type": "string", "enum": ["click", "double_click", "drag"]},
        end_x={"type": ["integer", "null"],
               "description": "Where a drag ends (x). null unless action is 'drag'."},
        end_y={"type": ["integer", "null"],
               "description": "Where a drag ends (y). null unless action is 'drag'."},
    ),
    tool(
        "type",
        "Click a text field, type a whole string into it and optionally press Enter, "
        "all in this one step. For any text field (search box, address bar, form "
        "field), give its x and y: the call clicks there, types, and presses Enter if "
        "submit is true. Never click the field in a separate step first. Use x=null, "
        "y=null only when the right field already has focus (e.g. right after opening "
        "a program). Use keypress for shortcuts, not this.",
        text={"type": "string", "description": "The text to type."},
        x={"type": ["integer", "null"],
           "description": "X of the text field to click first, in screenshot pixels, or null."},
        y={"type": ["integer", "null"],
           "description": "Y of the text field to click first, in screenshot pixels, or null."},
        submit={"type": ["boolean", "null"],
                "description": "true presses Enter after typing; false or null doesn't."},
    ),
    tool(
        "keypress",
        "Press a special key or a key combination. Keys are held down in order and "
        "released in reverse, so ['Control', 'c'] is Ctrl+C. Examples: ['Enter'], "
        "['Escape'], ['Control', 'c'], ['Alt', 'Tab'], ['Win'], ['Win', 'r'], "
        "['Control', 'Shift', 'Escape']. Names: Enter, Escape, Tab, Space, Backspace, "
        "Delete, Insert, Home, End, PageUp, PageDown, Up, Down, Left, Right, Control, "
        "Shift, Alt, Win, CapsLock, PrintScreen, F1-F12, or any single character.",
        keys={"type": "array", "items": {"type": "string"},
              "description": "Keys to press together, modifiers first."},
    ),
    tool(
        "hold",
        "Press a keyboard key or a mouse button and keep it down until you call "
        "release. For things that need a key held over time, e.g. holding 'w' to walk "
        "forward in a game, or Shift while clicking several items. Give key or button, "
        "not both. For a mouse button, x and y (screenshot pixels) move the mouse there "
        "first; null leaves it where it is. Everything still held is released "
        "automatically when you finish the task or the user pauses, types or talks. "
        "Use keypress for ordinary shortcuts and click with action='drag' for simple drags.",
        key={"type": ["string", "null"],
             "description": "Key to hold (same names as keypress), or null."},
        button={"type": ["string", "null"], "enum": ["left", "right", "middle", None],
                "description": "Mouse button to hold, or null."},
        x={"type": ["integer", "null"], "description": "Move the mouse here first (x), or null."},
        y={"type": ["integer", "null"], "description": "Move the mouse here first (y), or null."},
    ),
    tool(
        "release",
        "Let go of a key or mouse button held with hold. key and button both null "
        "releases everything held. For a mouse button, x and y move the mouse there "
        "before releasing (so hold + release at another point drags); null leaves it "
        "where it is.",
        key={"type": ["string", "null"], "description": "Key to release, or null."},
        button={"type": ["string", "null"], "enum": ["left", "right", "middle", None],
                "description": "Mouse button to release, or null."},
        x={"type": ["integer", "null"]},
        y={"type": ["integer", "null"]},
    ),
    tool(
        "scroll",
        "Scroll with the mouse wheel while the mouse is over (x, y) (screenshot pixels). "
        "Deltas are wheel notches: positive delta_y scrolls down, negative scrolls up; "
        "positive delta_x scrolls right, negative left. About 5 notches moves a page a "
        "good part of a screen.",
        x=INT, y=INT, delta_x=INT, delta_y=INT,
    ),
    tool(
        "click_element",
        "Click a control by its visible name instead of by coordinates, e.g. "
        "click_element('Save As'). Waits up to timeout_ms for it to appear, so you can "
        "plan ahead in one turn: click the File menu, then click_element('Save As') "
        "runs the moment the menu opens. Searches the app in front and its open menus "
        "and dialogs. Case and a trailing '...' don't matter; part of the name works. "
        "If it isn't found, the rest of your steps this turn are skipped and you "
        "get a fresh screenshot. Doesn't see inside games or some custom-drawn apps: "
        "use click there.",
        name={"type": "string", "description": "The control's label, as shown on screen."},
        control_type={"type": ["string", "null"],
                      "enum": ["button", "menuitem", "edit", "listitem", "tabitem",
                               "treeitem", "checkbox", "radiobutton", "combobox",
                               "hyperlink", "text", None],
                      "description": "Only match this kind of control, or null for any."},
        button={"type": "string", "enum": ["left", "right", "middle"]},
        action={"type": "string", "enum": ["click", "double_click"]},
        timeout_ms={"type": ["integer", "null"],
                    "description": "How long to wait for it to appear (default 2000, max 10000)."},
    ),
    tool(
        "wait_for",
        "Wait until a control or window with this name is on screen, then carry on "
        "with your next step. Use it to check that a step worked before you "
        "type or press keys, e.g. keypress ['Control', 's'], wait_for('Save As'), "
        "type('notes.txt\\n'). If it doesn't appear within timeout_ms, the rest of "
        "your steps this turn are skipped and you get a fresh screenshot.",
        name={"type": "string", "description": "The label or window title to wait for."},
        control_type={"type": ["string", "null"],
                      "enum": ["button", "menuitem", "edit", "listitem", "tabitem",
                               "treeitem", "checkbox", "radiobutton", "combobox",
                               "hyperlink", "text", "window", None],
                      "description": "Only match this kind of control, or null for any."},
        timeout_ms={"type": ["integer", "null"],
                    "description": "How long to wait (default 2000, max 10000)."},
    ),
    tool(
        "wait",
        "Do nothing for ms milliseconds, e.g. while a page or app is loading, before "
        "the next step. At most 10000.",
        ms={"type": "integer", "description": "Milliseconds to wait."},
    ),
]

ACTIONS_TOOL = "actions"

# Shorter ways to write a step: the options it keeps. Those left out get the
# defaults of the Computer method that runs it. Less to write is faster and
# cheaper, as output is the slowest and most expensive part of a turn.
SHORT_FORMS = {
    "click": [("x", "y"), ("x", "y", "button", "action")],
    "type": [("text", "x", "y", "submit"), ("text", "submit")],
    "click_element": [("name",)],
    "wait_for": [("name",)],
    "hold": [("key",)],
    "release": [("key",)],
}
SHORT_FORM_HELP = {
    ("click", ("x", "y")): "a normal left click. Use this form for almost every click.",
    ("click", ("x", "y", "button", "action")): "a right, middle or double click.",
    ("type", ("text", "x", "y", "submit")): "click the text field at (x, y), then type.",
    ("type", ("text", "submit")): "type where the cursor already is.",
    ("click_element", ("name",)): "left-click it, any kind of control. Use this form by default.",
    ("wait_for", ("name",)): "any kind of control, default wait. Use this form by default.",
    ("hold", ("key",)): "hold a keyboard key.",
    ("release", ("key",)): "release a keyboard key.",
}


def _step_schemas(step_tool):
    """A step tool's schemas as kinds of item in the steps list: its own
    parameters plus "tool", its name. Short forms come first, then the full one."""
    fn = step_tool["function"]
    name, params = fn["name"], fn["parameters"]["properties"]

    def schema(props, description):
        props = {"tool": {"type": "string", "enum": [name]}, **props}
        return {"type": "object", "description": f"{name}: {description}",
                "properties": props, "required": list(props), "additionalProperties": False}

    short = []
    for keep in SHORT_FORMS.get(name, []):
        props = {}
        for key in keep:   # an option that's kept has a real value, so never null
            props[key] = {k: v for k, v in params[key].items() if k != "description"}
            if isinstance(props[key]["type"], list):
                props[key]["type"] = props[key]["type"][0]
        if name == "click" and "action" in props:
            props["action"]["enum"] = ["click", "double_click"]   # a drag needs its end point
        short.append(schema(props, "short form: " + SHORT_FORM_HELP[name, keep]))
    return short + [schema(params, fn["description"])]


# The one tool the model sees. Models tend to make a single tool call per
# answer however much the prompt asks for more, but they happily fill a list,
# so every action of a turn goes into this one call's steps. They run in
# order, each as soon as it has streamed in, then a new screenshot follows.
TOOLS = [{
    "type": "function",
    "function": {
        "name": ACTIONS_TOOL,
        "description": (
            "Do actions on the computer, in order. Put EVERY action you can predict for "
            "this turn into steps (often 3 to 8): you get a new screenshot only after all "
            "of them have run. If a step fails, the steps after it are skipped. Set done "
            "when these steps finish the whole task."),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {"steps": {
                "type": "array",
                "items": {"anyOf": [s for t in STEP_TOOLS for s in _step_schemas(t)]},
                "description": "The actions to run, in order. Use a step's short form "
                               "unless you need the options it leaves out.",
            }, "done": {
                "type": ["string", "null"],
                "description": (
                    "null, unless these steps finish the user's whole request and their "
                    "result is predictable (typing, saving, simple clicks): then a one-line "
                    "summary for the user. You then get one screenshot to confirm it worked "
                    "before the task ends. It is ignored if any step fails."),
            }},
            "required": ["steps", "done"],
            "additionalProperties": False,
        },
    },
}]

MAX_WAIT_MS = 10_000
DEFAULT_FIND_MS = 2_000   # how long click_element / wait_for wait by default
MAX_SCROLL_NOTCHES = 30
DRAG_STEPS = 20
TYPE_CHUNK = 8          # check whether the user wants it to stop every this many characters
TYPE_DELAY = 0.01       # seconds between characters, so fast typing doesn't come out garbled
WIN_SETTLE = 0.5        # seconds after a Win shortcut, so the Start menu or Run box is open
FOCUS_DELAY = 0.15      # seconds after type() clicks a field, so it has focus before the first key
PASTE_MIN_CHARS = 20    # longer text is pasted through the clipboard instead of typed key by key
PASTE_SETTLE = 0.3      # seconds the app gets to read the clipboard before it's put back


def _normalize(name):
    return str(name).strip().lower().replace(" ", "").replace("_", "").replace("-", "")


class Computer:
    """Carries out tool calls with the real mouse and keyboard (via pynput)."""

    def __init__(self):
        self.should_stop = lambda: False  # the agent replaces this
        # Imported here so the rest of the agent can be loaded (and tested)
        # on machines without a desktop.
        from pynput.keyboard import Controller as KeyboardController, Key
        from pynput.mouse import Button, Controller as MouseController

        self.mouse = MouseController()
        self.keyboard = KeyboardController()
        self.buttons = {"left": Button.left, "right": Button.right, "middle": Button.middle}
        self.held = {}  # what hold() pressed: label -> ("key" | "button", pynput object)
        self._held_lock = threading.Lock()
        # The names listed in the keypress description, plus a few common spellings.
        self.keys = {
            "enter": Key.enter, "return": Key.enter,
            "escape": Key.esc, "esc": Key.esc,
            "tab": Key.tab, "space": Key.space, "backspace": Key.backspace,
            "delete": Key.delete, "insert": Key.insert,
            "home": Key.home, "end": Key.end,
            "pageup": Key.page_up, "pagedown": Key.page_down,
            "up": Key.up, "down": Key.down, "left": Key.left, "right": Key.right,
            "arrowup": Key.up, "arrowdown": Key.down, "arrowleft": Key.left, "arrowright": Key.right,
            "control": Key.ctrl, "ctrl": Key.ctrl,
            "shift": Key.shift, "alt": Key.alt,
            "win": Key.cmd, "windows": Key.cmd, "command": Key.cmd,  # no Command key on Windows
            "capslock": Key.caps_lock, "printscreen": Key.print_screen,
            **{f"f{i}": getattr(Key, f"f{i}") for i in range(1, 13)},
        }

    # --- helpers ---
    def _key(self, name):
        name = str(name)
        if len(name) == 1:
            return name.lower()
        key = self.keys.get(_normalize(name))
        if key is None:
            raise ValueError(f"unknown key {name!r}")
        return key

    @staticmethod
    def _point(shot, x, y):
        if x is None or y is None:
            raise ValueError("x and y are required")
        if not (0 <= x < shot.width and 0 <= y < shot.height):
            raise ValueError(
                f"({x}, {y}) is off the screenshot; x must be 0-{shot.width - 1} "
                f"and y 0-{shot.height - 1}"
            )
        return shot.to_screen(x, y)

    # --- tools ---
    def click(self, shot, x, y, button="left", action="click", end_x=None, end_y=None):
        btn = self.buttons.get(button)
        if btn is None:
            raise ValueError("button must be left, right or middle")
        start = self._point(shot, x, y)
        self.mouse.position = start
        time.sleep(0.05)

        if action == "click":
            self.mouse.click(btn, 1)
            return f"{button}-clicked at ({x}, {y})"
        if action == "double_click":
            self.mouse.click(btn, 2)
            return f"{button} double-clicked at ({x}, {y})"
        if action == "drag":
            end = self._point(shot, end_x, end_y)
            self.mouse.press(btn)
            try:
                time.sleep(0.05)
                for i in range(1, DRAG_STEPS + 1):
                    self.mouse.position = (
                        round(start[0] + (end[0] - start[0]) * i / DRAG_STEPS),
                        round(start[1] + (end[1] - start[1]) * i / DRAG_STEPS),
                    )
                    time.sleep(0.01)
                time.sleep(0.05)
            finally:
                self.mouse.release(btn)
            return f"dragged with {button} from ({x}, {y}) to ({end_x}, {end_y})"
        raise ValueError("action must be click, double_click or drag")

    def type(self, shot, text, x=None, y=None, submit=None):
        # With x and y it clicks the field first, so the model can never leave
        # a text field half done (clicked but not typed into).
        done = []
        if x is not None or y is not None:
            self.mouse.position = self._point(shot, x, y)
            time.sleep(0.05)
            self.mouse.click(self.buttons["left"], 1)
            time.sleep(FOCUS_DELAY)
            done.append(f"clicked ({x}, {y})")
        # Long text is pasted (Ctrl+V), which is instant, unless it has line
        # breaks (typed, they press Enter) or the clipboard can't be used.
        if len(text) >= PASTE_MIN_CHARS and "\n" not in text and self._paste(text):
            done.append(f"pasted {len(text)} characters")
            if submit:
                time.sleep(0.05)
                self.keyboard.press(self.keys["enter"])
                self.keyboard.release(self.keys["enter"])
                done.append("pressed Enter")
            return ", ".join(done)
        # pynput types each character as Unicode input and turns \n into Enter.
        # One character at a time with a tiny pause between them: sent all at
        # once, some apps drop or reorder keys. Every TYPE_CHUNK characters it
        # checks whether the user wants it to stop, to cut a long text short.
        for i, char in enumerate(text):
            if i % TYPE_CHUNK == 0 and self.should_stop():
                return ", ".join(done + [f"stopped by the user after typing {i} of "
                                         f"{len(text)} characters"])
            self.keyboard.type(char)
            time.sleep(TYPE_DELAY)
        done.append(f"typed {len(text)} characters")
        if submit:
            self.keyboard.press(self.keys["enter"])
            self.keyboard.release(self.keys["enter"])
            done.append("pressed Enter")
        return ", ".join(done)

    def _paste(self, text):
        """Paste `text` with Ctrl+V and put the user's clipboard text back
        afterwards. Returns False, having done nothing, when the clipboard
        holds something other than text (an image, copied files) that we
        couldn't put back, or can't be used: then the caller types instead."""
        try:
            previous = clipboard.get_text_if_only_text()
            clipboard.set_text(text)
        except Exception:
            return False
        ctrl = self.keys["control"]
        self.keyboard.press(ctrl)
        try:
            self.keyboard.press("v")
            self.keyboard.release("v")
        finally:
            self.keyboard.release(ctrl)
        time.sleep(PASTE_SETTLE)  # the app reads the clipboard after the keys arrive
        try:
            if previous:
                clipboard.set_text(previous)
            else:
                clipboard.clear()
        except Exception:
            pass  # the text was pasted; only the old clipboard couldn't be restored
        return True

    def keypress(self, shot, keys):
        if not keys:
            raise ValueError("keys must not be empty")
        resolved = [self._key(k) for k in keys]
        pressed = []
        try:
            for key in resolved:
                self.keyboard.press(key)
                pressed.append(key)
                time.sleep(0.02)
        finally:
            for key in reversed(pressed):
                self.keyboard.release(key)
        if self.keys["win"] in resolved:
            # Win and Win+R open the Start menu or Run box: give it time to
            # appear, or the next typed keys land in the old window.
            time.sleep(WIN_SETTLE)
        return "pressed " + "+".join(keys)

    def _hold_target(self, key, button):
        """(label, kind, pynput object) for hold/release's key or button."""
        if (key is None) == (button is None):
            raise ValueError("give either key or button")
        if key is not None:
            return f"key {key}", "key", self._key(key)
        btn = self.buttons.get(button)
        if btn is None:
            raise ValueError("button must be left, right or middle")
        return f"{button} mouse button", "button", btn

    def _move_for_button(self, shot, kind, x, y):
        if kind == "button" and (x is not None or y is not None):
            self.mouse.position = self._point(shot, x, y)
            time.sleep(0.05)

    def hold(self, shot, key=None, button=None, x=None, y=None):
        label, kind, target = self._hold_target(key, button)
        with self._held_lock:
            if label in self.held:
                return f"{label} is already held"
            self._move_for_button(shot, kind, x, y)
            (self.keyboard if kind == "key" else self.mouse).press(target)
            self.held[label] = (kind, target)
        return f"holding {label}"

    def release(self, shot, key=None, button=None, x=None, y=None):
        if key is None and button is None:
            released = self.release_all()
            return "released " + ", ".join(released) if released else "nothing was held"
        label, kind, target = self._hold_target(key, button)
        with self._held_lock:
            self._move_for_button(shot, kind, x, y)
            if self.held.pop(label, None) is None:
                return f"{label} wasn't held"
            (self.keyboard if kind == "key" else self.mouse).release(target)
        return f"released {label}"

    def release_all(self):
        """Let go of everything hold() pressed. Returns their labels."""
        with self._held_lock:
            held, self.held = self.held, {}
            for kind, target in held.values():
                try:
                    (self.keyboard if kind == "key" else self.mouse).release(target)
                except Exception:
                    pass
        return list(held)

    def scroll(self, shot, x, y, delta_x, delta_y):
        clamp = lambda v: max(-MAX_SCROLL_NOTCHES, min(MAX_SCROLL_NOTCHES, int(v)))
        delta_x, delta_y = clamp(delta_x), clamp(delta_y)
        self.mouse.position = self._point(shot, x, y)
        time.sleep(0.05)
        # pynput's positive dy scrolls up; ours scrolls down.
        self.mouse.scroll(delta_x, -delta_y)
        return f"scrolled ({delta_x}, {delta_y}) at ({x}, {y})"

    def _find(self, name, control_type, timeout_ms):
        from . import uia  # only here, so the rest works without UI Automation
        ms = DEFAULT_FIND_MS if timeout_ms is None else max(0, min(int(timeout_ms), MAX_WAIT_MS))
        found, seen = uia.find(name, control_type, timeout=ms / 1000, should_stop=self.should_stop)
        if found is None:
            if self.should_stop():
                raise ValueError(f"stopped by the user while looking for {name!r}")
            raise ValueError(f"no {control_type or 'control'} named {name!r} appeared within "
                             f"{ms} ms. Clickable controls on screen: {uia.describe_nearby(seen)}")
        return found

    @staticmethod
    def _where(shot, element):
        """The element's center in screenshot pixels, for the model."""
        x, y = shot.from_screen(*element.center)
        return f"{element!r} at ({x}, {y})"

    def click_element(self, shot, name, control_type=None, button="left", action="click",
                      timeout_ms=None):
        btn = self.buttons.get(button)
        if btn is None:
            raise ValueError("button must be left, right or middle")
        if action not in ("click", "double_click"):
            raise ValueError("action must be click or double_click")
        element = self._find(name, control_type, timeout_ms)
        self.mouse.position = element.center
        time.sleep(0.05)
        self.mouse.click(btn, 2 if action == "double_click" else 1)
        verb = "double-clicked" if action == "double_click" else "clicked"
        return f"{button}-{verb} {self._where(shot, element)}"

    def wait_for(self, shot, name, control_type=None, timeout_ms=None):
        return f"found {self._where(shot, self._find(name, control_type, timeout_ms))}"

    def run(self, name, args, shot):
        """Run one tool call. Returns a short result string for the model."""
        method = {"click": self.click, "type": self.type,
                  "keypress": self.keypress, "scroll": self.scroll,
                  "hold": self.hold, "release": self.release,
                  "click_element": self.click_element, "wait_for": self.wait_for}.get(name)
        if method is None:
            raise ValueError(f"unknown tool {name!r}")
        return method(shot, **args)
