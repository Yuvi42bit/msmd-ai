"""A small always-on-top pop-up at the top of the screen showing what the bot
is doing: thinking (live), its replies, the action it's taking, and whether
you're dictating, typing or have it paused.

You see it, the AI doesn't: the window is excluded from screen capture
(Windows 10 version 2004 or later), so it never shows up in the bot's
screenshots. Drag it to move it, drag the corner grip to resize it, and
double-click it to put it back. While the bot is working, clicks go straight
through it, so it never blocks the bot's clicks.
"""

import ctypes
import queue
import threading
import time

import mascot

WIDTH = 640                 # at 100% display scaling
TOP_MARGIN = 10
OPACITY = 0.93
MAX_REASONING_CHARS = 260   # show the tail of long text so it stays small
MAX_REPLY_CHARS = 700
MIN_WIDTH, MIN_HEIGHT = 260, 40   # smallest size you can drag it to (at 100% scaling)
COLLAPSE_AFTER = 45         # seconds idle before the reply is tucked away

BG = "#1f1f1f"
FG = "#f2f2f2"
DIM = "#9a9a9a"
COLORS = {
    "listening": "#ff4d4f", "transcribing": "#fadb14", "paused": "#8b5a2b",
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
        if name in ("hold", "release"):
            what = args.get("key") or (f"{args.get('button')} mouse button"
                                       if args.get("button") else "everything")
            return f"{'holding' if name == 'hold' else 'releasing'} {what}"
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
        self.voice_text = ""       # what's been heard so far while dictating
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
            if self.voice != "transcribing":
                self.voice_text = ""   # a new dictation, or the last one is finished
        elif kind == "voice_text":
            self.voice_text = data.get("text", "")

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
        if self.voice and self.voice_text:
            # Shown in the thinking line, which is otherwise empty while you talk.
            reasoning = tail(self.voice_text, MAX_REPLY_CHARS)
        elif self.state == "thinking" and self.reasoning:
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
        self._ready = threading.Event()
        agent.add_listener(lambda kind, data: self.events.put((kind, data)))

    # --- called from other threads ---
    def set_voice(self, state):
        self.events.put(("voice", {"state": state}))

    def set_voice_text(self, text):
        self.events.put(("voice_text", {"text": text}))

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(3)
        return self

    # --- the window (its own thread) ---
    def _run(self):
        import tkinter as tk
        import tkinter.font as tkfont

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
        pixel = max(2, round(3 * scale))
        monkey_canvas = tk.Canvas(header, bg=BG, highlightthickness=0,
                                  width=mascot.WIDTH * pixel, height=mascot.HEIGHT * pixel)
        monkey_canvas.pack(side="left")
        monkey = mascot.Mascot(root, monkey_canvas, pixel)
        dot = tk.Label(header, text="●", bg=BG, fg=COLORS["idle"], font=("Segoe UI", 11))
        dot.pack(side="left")
        status = tk.Label(header, text="", bg=BG, fg=FG, font=("Segoe UI Semibold", 10), anchor="w")
        status.pack(side="left", padx=(int(6 * scale), 0))
        italic = tkfont.Font(family="Segoe UI", size=9, slant="italic")
        thinking = tk.Label(frame, text="", bg=BG, fg=DIM, font=italic, justify="left",
                            anchor="w", wraplength=wrap)
        reply = tk.Label(frame, text="", bg=BG, fg=FG, font=("Segoe UI", 10), justify="left",
                         anchor="w", wraplength=wrap)

        grip = tk.Label(root, text="\u25e2", bg=BG, fg=DIM, font=("Segoe UI", 8),
                        cursor="size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")

        root.update_idletasks()
        hwnd = self._style_window(root, user32)
        root.attributes("-alpha", OPACITY)
        root.configure(cursor="fleur")

        shown = {"value": None}
        # Where you dragged it and the size you gave it (None: the defaults:
        # centered at the top, as tall as its text).
        user = {"pos": None, "size": None, "drag": None, "through": None}

        def place():
            w = user["size"][0] if user["size"] else width
            for label in (thinking, reply):
                label.configure(wraplength=max(50, w - 2 * pad))
            root.update_idletasks()
            h = user["size"][1] if user["size"] else frame.winfo_reqheight()
            x, y = user["pos"] or ((root.winfo_screenwidth() - w) // 2, TOP_MARGIN)
            root.geometry(f"{w}x{h}+{x}+{y}")

        def start_drag(event, mode):
            user["drag"] = (mode, event.x_root, event.y_root, root.winfo_x(), root.winfo_y(),
                            root.winfo_width(), root.winfo_height())
            return "break"

        def drag(event):
            if not user["drag"]:
                return "break"
            mode, x0, y0, wx, wy, ww, wh = user["drag"]
            dx, dy = event.x_root - x0, event.y_root - y0
            if mode == "move":
                user["pos"] = (wx + dx, wy + dy)
            else:
                user["pos"] = (wx, wy)
                user["size"] = (max(int(MIN_WIDTH * scale), ww + dx),
                                max(int(MIN_HEIGHT * scale), wh + dy))
            place()
            return "break"

        def end_drag(event):
            user["drag"] = None
            return "break"

        def reset(event):
            user.update(pos=None, size=None, drag=None)
            place()
            return "break"

        root.bind("<ButtonPress-1>", lambda e: start_drag(e, "move"))
        root.bind("<B1-Motion>", drag)
        root.bind("<ButtonRelease-1>", end_drag)
        root.bind("<Double-Button-1>", reset)
        grip.bind("<ButtonPress-1>", lambda e: start_drag(e, "resize"))
        grip.bind("<B1-Motion>", drag)
        grip.bind("<ButtonRelease-1>", end_drag)

        def update_click_through():
            # Click-through while the bot is on a task (it can't see the pop-up,
            # so it must never click on it); movable whenever it's idle or paused.
            through = self.agent.busy and not self.agent.manual_pause.is_set()
            if user["drag"]:
                through = False
            if through != user["through"]:
                user["through"] = through
                self._set_click_through(hwnd, user32, through)

        def tick():
            while True:
                try:
                    kind, data = self.events.get_nowait()
                except queue.Empty:
                    break
                self.model.handle(kind, data)

            view = self.model.view(
                paused=self.agent.manual_pause.is_set(),
                typing="typing" in self.agent.holds,
            )
            if view != shown["value"]:
                shown["value"] = view
                key, status_text, reasoning_text, reply_text = view
                dot.configure(fg=COLORS[key])
                monkey.set_state(mascot.FOR_STATUS[key])
                status.configure(text=status_text)
                for label, text in ((thinking, reasoning_text), (reply, reply_text)):
                    label.configure(text=text)
                    if text and not label.winfo_manager():
                        label.pack(fill="x", pady=(int(4 * scale), 0))
                    elif not text and label.winfo_manager():
                        label.pack_forget()
                place()
            update_click_through()
            root.after(50, tick)

        place()
        if user32.GetForegroundWindow() != focused_before:
            user32.SetForegroundWindow(focused_before)  # don't steal focus from the terminal
        self._ready.set()
        root.after(50, tick)
        root.mainloop()

    def _style_window(self, root, user32):
        hwnd = int(root.wm_frame(), 16)
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
        )  # starts click-through; tick() turns that off when the bot is idle
        self.excluded_from_capture = bool(
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
        pref = ctypes.c_int(DWMWCP_ROUND)  # rounded corners on Windows 11 (ignored on 10)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref))
        return hwnd

    @staticmethod
    def _set_click_through(hwnd, user32, through):
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style = style | WS_EX_TRANSPARENT if through else style & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
