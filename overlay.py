"""A small always-on-top pop-up at the top of the screen showing what the bot
is doing: thinking (live), its replies, the action it's taking, and whether
you're dictating, typing or have it paused.

You see it, the AI doesn't: the window is excluded from screen capture
(Windows 10 2004+), so it never shows up in the bot's screenshots. On older
Windows it's hidden for the instant each screenshot is taken instead. Clicks
go straight through it, so it never blocks the bot or you.
"""

import queue
import sys
import threading
import time

WIDTH = 640                 # at 100% display scaling
TOP_MARGIN = 10
OPACITY = 0.93
MAX_REASONING_CHARS = 260   # show the tail of long text so it stays small
MAX_REPLY_CHARS = 700
COLLAPSE_AFTER = 45         # seconds idle before the reply is tucked away

BG = "#1f1f1f"
FG = "#f2f2f2"
DIM = "#9a9a9a"
COLORS = {
    "listening": "#ff4d4f", "transcribing": "#b37feb", "paused": "#faad14",
    "typing": "#40a9ff", "thinking": "#36cfc9", "replanning": "#36cfc9",
    "acting": "#73d13d", "error": "#ff4d4f", "idle": "#8c8c8c",
}

# Windows constants
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020   # clicks pass through
WS_EX_TOOLWINDOW = 0x00000080    # no taskbar button
WS_EX_NOACTIVATE = 0x08000000    # never takes focus
WS_EX_TOPMOST = 0x00000008
WDA_EXCLUDEFROMCAPTURE = 0x11
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


def describe_tool(name, args):
    """click {x: 5, ...} -> 'click at (5, 9)' etc., for the status line."""
    try:
        if name == "click":
            action = args.get("action", "click").replace("_", " ")
            where = f"({args.get('x')}, {args.get('y')})"
            if args.get("action") == "drag":
                return f"drag {where} -> ({args.get('end_x')}, {args.get('end_y')})"
            button = args.get("button", "left")
            return f"{'' if button == 'left' else button + ' '}{action} at {where}"
        if name == "type":
            text = args.get("text", "").replace("\n", "↵")
            return f'typing "{text[:40]}{"..." if len(text) > 40 else ""}"'
        if name == "keypress":
            return "pressing " + "+".join(args.get("keys", []))
        if name == "scroll":
            return f"scrolling at ({args.get('x')}, {args.get('y')})"
        if name == "wait":
            return f"waiting {args.get('ms')} ms"
    except Exception:
        pass
    return name


def tail(text, limit):
    text = text.strip()
    return text if len(text) <= limit else "..." + text[-limit:].lstrip()


class OverlayState:
    """What the pop-up shows, worked out from agent events and flags.
    Kept separate from the window so it can be tested without a screen."""

    def __init__(self):
        self.state = "idle"
        self.reasoning = ""
        self.reply = ""
        self.tool = ""
        self.voice = ""            # "", "listening" or "transcribing"
        self.thinking_since = 0.0
        self.last_change = time.time()

    def handle(self, kind, data):
        self.last_change = time.time()
        if kind == "turn":
            self.reasoning = ""
            self.reply = ""
            self.tool = ""
        elif kind == "reasoning":
            self.reasoning += data.get("text", "")
        elif kind == "text":
            self.reply += data.get("text", "")
        elif kind == "tool":
            self.tool = describe_tool(data.get("name", ""), data.get("args") or {})
        elif kind == "done":
            self.reply = data.get("text") or self.reply
            self.reasoning = ""
        elif kind == "status":
            if data.get("state") == "thinking" and self.state != "thinking":
                self.thinking_since = time.time()
            self.state = data.get("state", self.state)
        elif kind == "voice":
            self.voice = data.get("state", "")

    def view(self, paused=False, typing=False, now=None):
        """Returns (color_key, status_text, reasoning_text, reply_text)."""
        now = now or time.time()
        if self.voice == "listening":
            key, status = "listening", "Listening... release Shift to send"
        elif self.voice == "transcribing":
            key, status = "transcribing", "Transcribing..."
        elif paused:
            key, status = "paused", "Paused - Shift+P to resume"
        elif typing:
            key, status = "typing", "You're typing - bot is holding still"
        elif self.state == "thinking":
            secs = int(now - self.thinking_since)
            key, status = "thinking", "Thinking..." + (f" {secs}s" if secs >= 2 else "")
        elif self.state == "replanning":
            key, status = "replanning", "Got your message - re-planning..."
        elif self.state == "acting":
            key, status = "acting", "Working: " + (self.tool or "...")
        elif self.state == "error":
            key, status = "error", "Couldn't reach the model - see the terminal"
        else:
            key, status = "idle", "Ready - hold Shift to talk, or type in the terminal"

        reasoning = ""
        if self.state == "thinking" and self.reasoning:
            reasoning = tail(self.reasoning.replace("**", ""), MAX_REASONING_CHARS)
        reply = tail(self.reply, MAX_REPLY_CHARS) if self.reply else ""
        if self.state == "idle" and now - self.last_change > COLLAPSE_AFTER:
            reply = ""
        return key, status, reasoning, reply


