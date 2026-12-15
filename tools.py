"""Tool schemas the model sees, and the code that carries them out on Windows.

The schemas use OpenAI-style function calling with "strict": true, so the
model's arguments always match the schema exactly (every property is listed in
"required"; optional ones are nullable).

All coordinates the model uses are pixels in the (shrunken) screenshot it was
shown. Computer.run() converts them to real screen pixels.
"""

import threading
import time


def tool(name, description, **params):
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

TOOLS = [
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
        "Type a whole string into the focused element in one go, e.g. "
        "type('python main.py'). Click the text field first if it isn't focused. A "
        "newline character presses Enter, so 'hello\\n' types and submits. Use keypress "
        "for shortcuts, not this.",
        text={"type": "string", "description": "The text to type."},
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
        "wait",
        "Do nothing for ms milliseconds, e.g. while a page or app is loading. A fresh "
        "screenshot follows. At most 10000.",
        ms={"type": "integer", "description": "Milliseconds to wait."},
    ),
]

MAX_WAIT_MS = 10_000
MAX_SCROLL_NOTCHES = 30
DRAG_STEPS = 20
TYPE_CHUNK = 8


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

    def type(self, shot, text):
        # pynput types each character as Unicode input and turns \n into Enter.
        # Typed in small chunks so the user can cut a long text short.
        for start in range(0, len(text), TYPE_CHUNK):
            if self.should_stop():
                return f"Stopped by the user after typing {start} of {len(text)} characters."
            self.keyboard.type(text[start:start + TYPE_CHUNK])
        return f"typed {len(text)} characters"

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

    def run(self, name, args, shot):
        """Run one tool call. Returns a short result string for the model."""
        method = {"click": self.click, "type": self.type,
                  "keypress": self.keypress, "scroll": self.scroll,
                  "hold": self.hold, "release": self.release}.get(name)
        if method is None:
            raise ValueError(f"unknown tool {name!r}")
        return method(shot, **args)
