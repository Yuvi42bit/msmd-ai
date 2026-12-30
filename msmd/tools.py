"""Tool schemas the model sees, and the code that carries them out on Windows.

The schemas use OpenAI-style function calling. They aren't "strict": strict
mode makes the model write out every optional field as null, and it can't start
the next step until it has. Leaving those fields out makes an answer about a
fifth shorter, so its steps start sooner. Computer.run() checks the arguments.

All coordinates the model uses are pixels in the (shrunken) screenshot it was
shown. Computer.run() converts them to real screen pixels.
"""

import threading
import time

from . import clipboard


def tool(name, description, /, **params):
    """A function schema. A parameter is a JSON-schema dict; it's required
    unless the dict has "optional": True."""
    required = [p for p, schema in params.items() if not schema.get("optional")]
    params = {p: {k: v for k, v in schema.items() if k != "optional"}
              for p, schema in params.items()}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": params,
                "required": required,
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
        "screenshot, origin at the top-left. Aim for the center of the target. Leave out "
        "button and action for a normal left click. action='double_click' to open files/icons or select "
        "a word, 'drag' to press at (x, y), move to (end_x, end_y) and release (sliders, "
        "moving windows, selecting text).",
        x={"type": "integer", "description": "X in screenshot pixels."},
        y={"type": "integer", "description": "Y in screenshot pixels."},
        button={"type": "string", "enum": ["left", "right", "middle"], "optional": True,
                "description": "Default left."},
        action={"type": "string", "enum": ["click", "double_click", "drag"], "optional": True,
                "description": "Default click."},
        end_x={"type": "integer", "optional": True, "description": "Where a drag ends (x)."},
        end_y={"type": "integer", "optional": True, "description": "Where a drag ends (y)."},
    ),
    tool(
        "type",
        "Click a text field, type a whole string into it and optionally press Enter, "
        "all in this one step. For any text field (search box, address bar, form "
        "field), give its x and y: the call clicks there, types, and presses Enter if "
        "submit is true. Never click the field in a separate step first. Leave out x "
        "and y only when the right field already has focus (e.g. right after opening "
        "a program). Use keypress for shortcuts, not this.",
        x={"type": "integer", "optional": True,
           "description": "X of the text field to click first, in screenshot pixels."},
        y={"type": "integer", "optional": True,
           "description": "Y of the text field to click first, in screenshot pixels."},
        text={"type": "string", "description": "The text to type."},
        submit={"type": "boolean", "optional": True,
                "description": "true presses Enter after typing. Default false."},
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
        "first; without them it stays where it is. Everything still held is released "
        "automatically when you finish the task or the user pauses, types or talks. "
        "Use keypress for ordinary shortcuts and click with action='drag' for simple drags.",
        key={"type": "string", "optional": True,
             "description": "Key to hold (same names as keypress)."},
        button={"type": "string", "enum": ["left", "right", "middle"], "optional": True,
                "description": "Mouse button to hold."},
        x={"type": "integer", "optional": True, "description": "Move the mouse here first (x)."},
        y={"type": "integer", "optional": True, "description": "Move the mouse here first (y)."},
    ),
    tool(
        "release",
        "Let go of a key or mouse button held with hold. With neither key nor button it "
        "releases everything held. For a mouse button, x and y move the mouse there "
        "before releasing (so hold + release at another point drags); without them it "
        "stays where it is.",
        key={"type": "string", "optional": True, "description": "Key to release."},
        button={"type": "string", "enum": ["left", "right", "middle"], "optional": True,
                "description": "Mouse button to release."},
        x={"type": "integer", "optional": True},
        y={"type": "integer", "optional": True},
    ),
    tool(
        "scroll",
        "Scroll with the mouse wheel while the mouse is over (x, y) (screenshot pixels). "
        "Deltas are wheel notches: positive delta_y scrolls down, negative scrolls up; "
        "positive delta_x scrolls right, negative left. About 5 notches moves a page a "
        "good part of a screen.",
        x=INT, y=INT, delta_y=INT, delta_x={"type": "integer", "optional": True},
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
        control_type={"type": "string", "optional": True,
                      "enum": ["button", "menuitem", "edit", "listitem", "tabitem",
                               "treeitem", "checkbox", "radiobutton", "combobox",
                               "hyperlink", "text"],
                      "description": "Only match this kind of control. Default any."},
        button={"type": "string", "enum": ["left", "right", "middle"], "optional": True,
                "description": "Default left."},
        action={"type": "string", "enum": ["click", "double_click"], "optional": True,
                "description": "Default click."},
        timeout_ms={"type": "integer", "optional": True,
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
        control_type={"type": "string", "optional": True,
                      "enum": ["button", "menuitem", "edit", "listitem", "tabitem",
                               "treeitem", "checkbox", "radiobutton", "combobox",
                               "hyperlink", "text", "window"],
                      "description": "Only match this kind of control. Default any."},
        timeout_ms={"type": "integer", "optional": True,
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


def _step_schema(step_tool):
    """A step tool's schema as one kind of item in the steps list: its own
    parameters plus "tool", its name."""
    fn = step_tool["function"]
    props = {"tool": {"type": "string", "enum": [fn["name"]]}, **fn["parameters"]["properties"]}
    return {"type": "object", "description": f"{fn['name']}: {fn['description']}",
            "properties": props, "required": list(props), "additionalProperties": False}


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
            "when these steps finish the whole task. Leave out every optional field you "
            "don't need."),
        "parameters": {
            "type": "object",
            "properties": {"steps": {
                "type": "array",
                "items": {"anyOf": [_step_schema(t) for t in STEP_TOOLS]},
                "description": "The actions to run, in order.",
            }, "done": {
                "type": "string",
                "description": (
                    "Leave this out unless these steps finish the user's whole request and their "
                    "result is predictable (typing, saving, simple clicks): then a one-line "
                    "summary for the user. If the last step is a wait_for, finding it confirms the "
                    "result and the task ends right away; otherwise you get one screenshot to "
                    "confirm it worked. It is ignored if any step fails."),
            }, "shows": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Always with done, unless the last step is a wait_for: 1 to 3 words the app "
                    "itself will newly show if it worked, like ['saved', 'added'], ['sent'] or a "
                    "new window's title. Not what you typed, and nothing that's on screen already. "
                    "Seeing one ends the task right away. If none shows up nothing is lost, so "
                    "guess."),
            }, "next": {
                "type": "string",
                "description": (
                    "While these steps run, think ahead: what you expect to see and do after "
                    "them, in under 12 words, e.g. 'results load, then click the first video'. "
                    "You see it again next turn. Leave it out when you set done."),
            }},
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
}]

