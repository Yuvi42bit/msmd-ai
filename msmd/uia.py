"""Finds controls on screen by their name, with Windows UI Automation.

This lets the model plan several steps ahead in one turn: "click File, then
click_element('Save As')". The second step runs as soon as the menu item
appears, wherever it appears, without a new screenshot or a new model call.

It searches the foreground app (all of its visible windows, so its dialogs
count) plus any open pop-up menus. Needs the comtypes package; without it,
available() is False and find() raises.
"""

import ctypes
import ctypes.wintypes as wt
import os
import re
import threading
import time

POLL_SECONDS = 0.03
WINDOW_READY = 0.1      # seconds a window that just opened gets before it's used, to take keys
MOVE_CHECK = 0.02       # settle(): seconds between two looks at where a control is
MOVE_LIMIT = 0.3        # settle(): give up waiting for it to stop moving after this

# UI Automation control type ids -> the names the model uses.
CONTROL_TYPES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox",
    50004: "edit", 50005: "hyperlink", 50006: "image", 50007: "listitem",
    50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
    50012: "progressbar", 50013: "radiobutton", 50014: "scrollbar", 50015: "slider",
    50016: "spinner", 50017: "statusbar", 50018: "tab", 50019: "tabitem",
    50020: "text", 50021: "toolbar", 50022: "tooltip", 50023: "tree",
    50024: "treeitem", 50025: "custom", 50026: "group", 50027: "thumb",
    50028: "datagrid", 50029: "dataitem", 50030: "document", 50031: "splitbutton",
    50032: "window", 50033: "pane", 50034: "header", 50035: "headeritem",
    50036: "table", 50037: "titlebar", 50038: "separator",
}
# When several controls have the name, these win over labels and panes.
CLICKABLE = {"button", "checkbox", "combobox", "edit", "hyperlink", "listitem",
             "menuitem", "radiobutton", "splitbutton", "tabitem", "treeitem", "dataitem"}

_local = threading.local()   # COM objects belong to the thread that made them
_import_error = None
try:
    import comtypes
    import comtypes.client
except ImportError as e:   # pragma: no cover - depends on the machine
    comtypes = None
    _import_error = e


def available():
    return comtypes is not None


class Element:
    def __init__(self, name, control_type, rect, raw=None):
        self.name = name
        self.control_type = control_type
        self.rect = rect   # (left, top, right, bottom) in real screen pixels
        self.raw = raw     # the UI Automation element, to ask where it is now

    @property
    def center(self):
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2

    def settle(self):
        """Wait until the control stops moving (menus and dialogs slide in
        while they open) and update its position. Returns self."""
        end = time.monotonic() + MOVE_LIMIT
        while self.raw is not None and time.monotonic() < end:
            time.sleep(MOVE_CHECK)
            try:
                r = self.raw.CurrentBoundingRectangle
            except Exception:
                break   # it's gone or doesn't answer: use the last known place
            rect = (r.left, r.top, r.right, r.bottom)
            if rect == self.rect or rect[2] <= rect[0] or rect[3] <= rect[1]:
                break
            self.rect = rect
        return self

    def __repr__(self):
        return f"{self.control_type} {self.name!r}"


def _client():
    """(IUIAutomation, its type library, cache request, condition) for this thread."""
    cached = getattr(_local, "client", None)
    if cached:
        return cached
    if comtypes is None:
        raise RuntimeError(f"UI Automation needs the comtypes package ({_import_error}); "
                           f"run: pip install comtypes")
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:
        pass   # this thread already set up COM, which is fine
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as UIA
    auto = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
    # Fetch every property we need in one call per window: walking the tree
    # one element at a time from Python is far too slow for big apps.
    request = auto.CreateCacheRequest()
    for prop in (UIA.UIA_NamePropertyId, UIA.UIA_ControlTypePropertyId,
                 UIA.UIA_BoundingRectanglePropertyId):
        request.AddProperty(prop)
    condition = auto.CreatePropertyCondition(UIA.UIA_IsOffscreenPropertyId, False)
    _local.client = (auto, UIA, request, condition)
    return _local.client


_user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
_MENU_CLASS = "#32768"   # classic pop-up and context menus are their own windows


def _roots():
    """Top-level windows to search, topmost first: open pop-up menus and every
    visible window of the foreground app."""
    foreground = _user32.GetForegroundWindow()
    fg_pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(foreground, ctypes.byref(fg_pid))
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(hwnd, cls, 64)
        if pid.value == fg_pid.value or cls.value == _MENU_CLASS:
            found.append(hwnd)
        return True

    _user32.EnumWindows(visit, 0)   # z-order, topmost first
    if foreground and foreground not in found:
        found.insert(0, foreground)
    return found


def _cloaked(hwnd):
    """True for windows Windows keeps but doesn't show, e.g. suspended Store apps."""
    value = wt.DWORD()
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), 14, ctypes.byref(value), ctypes.sizeof(value))   # DWMWA_CLOAKED
    except Exception:
        return False
    return bool(value.value)


def where_visible(window):
    """(its rectangle, [those of the windows on top of it]), or None if it's
    closed, minimized or not the kind of window that can be found."""
    above, found = [], []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        rect, pid = wt.RECT(), wt.DWORD()
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return hwnd != window
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        box = (rect.left, rect.top, rect.right, rect.bottom)
        if hwnd == window:
            found.append(box)
            return False
        # Screenshots show what's behind MSMD's own pop-up and see-through windows.
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        see_through = _user32.GetWindowLongW(hwnd, -20) & 0x20   # GWL_EXSTYLE, WS_EX_TRANSPARENT
        if pid.value != os.getpid() and not see_through and not _cloaked(hwnd):
            above.append(box)
        return True

    _user32.EnumWindows(visit, 0)   # z-order, topmost first
    return (found[0], above) if found else None


