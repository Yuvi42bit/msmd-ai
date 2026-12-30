"""A small always-on-top pop-up at the top of the screen showing what the bot
is doing: thinking (live), its replies, the action it's taking, and whether
you're dictating, typing or have it paused.

You see it, the AI doesn't: the window is excluded from screen capture
(Windows 10 version 2004 or later), so it never shows up in the bot's
screenshots. Drag it to move it and double-click it to put it back. Drag the
corner grip to resize it, like a text box: the text rewraps to the new width,
and everything shrinks only if it still wouldn't fit, so nothing gets cut off. While the bot is working, clicks go straight
through it, so it never blocks the bot's clicks.
"""

import ctypes
import queue
import threading
import time

from . import mascot

WIDTH = 640                 # at 100% display scaling
TOP_MARGIN = 10
OPACITY = 0.93
MAX_REASONING_CHARS = 260   # show the tail of long text so it stays small
MAX_REPLY_CHARS = 700
MIN_WIDTH, MIN_HEIGHT = 260, 40   # smallest size you can drag it to (at 100% scaling)
MIN_ZOOM = 0.3              # how far the text and monkey shrink to fit a small pop-up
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
        if name == "click_element":
            action = args.get("action", "click").replace("_", " ")
            return f'{action} "{args.get("name", "")[:40]}"'
        if name == "wait_for":
            return f'waiting for "{args.get("name", "")[:40]}"'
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
        self.alone = False         # there's no chat window
        self.started = False       # the bot has done something: stop showing the greeting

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
        elif kind == "note":
            self.reply = data.get("text", "")
        elif kind == "status":
            if data.get("state") != "idle":
                self.started = True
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
            key, status = "error", ("Couldn't reach the model" if self.alone
                                    else "Couldn't reach the model - see the terminal")
        elif self.alone:
            key, status = "idle", "Ready - hold Shift to talk"
        else:
            key, status = "idle", ("Ready - hold Shift to talk, or type in the terminal"
                                   if self.started else "Hi! I am MSMD. I can control your computer.")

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
    def __init__(self, agent, on_close=None):
        """`on_close`: MSMD runs without a window, so the pop-up gets a ✕ that
        calls this."""
        self.agent = agent
        self.on_close = on_close
        self.model = OverlayState()
        self.model.alone = on_close is not None
        self.events = queue.Queue()
        self.excluded_from_capture = False
        self._ready = threading.Event()
        agent.add_listener(lambda kind, data: self.events.put((kind, data)))

    # --- called from other threads ---
    def set_voice(self, state):
        self.events.put(("voice", {"state": state}))

    def set_voice_text(self, text):
        self.events.put(("voice_text", {"text": text}))

    def note(self, text):
        """Something the user should know, when there's no chat to show it in."""
        self.events.put(("note", {"text": text}))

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

        # Every size below is multiplied by the zoom, which is 1 at the default
        # size and shrinks when you make the pop-up too small for its text.
        fonts = {
            "dot": (tkfont.Font(family="Segoe UI", size=11), 11),
            "status": (tkfont.Font(family="Segoe UI Semibold", size=10), 10),
            "thinking": (tkfont.Font(family="Segoe UI", size=9, slant="italic"), 9),
            "reply": (tkfont.Font(family="Segoe UI", size=10), 10),
        }

        frame = tk.Frame(root, bg=BG)
        frame.pack(fill="both", expand=True)
        header = tk.Frame(frame, bg=BG)
        header.pack(fill="x")
        pixel = max(2, round(3 * scale))
        monkey_canvas = tk.Canvas(header, bg=BG, highlightthickness=0,
                                  width=mascot.WIDTH * pixel, height=mascot.HEIGHT * pixel)
        monkey_canvas.pack(side="left")
        monkey = mascot.Mascot(root, monkey_canvas, pixel)
        dot = tk.Label(header, text="●", bg=BG, fg=COLORS["idle"], font=fonts["dot"][0])
        dot.pack(side="left")
        status = tk.Label(header, text="", bg=BG, fg=FG, font=fonts["status"][0],
                          justify="left", anchor="w")
        status.pack(side="left")
        thinking = tk.Label(frame, text="", bg=BG, fg=DIM, font=fonts["thinking"][0],
                            justify="left", anchor="w")
        reply = tk.Label(frame, text="", bg=BG, fg=FG, font=fonts["reply"][0],
                         justify="left", anchor="w")

        grip = tk.Label(root, text="\u25e2", bg=BG, fg=DIM, font=("Segoe UI", 8),
                        cursor="size_nw_se")
        grip.place(relx=1.0, rely=1.0, anchor="se")

        if self.on_close:
            cross = tk.Label(root, text="\u2715", bg=BG, fg=DIM, font=("Segoe UI", 8), cursor="hand2")
            cross.place(relx=1.0, rely=0.0, anchor="ne")

            def close(event):
                self.on_close()
                return "break"    # it isn't the start of a drag

            cross.bind("<ButtonPress-1>", close)

        root.update_idletasks()
        hwnd = self._style_window(root, user32)
        root.attributes("-alpha", OPACITY)
        root.configure(cursor="fleur")

        shown = {"value": None}
        # Where you dragged it and the size you gave it (None: the defaults:
        # centered at the top, as tall as its text).
        user = {"pos": None, "size": None, "drag": None, "through": None}

        laid_out = {"font_px": {}, "pixel": pixel}

        def lay_out(zoom, w):
            """Sizes everything for this zoom, wraps the text to width w and
            returns the height it all needs. Tk works out a label's size as soon
            as it's configured, so this measures without drawing anything."""
            for name, (font, points) in fonts.items():
                px = max(5, round(points * scale * 96 / 72 * zoom))
                if laid_out["font_px"].get(name) != px:
                    laid_out["font_px"][name] = px
                    font.configure(size=-px)   # negative: pixels, for smooth steps
            padx, pady = round(12 * scale * zoom), round(8 * scale * zoom)
            gap = round(4 * scale * zoom)
            laid_out["pixel"] = max(1, round(3 * scale * zoom))
            monkey_size = mascot.WIDTH * laid_out["pixel"], mascot.HEIGHT * laid_out["pixel"]
            frame.configure(padx=padx, pady=pady)
            inner = max(20, w - 2 * padx)
            status_gap = round(6 * scale * zoom)
            status.pack_configure(padx=(status_gap, 0))
            status.configure(wraplength=max(
                20, inner - monkey_size[0] - dot.winfo_reqwidth() - status_gap))
            height = 2 * pady + max(monkey_size[1], dot.winfo_reqheight(),
                                    status.winfo_reqheight())
            for label in (thinking, reply):
                label.configure(wraplength=inner)
                if label.winfo_manager():
                    label.pack_configure(pady=(gap, 0))
                    height += gap + label.winfo_reqheight()
            return height

        def fit(w, h):
            """The biggest zoom at which everything fits in w x h: the text
            rewraps to the width first and only shrinks if it still won't fit.
            Wider than the default lets it grow."""
            most = max(1.0, w / width)
            if lay_out(most, w) <= h:
                return most
            low, high = MIN_ZOOM, most
            for _ in range(10):
                mid = (low + high) / 2
                if lay_out(mid, w) <= h:
                    low = mid
                else:
                    high = mid
            return low

        def place():
            if user["size"]:
                w, h = user["size"]
                lay_out(fit(w, h), w)
            else:
                w = width
                h = lay_out(1.0, w)
            monkey.set_pixel(laid_out["pixel"])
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

        def refresh():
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

        def tick():
            # Always schedule the next tick, even if this one fails: otherwise
            # one error freezes the status on whatever it showed last.
            try:
                refresh()
            except Exception:
                shown["value"] = None   # redraw everything next time
            finally:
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
