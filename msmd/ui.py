"""How MSMD looks in the terminal: a chat, in brown, blue and yellow.

Your messages are blue bubbles on the right, MSMD's answers are on the left with
its actions under them, and a box to type in stays at the bottom. This file only
draws; main.py decides what to show. Without color support (output sent to a
file, NO_COLOR set) everything is plain text.
"""

import os
import re
import shutil
import sys
import textwrap
import unicodedata

from . import mascot

BLUE, YELLOW = (93, 173, 226), (255, 214, 10)
BROWN, TAN = (160, 105, 55), (208, 165, 115)
BUBBLE, WHITE = (28, 84, 138), (255, 255, 255)
MAX_WIDTH = 96
DOTS = ("●    ", "● ●  ", "● ● ●")      # the "typing" dots while MSMD works
HINT = "Shift+P pause  ·  hold Shift to talk  ·  /help"
INPUT_ROW = 3     # the typing line's place in the box: blank, status, border, typing line, border, hint


def enable_colors():
    """True if the terminal understands colors and cursor movement."""
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    handle, mode = kernel32.GetStdHandle(-11 & 0xFFFFFFFF), wintypes.DWORD()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))   # VIRTUAL_TERMINAL_PROCESSING


def clean(text):
    """Without control characters, which could move the cursor or change colors."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text)).expandtabs(4)
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) != "Cc")


def cells(text):
    """How many columns the text takes up."""
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def wrap(text, width):
    lines = []
    for paragraph in clean(text).split("\n"):
        for line in textwrap.wrap(paragraph, width) or [""]:
            while cells(line) > width:   # wide characters: textwrap counts them as one column
                cut = len(line)
                while cells(line[:cut]) > width:
                    cut -= 1
                lines.append(line[:cut])
                line = line[cut:]
            lines.append(line)
    return lines


class Screen:
    """Draws the chat. Not thread-safe: the caller holds a lock."""

    def __init__(self, fancy=None):
        self.fancy = enable_colors() if fancy is None else fancy
        self.box = False          # the typing box is on screen
        self.speaker = None       # who the last thing shown was from, for the spacing
        self._drawn = None        # what the box looks like now
        self._last_box = ()
        try:
            sys.stdout.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    # --- helpers ---
    def width(self):
        return max(24, min(MAX_WIDTH, shutil.get_terminal_size((80, 24)).columns - 1))

    def paint(self, text, color, bold=False, background=None):
        if not self.fancy or not text:
            return text
        codes = ["1"] if bold else []
        codes.append("38;2;%d;%d;%d" % color)
        if background:
            codes.append("48;2;%d;%d;%d" % background)
        return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"

    def _write(self, text):
        sys.stdout.write(text)
        sys.stdout.flush()

    def _print(self, lines):
        """Add lines to the chat, above the typing box."""
        box = self.box
        self.hide_box()
        self._write("".join(line + "\n" for line in lines))
        if box:
            self.show_box(*self._last_box)

    def _gap(self, speaker):
        """A blank line when someone else starts talking."""
        new, self.speaker = speaker != self.speaker, speaker
        return [""] if new else []

    def _msmd(self, speaker):
        """The gap before MSMD's own lines, with its name if it wasn't the last to talk."""
        named = self.speaker in ("reply", "action")
        return self._gap(speaker) + ([] if named else [self.paint("● MSMD", YELLOW, bold=True)])

    # --- the chat ---
    def header(self, version, model, tier):
        about = [self.paint("MSMD", YELLOW, bold=True) + self.paint(f"  {version}", BROWN),
                 self.paint("Monkey See Monkey Do", TAN), "",
                 self.paint(clean(model), BLUE) + self.paint(f"  {clean(tier)}", BROWN)]
        if not self.fancy:
            self._print(about)
            return
        logo = self.logo()
        about = [""] * ((len(logo) - len(about)) // 2) + about
        about += [""] * (len(logo) - len(about))
        self._print([""] + [f" {left}   {right}" for left, right in zip(logo, about)])

    def logo(self):
        """The pop-up's monkey, sitting still. Each character shows two pixels,
        one above the other."""
        grid = [row[:16] for row in mascot.ANIMATIONS["pause"][0][0]]
        while not grid[-1].strip("."):
            grid.pop()
        if len(grid) % 2:
            grid.append("." * 16)
        rgb = {k: tuple(int(v[i:i + 2], 16) for i in (1, 3, 5)) for k, v in mascot.PALETTE.items()}
        lines = []
        for top, bottom in zip(grid[::2], grid[1::2]):
            line = ""
            for a, b in zip(top, bottom):
                if a == b == ".":
                    line += " "
                elif a == ".":
                    line += self.paint("▄", rgb[b])
                else:
                    line += self.paint("▀", rgb[a], background=rgb.get(b))
            lines.append(line)
        return lines

    def user(self, text):
        """Your message: a bubble on the right."""
        width = self.width()
        lines = wrap(text, max(16, width * 2 // 3))
        inner = max(cells(line) for line in lines)
        out = self._gap(object())
        if not self.fancy:
            self._print(out + ["You: " + "\n     ".join(lines)])
            return
        for line in lines:
            bubble = f"  {line}{' ' * (inner - cells(line))}  "
            out.append(" " * max(0, width - inner - 4) + self.paint(bubble, WHITE, background=BUBBLE))
        self._print(out)

    def reply(self, text):
        """MSMD's answer, on the left."""
        out = self._msmd("reply")
        self._print(out + ["  " + line for line in wrap(text, self.width() - 2)])

    def action(self, text):
        """Something MSMD does on the computer."""
        out = self._msmd("action")
        lines = wrap(text, self.width() - 4)
        out.append(self.paint("  └ ", BROWN) + self.paint(lines[0], TAN))
        self._print(out + ["    " + self.paint(line, TAN) for line in lines[1:]])

    def done(self, time_taken):
        self._print([self.paint(f"  Done in {time_taken}", BROWN)])

    def note(self, text, important=False):
        """A message from the program itself."""
        text = clean(text).strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        color = YELLOW if important else TAN
        lines = wrap(text, self.width() - 4)
        self._print(self._gap("note") + [self.paint("  " + ("! " if important else "· ") + lines[0], color)]
                    + [self.paint("    " + line, color) for line in lines[1:]])

    def help(self, text):
        self._print(self._gap("help") + [self.paint("  " + line, TAN) for line in clean(text).split("\n")])

    # --- questions (/model, /tier), which print and read input themselves ---
    def start_questions(self):
        self.hide_box()
        self.speaker = None
        self._write("\n" + ("\x1b[38;2;%d;%d;%dm" % TAN if self.fancy else ""))

    def end_questions(self):
        self.speaker = "questions"
        if self.fancy:
            self._write("\x1b[0m")

    # --- the typing box ---
    def show_box(self, typed="", status="", dots=None):
        """Draw the box, or redraw it if anything in it changed. `status` is
        shown above it, with moving dots if `dots` (a counter) is given."""
        self._last_box = (typed, status, dots)
        if not self.fancy:
            return
        width = self.width()
        # A long line scrolls sideways: show its end.
        typed, room = clean(typed), width - 7
        while cells(typed) > room:
            typed = typed[1:]
        if status:
            moving = self.paint(DOTS[dots % len(DOTS)] + " ", YELLOW) if dots is not None else ""
            status = " " + moving + self.paint(clean(status), TAN)
        hint = HINT if len(HINT) + 2 < width else "/help"
        placeholder = "" if typed else "Message MSMD"[:room]
        edge = self.paint("│", BROWN)
        lines = ["", status,
                 self.paint("┌" + "─" * (width - 2) + "┐", BROWN),
                 f"{edge} {self.paint('›', YELLOW, bold=True)} {typed}{self.paint(placeholder, BROWN)}"
                 + " " * (width - 5 - cells(typed) - len(placeholder)) + edge,
                 self.paint("└" + "─" * (width - 2) + "┘", BROWN),
                 self.paint("  " + hint, BROWN)]
        if self.box and lines == self._drawn:
            return
        up = f"\r\x1b[{INPUT_ROW}A" if self.box else ""
        back = f"\x1b[{len(lines) - 1 - INPUT_ROW}A\r\x1b[{4 + cells(typed)}C"
        self._write(up + "\n".join(line + "\x1b[K" for line in lines) + back)
        self.box, self._drawn = True, lines

    def hide_box(self):
        if self.box:
            self._write(f"\r\x1b[{INPUT_ROW}A\x1b[J")
        self.box = False
