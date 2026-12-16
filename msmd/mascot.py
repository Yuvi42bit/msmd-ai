"""A pixel-art monkey mascot for the pop-up. Each state is a little animation:

  sleep       asleep, with a drifting "Zzz"           (idle)
  work        smacks a wooden board with a hammer      (acting)
  listen      hand cupped to its ear, sound waves      (listening)
  transcribe  reading a note                           (transcribing)
  think       eyes up, thought bubble grows            (thinking, replanning)
  watch       hands on the keyboard                    (typing)
  pause       sitting still, with pause bars           (paused)
  sweat       eyes shut, sweat drop                    (error)

A sprite is a grid of characters, one per pixel; see PALETTE for the colors.
"""

WIDTH, HEIGHT = 20, 16

PALETTE = {
    "B": "#8b5a2b",  # brown fur
    "D": "#5c3a1e",  # dark brown (ears, handle)
    "T": "#e0b98a",  # tan face and hands
    "K": "#111111",  # eyes, mouth
    "W": "#ffffff",  # note, pause bars
    "G": "#c49a5a",  # wooden board
    "g": "#7a5530",  # board edge
    "S": "#c0c0c0",  # hammer head
    "Y": "#ffd60a",  # impact sparks
    "b": "#5dade2",  # Zzz, sound waves, sweat, thought bubble
}

# The head and body. Eyes, hands and props are drawn over this.
BASE = [
    "....BBBBBBBB....",
    "..BBBBBBBBBBBB..",
    ".BBBBBBBBBBBBBB.",
    "DBBBBBBBBBBBBBBD",
    "DBBTTTTTTTTTTBBD",
    "DBTTTTTTTTTTTTBD",
    "BBTTTTTTTTTTTTBB",
    "BBTTTTTDDTTTTTBB",
    "BBTTTTTTTTTTTTBB",
    ".BBTTTKKKKTTTBB.",
    ".BBBBBBBBBBBBBB.",
    "..BBBBBBBBBBBB..",
    "...BBBBBBBBBB...",
    "GGGGGGGGGGGGGGGG",
    "GgGgGgGgGgGgGgGg",
    "gggggggggggggggg",
]

GLYPH_Z = ["###", ".#.", "###"]
GLYPH_SMALL_Z = ["##", "#."]


def _blank():
    return [["."] * WIDTH for _ in range(HEIGHT)]


def _base():
    grid = _blank()
    for r, row in enumerate(BASE):
        for c, ch in enumerate(row):
            grid[r][c] = ch
    return grid


def _put(grid, r, c, ch):
    if 0 <= r < HEIGHT and 0 <= c < WIDTH:
        grid[r][c] = ch


def _draw(grid, r, c, glyph, ch):
    for dr, row in enumerate(glyph):
        for dc, mark in enumerate(row):
            if mark != ".":
                _put(grid, r + dr, c + dc, ch)


def _eyes(grid, look="open"):
    """open, closed, up (looking up) or down (looking down)."""
    if look == "closed":
        rows = [5]
    elif look == "up":
        rows = [3, 4]
    elif look == "down":
        rows = [5, 6]
    else:
        rows = [4, 5]
    for r in rows:
        for c in (4, 5, 10, 11):
            _put(grid, r, c, "K")


def _frame(eyes="open", draw=None):
    grid = _base()
    _eyes(grid, eyes)
    if draw:
        draw(grid)
    return _freeze(grid)


def _freeze(grid):
    return tuple("".join(row) for row in grid)


def _zzz(frame):
    def draw(grid):
        _draw(grid, *frame["pos"], GLYPH_Z, "b")
        if frame.get("small"):
            _draw(grid, *frame["small"], GLYPH_SMALL_Z, "b")
    return draw


def _hammer_up(grid):
    for c in range(16, 20):
        _put(grid, 0, c, "S")
        _put(grid, 1, c, "S")
    for r in range(2, 8):
        _put(grid, r, 17, "D")
    for r, c in ((8, 16), (8, 17), (9, 16), (9, 17)):
        _put(grid, r, c, "T")
    for r, c in ((9, 14), (9, 15), (10, 15)):
        _put(grid, r, c, "B")


def _hammer_down(grid):
    for c in range(14, 18):
        _put(grid, 11, c, "S")
        _put(grid, 12, c, "S")
    for r in range(8, 11):
        _put(grid, r, 17, "D")
    for r, c in ((8, 16), (9, 16), (9, 17)):
        _put(grid, r, c, "T")
    for r, c in ((10, 14), (10, 15), (9, 15)):
        _put(grid, r, c, "B")
    for r, c in ((10, 12), (9, 19), (12, 19), (11, 11)):
        _put(grid, r, c, "Y")


