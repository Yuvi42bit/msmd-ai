"""Full-screen capture, shrunk a bit before it goes to the model."""

import ctypes
import io
from dataclasses import dataclass

import mss
from PIL import Image, ImageDraw

# The screenshot is scaled down to at most this width (height keeps the
# screen's aspect ratio): 1920x1080 becomes 768x432. Smaller is cheaper and
# faster, but small buttons and text get harder for the model to hit.
MAX_WIDTH = 768
JPEG_QUALITY = 80

# Screenshots don't include the mouse cursor, so we draw an arrow where it is.
DRAW_CURSOR = True
CURSOR_SIZE = 1.2  # 1.0 = about 20 px tall in the screenshot
# Classic arrow, tip at (0, 0).
_ARROW = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]


def make_dpi_aware():
    """Make Windows report real pixels. Without this, on a screen scaled to
    125% or 150% the screenshot and the mouse disagree about where things are.
    Call it once, before anything touches the screen or the mouse."""
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("hCursor", ctypes.c_void_p), ("ptScreenPos", _POINT)]


_CURSOR_SHOWING = 0x1


def cursor_position():
    """Real screen position of the mouse, or None if it's hidden / unknown."""
    info = _CURSORINFO(cbSize=ctypes.sizeof(_CURSORINFO))
    if not ctypes.windll.user32.GetCursorInfo(ctypes.byref(info)):
        return None
    if not info.flags & _CURSOR_SHOWING:
        return None  # e.g. hidden while typing, or in a full-screen game
    return info.ptScreenPos.x, info.ptScreenPos.y


def draw_cursor(image, x, y, scale=CURSOR_SIZE):
    """Draw a white arrow with a black outline, tip at (x, y)."""
    points = [(x + px * scale, y + py * scale) for px, py in _ARROW]
    draw = ImageDraw.Draw(image)
    border = max(1, round(1.5 * scale))
    for dx in range(-border, border + 1):      # black copies around it = an outline
        for dy in range(-border, border + 1):
            draw.polygon([(px + dx, py + dy) for px, py in points], fill="black")
    draw.polygon(points, fill="white")


@dataclass
class Screenshot:
    jpeg: bytes
    width: int          # size of the image the model sees
    height: int
    left: int           # where the captured monitor sits on the real desktop
    top: int
    screen_width: int   # real size of the monitor, in pixels
    screen_height: int
    cursor: tuple = None  # mouse position in screenshot pixels, or None if hidden/off screen

    def to_screen(self, x, y):
        """Screenshot pixel -> real screen pixel."""
        sx = self.left + int((x + 0.5) * self.screen_width / self.width)
        sy = self.top + int((y + 0.5) * self.screen_height / self.height)
        sx = min(max(sx, self.left), self.left + self.screen_width - 1)
        sy = min(max(sy, self.top), self.top + self.screen_height - 1)
        return sx, sy

    def from_screen(self, sx, sy):
        """Real screen pixel -> screenshot pixel (the reverse of to_screen)."""
        x = int((sx - self.left) * self.width / self.screen_width)
        y = int((sy - self.top) * self.height / self.screen_height)
        return x, y


def capture():
    """Screenshot the whole main monitor and shrink it to MAX_WIDTH, with the
    mouse cursor drawn in."""
    with mss.mss() as sct:
        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(monitor)
        mouse = cursor_position()
    image = Image.frombytes("RGB", shot.size, shot.rgb)

    width, height = image.size
    if width > MAX_WIDTH:
        height = round(height * MAX_WIDTH / width)
        width = MAX_WIDTH
        image = image.resize((width, height), Image.LANCZOS)

    # Where the mouse is, in screenshot pixels (only if it's on this monitor).
    cursor = None
    if mouse is not None:
        mx, my = mouse[0] - monitor["left"], mouse[1] - monitor["top"]
        if 0 <= mx < shot.size[0] and 0 <= my < shot.size[1]:
            cursor = (int(mx * width / shot.size[0]), int(my * height / shot.size[1]))
            if DRAW_CURSOR:
                draw_cursor(image, *cursor)

    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=JPEG_QUALITY)
    return Screenshot(
        jpeg=buf.getvalue(), width=width, height=height,
        left=monitor["left"], top=monitor["top"],
        screen_width=shot.size[0], screen_height=shot.size[1], cursor=cursor,
    )


SIGNATURE_SIZE = (64, 36)  # a tiny thumbnail is enough to see whether the screen is still changing


def screen_signature():
    """A tiny grayscale thumbnail of the main monitor (bytes), cheap to take
    every few milliseconds. Two that match mean the screen has settled."""
    with mss.mss() as sct:
        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(monitor)
    image = Image.frombytes("RGB", shot.size, shot.rgb).convert("L")
    return image.resize(SIGNATURE_SIZE, Image.BILINEAR).tobytes()