def windows():
    """The windows _roots() picks as Elements, without UI Automation: instant,
    even for apps with thousands of controls."""
    out = []
    for hwnd in _roots():
        if _cloaked(hwnd):
            continue
        title = ctypes.create_unicode_buffer(256)
        rect = wt.RECT()
        _user32.GetWindowTextW(hwnd, title, 256)
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if title.value.strip() and rect.right > rect.left and rect.bottom > rect.top:
            out.append(Element(title.value, "window", (rect.left, rect.top, rect.right, rect.bottom)))
    return out


def elements(name=None):
    """Every on-screen control in the windows _roots() picks, topmost window
    first. With `name`, only those called exactly that (any case): the app
    does the filtering, which is much faster than fetching them all."""
    auto, UIA, request, condition = _client()
    if name is not None:
        named = auto.CreatePropertyConditionEx(UIA.UIA_NamePropertyId, name,
                                               UIA.PropertyConditionFlags_IgnoreCase)
        condition = auto.CreateAndCondition(named, condition)
    out = []
    for hwnd in _roots():
        try:
            root = auto.ElementFromHandle(hwnd)
            found = root.FindAllBuildCache(UIA.TreeScope_Subtree, condition, request)
        except Exception:
            continue   # the window closed or doesn't answer; skip it
        for i in range(found.Length):
            el = found.GetElement(i)
            try:
                name = el.CachedName or ""
                r = el.CachedBoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
                kind = CONTROL_TYPES.get(el.CachedControlType, "other")
            except Exception:
                continue
            if name.strip() and rect[2] > rect[0] and rect[3] > rect[1]:
                out.append(Element(name, kind, rect, el))
    return out


def _clean(text):
    """Lower case, no '&' shortcut marks, no trailing '...', single spaces."""
    text = str(text).replace("&", "").replace("…", "").casefold()
    return " ".join(text.rstrip(". ").split())


def best_match(candidates, name, control_type=None, loose=True):
    """The control that matches `name` best: exact over starts-with over
    contains, clickable controls over labels, then the topmost one. A part of
    a name has to be whole words ('Save' isn't in 'Contact saved'), unless
    `loose`, where it's better than nothing."""
    want = _clean(name)
    words = re.compile(rf"(?<!\w){re.escape(want)}(?!\w)")
    kind = (control_type or "").replace(" ", "").replace("_", "").lower() or None
    best, best_score = None, None
    for order, el in enumerate(candidates):
        if kind and el.control_type != kind:
            continue
        have = _clean(el.name)
        if have == want:
            closeness = 0
        elif want and words.match(have):
            closeness = 1
        elif want and words.search(have):
            closeness = 2
        elif loose and want in have:
            closeness = 3
        else:
            continue
        score = (closeness, el.control_type not in CLICKABLE, order)
        if best_score is None or score < best_score:
            best, best_score = el, score
    return best


def find(name, control_type=None, timeout=2.0, should_stop=lambda: False):
    """Wait up to `timeout` seconds for a control called `name` (case and
    '...' ignored; a partial name works too). Returns (element or None, the
    controls seen on the last try)."""
    end = time.time() + timeout
    first_look = True
    while True:
        # A match on part of a word only counts once the time is up: before
        # that, the right control may still be about to appear.
        match, seen = _look(name, control_type, loose=time.time() >= end)
        if match and match.control_type == "window" and not first_look:
            time.sleep(WINDOW_READY)
        if match or time.time() >= end or should_stop():
            return match, seen
        first_look = False
        time.sleep(POLL_SECONDS)


def _look(name, control_type, loose):
    """One look at the screen, quickest way first: window titles, then
    controls with exactly this name, then every control."""
    if control_type == "window":
        try:
            match = best_match(windows(), name, control_type, loose=False)
            if match:
                return match, []
        except Exception:
            pass
    else:
        try:
            seen = elements(str(name).strip())
            match = best_match(seen, name, control_type, loose=False)
            if match:
                return match, seen
        except Exception:
            pass   # e.g. an old Windows without the filter: look through everything
    seen = elements()
    return best_match(seen, name, control_type, loose), seen


FIELDS = {"edit", "combobox", "spinner", "document"}   # what you can type into


def wait_for_field(point, timeout, should_stop=lambda: False):
    """Wait up to `timeout` seconds until there's something to type into at
    `point` (real screen pixels). True if there is."""
    end = time.time() + timeout
    while True:
        if kind_at(point) in FIELDS:
            return True
        if time.time() >= end or should_stop():
            return False
        time.sleep(POLL_SECONDS)


def names():
    """The names of everything on screen in the app in front."""
    return {el.name for el in windows() + elements()}


def shows(texts, before):
    """True if something new on screen (its name isn't in `before`) is called
    one of `texts`, or has it in its name as whole words."""
    for look in (windows, elements):
        new = [el for el in look() if el.name not in before]
        if any(best_match(new, text, loose=False) for text in texts):
            return True
    return False


def kind_at(point):
    """Control type of whatever is on screen at `point`."""
    auto = _client()[0]
    element = auto.ElementFromPoint(wt.POINT(*point))
    return CONTROL_TYPES.get(element.CurrentControlType, "other")


def describe_nearby(seen, limit=12):
    """A short list of clickable controls that are on screen, for error messages."""
    names, out = set(), []
    for el in seen:
        if el.control_type in CLICKABLE and el.name not in names:
            names.add(el.name)
            out.append(f"{el.control_type} {el.name.strip()[:40]!r}")
            if len(out) >= limit:
                break
    return ", ".join(out) or "none"