MAX_WAIT_MS = 10_000
DEFAULT_FIND_MS = 2_000   # how long click_element / wait_for wait by default
MAX_SCROLL_NOTCHES = 30
DRAG_STEPS = 20
TYPE_CHUNK = 8          # check whether the user wants it to stop every this many characters
TYPE_DELAY = 0.004      # seconds between characters, so fast typing doesn't come out garbled
MOVE_SETTLE = 0.01      # seconds between moving the mouse and clicking
WIN_SETTLE = 0.5        # seconds to wait at most after a Win shortcut for the Start menu or Run box
WIN_READY = 0.1         # seconds the Start menu or Run box gets once it's in front, to take keys
FOCUS_DELAY = 0.06      # seconds after type() clicks a field, so it has focus before the first key
FIELD_WAIT = 1.5        # seconds type() waits at most for a text field that's still opening
PASTE_MIN_CHARS = 20    # longer text is pasted through the clipboard instead of typed key by key
PASTE_SETTLE = 0.3      # seconds the app gets to read the clipboard before it's put back (this
                        # runs in the background: only steps that could notice wait for it)
PASTE_KEY_GAP = 0.08    # seconds between Ctrl+V and Enter


def _normalize(name):
    return str(name).strip().lower().replace(" ", "").replace("_", "").replace("-", "")