def _hand_to_ear(grid, waves):
    _put(grid, 5, 16, "T")
    for r, c in ((6, 15), (6, 16), (7, 15), (7, 16)):
        _put(grid, r, c, "T")
    for r in waves:
        _put(grid, r, 18, "b")


def _note(lines):
    def draw(grid):
        for r in range(8, 12):
            for c in range(16, 20):
                _put(grid, r, c, "W")
        for r, c in lines:
            _put(grid, r, c, "K")
    return draw


def _thought(dots):
    def draw(grid):
        for c in dots:
            _put(grid, 2, c, "b")
    return draw


def _hands_on_keys(row):
    def draw(grid):
        for c in (4, 5, 11, 12):
            _put(grid, row, c, "T")
    return draw


def _pause_bars(grid):
    for r in range(1, 5):
        _put(grid, r, 17, "W")
        _put(grid, r, 19, "W")


def _sweat(drop):
    def draw(grid):
        for r, c in drop:
            _put(grid, r, c, "b")
    return draw


# state -> [(frame, duration in ms), ...]; the frames loop.
ANIMATIONS = {
    "sleep": [
        (_frame("closed", _zzz({"pos": (0, 15)})), 900),
        (_frame("closed", _zzz({"pos": (0, 14), "small": (3, 17)})), 900),
    ],
    "work": [
        (_frame("open", _hammer_up), 260),
        (_frame("down", _hammer_down), 160),
    ],
    "listen": [
        (_frame("open", lambda g: _hand_to_ear(g, (4, 5, 6))), 350),
        (_frame("open", lambda g: _hand_to_ear(g, (3, 4, 5, 6, 7))), 350),
    ],
    "transcribe": [
        (_frame("down", _note([(9, 17), (9, 18)])), 450),
        (_frame("down", _note([(10, 17), (10, 18)])), 450),
    ],
    "think": [
        (_frame("up", _thought([15])), 450),
        (_frame("up", _thought([15, 17])), 450),
        (_frame("up", _thought([15, 17, 19])), 450),
    ],
    "watch": [
        (_frame("down", _hands_on_keys(11)), 300),
        (_frame("down", _hands_on_keys(12)), 300),
    ],
    "pause": [
        (_frame("open", _pause_bars), 1000),
    ],
    "sweat": [
        (_frame("closed", _sweat([(3, 13), (4, 12), (4, 13), (4, 14), (5, 13)])), 500),
        (_frame("closed", _sweat([(4, 13), (5, 12), (5, 13), (5, 14), (6, 13)])), 500),
    ],
}

# Which mascot animation goes with each pop-up status.
FOR_STATUS = {
    "idle": "sleep",
    "acting": "work",
    "listening": "listen",
    "transcribing": "transcribe",
    "thinking": "think",
    "replanning": "think",
    "typing": "watch",
    "paused": "pause",
    "error": "sweat",
}


class Mascot:
    """Plays the animation for a state on a Tk canvas. Runs on the pop-up's thread."""

    def __init__(self, root, canvas, pixel):
        self.root = root
        self.canvas = canvas
        self.pixel = pixel
        self.state = None
        self.index = 0
        self.job = None
        self.grid = None
        self.set_state("sleep")

    def set_pixel(self, pixel):
        """Redraws the monkey at a new size (pixel = screen pixels per sprite pixel)."""
        if pixel == self.pixel:
            return
        self.pixel = pixel
        self.canvas.configure(width=WIDTH * pixel, height=HEIGHT * pixel)
        if self.grid:
            self._draw(self.grid)

    def set_state(self, state):
        if state == self.state:
            return
        self.state = state
        self.index = 0
        if self.job is not None:
            self.root.after_cancel(self.job)
        self._show()

    def _show(self):
        frames = ANIMATIONS[self.state]
        grid, duration = frames[self.index % len(frames)]
        self._draw(grid)
        self.job = self.root.after(duration, self._next)

    def _next(self):
        self.index += 1
        self._show()

    def _draw(self, grid):
        self.grid = grid
        p = self.pixel
        self.canvas.delete("all")
        for r, row in enumerate(grid):
            for c, ch in enumerate(row):
                if ch != ".":
                    self.canvas.create_rectangle(
                        c * p, r * p, (c + 1) * p, (r + 1) * p,
                        fill=PALETTE[ch], outline="")