class Overlay:
    def __init__(self, agent):
        self.agent = agent
        self.model = OverlayState()
        self.events = queue.Queue()
        self.excluded_from_capture = False
        self._requests = queue.Queue()   # ("hide"|"show", Event) from other threads
        self._ready = threading.Event()
        self._hwnd = None
        agent.add_listener(lambda kind, data: self.events.put((kind, data)))

    # --- called from other threads ---
    def set_voice(self, state):
        self.events.put(("voice", {"state": state}))

    def wrap_capture(self, capture):
        """Return a capture function that keeps the pop-up out of screenshots
        even where Windows can't exclude it (hides it for that instant)."""
        def wrapped():
            if self.excluded_from_capture or not self._ready.is_set():
                return capture()
            self._request("hide")
            try:
                return capture()
            finally:
                self._request("show", wait=False)
        return wrapped

    def _request(self, what, wait=True):
        done = threading.Event()
        self._requests.put((what, done))
        if wait:
            done.wait(0.5)
            time.sleep(0.03)  # let the screen redraw without it

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(3)
        return self

    # --- the window (its own thread) ---
    def _run(self):
        import tkinter as tk
        import tkinter.font as tkfont

        windows = sys.platform == "win32"
        user32 = None
        if windows:
            import ctypes
            user32 = ctypes.windll.user32
            focused_before = user32.GetForegroundWindow()

        root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BG)
        scale = root.winfo_fpixels("1i") / 96.0
        width = int(WIDTH * scale)
        pad = int(12 * scale)
        wrap = width - 2 * pad

        frame = tk.Frame(root, bg=BG, padx=pad, pady=int(8 * scale))
        frame.pack(fill="both", expand=True)
        header = tk.Frame(frame, bg=BG)
        header.pack(fill="x")
        dot = tk.Label(header, text="●", bg=BG, fg=COLORS["idle"], font=("Segoe UI", 11))
        dot.pack(side="left")
        status = tk.Label(header, text="", bg=BG, fg=FG, font=("Segoe UI Semibold", 10), anchor="w")
        status.pack(side="left", padx=(int(6 * scale), 0))
        italic = tkfont.Font(family="Segoe UI", size=9, slant="italic")
        thinking = tk.Label(frame, text="", bg=BG, fg=DIM, font=italic, justify="left",
                            anchor="w", wraplength=wrap)
        reply = tk.Label(frame, text="", bg=BG, fg=FG, font=("Segoe UI", 10), justify="left",
                         anchor="w", wraplength=wrap)

        root.update_idletasks()
        if windows:
            self._style_window(root, user32)
        root.attributes("-alpha", OPACITY)

        shown = {"value": None}
        visible = {"value": True}

        def place():
            root.update_idletasks()
            height = frame.winfo_reqheight()
            x = (root.winfo_screenwidth() - width) // 2
            root.geometry(f"{width}x{height}+{x}+{TOP_MARGIN}")

        def tick():
            while True:  # hide/show requests from the capture thread
                try:
                    what, done = self._requests.get_nowait()
                except queue.Empty:
                    break
                if what == "hide" and visible["value"]:
                    if self._hwnd:
                        user32.ShowWindow(self._hwnd, SW_HIDE)
                    else:
                        root.withdraw()
                    visible["value"] = False
                elif what == "show" and not visible["value"]:
                    if self._hwnd:  # show without taking focus
                        user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
                    else:
                        root.deiconify()
                    visible["value"] = True
                root.update_idletasks()
                done.set()

            while True:
                try:
                    kind, data = self.events.get_nowait()
                except queue.Empty:
                    break
                self.model.handle(kind, data)

            view = self.model.view(
                paused=self.agent.manual_pause.is_set(),
                typing=self.agent.typing_pause.is_set(),
            )
            if view != shown["value"]:
                shown["value"] = view
                key, status_text, reasoning_text, reply_text = view
                dot.configure(fg=COLORS[key])
                status.configure(text=status_text)
                for label, text in ((thinking, reasoning_text), (reply, reply_text)):
                    label.configure(text=text)
                    if text and not label.winfo_manager():
                        label.pack(fill="x", pady=(int(4 * scale), 0))
                    elif not text and label.winfo_manager():
                        label.pack_forget()
                place()
            root.after(50, tick)

        place()
        if windows and user32.GetForegroundWindow() != focused_before:
            user32.SetForegroundWindow(focused_before)  # don't steal focus from the terminal
        self._ready.set()
        root.after(50, tick)
        root.mainloop()

    def _style_window(self, root, user32):
        import ctypes

        hwnd = self._hwnd = int(root.wm_frame(), 16)
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
        )
        try:
            self.excluded_from_capture = bool(
                user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
        except (AttributeError, OSError):
            self.excluded_from_capture = False
        try:  # rounded corners on Windows 11
            pref = ctypes.c_int(DWMWCP_ROUND)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref))
        except (AttributeError, OSError):
            pass