def _foreground_window():
    """Handle of the window in front, or None if we can't tell."""
    try:
        import ctypes
        return ctypes.windll.user32.GetForegroundWindow()
    except Exception:
        return None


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
        self._paste_lock = threading.Lock()
        self._opener = None  # the screenshot whose steps last did something that may open a new
                             # screen (a click, a shortcut, Enter), until type() has checked
        self._pasted = None  # the last paste, until the user's clipboard is put back:
                             # {"previous": text, "due": time, "timer": Timer}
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
        time.sleep(MOVE_SETTLE)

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
            point = self._point(shot, x, y)
            if self._opener is shot:
                # A step of this same answer may have opened the form this
                # field is on: don't type before the field is there.
                self._wait_for_field(point)
            self.mouse.position = point
            time.sleep(MOVE_SETTLE)
            self.mouse.click(self.buttons["left"], 1)
            time.sleep(FOCUS_DELAY)
            done.append(f"clicked ({x}, {y})")
        # Long text is pasted (Ctrl+V), which is instant, unless it has line
        # breaks (typed, they press Enter) or the clipboard can't be used.
        if len(text) >= PASTE_MIN_CHARS and "\n" not in text and self._paste(text):
            done.append(f"pasted {len(text)} characters")
            if submit:
                time.sleep(PASTE_KEY_GAP)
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

    def _wait_for_field(self, point):
        self._opener = None
        try:
            from . import uia
            uia.wait_for_field(point, FIELD_WAIT, self.should_stop)
        except Exception:
            pass   # can't tell what's on screen there: just type

    def _paste(self, text):
        """Paste `text` with Ctrl+V. The user's clipboard text is put back
        PASTE_SETTLE later, without holding up the next step. Returns False, having done nothing, when the clipboard
        holds something other than text (an image, copied files) that we
        couldn't put back, or can't be used: then the caller types instead."""
        self.finish_paste()  # an earlier paste first gets its time, then the clipboard back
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
        # The app reads the clipboard after the keys arrive, so put it back later.
        timer = threading.Timer(PASTE_SETTLE, self.finish_paste)
        timer.daemon = True
        with self._paste_lock:
            self._pasted = {"previous": previous, "due": time.monotonic() + PASTE_SETTLE,
                            "timer": timer}
        timer.start()
        return True

    def finish_paste(self):
        """If the last paste still has the clipboard, wait until the app has
        had time to read it, then put the user's own text back."""
        with self._paste_lock:
            job, self._pasted = self._pasted, None
            if job is None:
                return
            job["timer"].cancel()
            time.sleep(max(0.0, job["due"] - time.monotonic()))
            try:
                if job["previous"]:
                    clipboard.set_text(job["previous"])
                else:
                    clipboard.clear()
            except Exception:
                pass  # the text was pasted; only the old clipboard couldn't be restored

    def keypress(self, shot, keys):
        if not keys:
            raise ValueError("keys must not be empty")
        resolved = [self._key(k) for k in keys]
        uses_win = self.keys["win"] in resolved
        before = _foreground_window() if uses_win else None
        pressed = []
        try:
            for key in resolved:
                self.keyboard.press(key)
                pressed.append(key)
                if len(resolved) > 1:
                    time.sleep(0.01)
        finally:
            for key in reversed(pressed):
                self.keyboard.release(key)
        if uses_win:
            self._wait_for_new_window(before)
        return "pressed " + "+".join(keys)

    def _wait_for_new_window(self, before):
        """Win and Win+R open the Start menu or Run box: wait until it's in
        front (at most WIN_SETTLE), or the next typed keys land in the old
        window. `before` is the window that was in front."""
        end = time.monotonic() + WIN_SETTLE
        while time.monotonic() < end and not self.should_stop():
            time.sleep(0.01)
            now = _foreground_window()
            if before and now and now != before:  # 0 while Windows is switching
                time.sleep(WIN_READY)
                return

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
            time.sleep(0.05)  # drags need the slower pace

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

    def scroll(self, shot, x, y, delta_y, delta_x=0):
        clamp = lambda v: max(-MAX_SCROLL_NOTCHES, min(MAX_SCROLL_NOTCHES, int(v)))
        delta_x, delta_y = clamp(delta_x), clamp(delta_y)
        self.mouse.position = self._point(shot, x, y)
        time.sleep(MOVE_SETTLE)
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
        self.mouse.position = element.settle().center  # menus slide while they open
        time.sleep(MOVE_SETTLE)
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
        if name not in ("type", "wait_for"):
            # A click or shortcut may copy or paste: the clipboard has to hold
            # the user's own text by then. (type sorts it out itself.)
            self.finish_paste()
        result = method(shot, **args)
        if name in ("click", "click_element", "keypress") or (name == "type" and args.get("submit")):
            self._opener = shot
        return result
