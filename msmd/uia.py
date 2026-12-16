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
import threading
import time

POLL_SECONDS = 0.1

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
    def __init__(self, name, control_type, rect):
        self.name = name
        self.control_type = control_type
        self.rect = rect   # (left, top, right, bottom) in real screen pixels

    @property
    def center(self):
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2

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


def elements():
    """Every on-screen control in the windows _roots() picks, topmost window first."""
    auto, UIA, request, condition = _client()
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
                out.append(Element(name, kind, rect))
    return out


def _clean(text):
    """Lower case, no '&' shortcut marks, no trailing '...', single spaces."""
    text = str(text).replace("&", "").replace("…", "").casefold()
    return " ".join(text.rstrip(". ").split())


def best_match(candidates, name, control_type=None):
    """The control that matches `name` best: exact over starts-with over
    contains, clickable controls over labels, then the topmost one."""
    want = _clean(name)
    kind = (control_type or "").replace(" ", "").replace("_", "").lower() or None
    best, best_score = None, None
    for order, el in enumerate(candidates):
        if kind and el.control_type != kind:
            continue
        have = _clean(el.name)
        if have == want:
            closeness = 0
        elif have.startswith(want):
            closeness = 1
        elif want in have:
            closeness = 2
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
    while True:
        seen = elements()
        match = best_match(seen, name, control_type)
        if match or time.time() >= end or should_stop():
            return match, seen
        time.sleep(POLL_SECONDS)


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
