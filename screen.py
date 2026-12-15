"""Full-screen capture, shrunk a bit before it goes to the model."""

import ctypes
import io
import sys
from dataclasses import dataclass

import mss
from PIL import Image

# The screenshot is scaled down to at most this width (height keeps the
# screen's aspect ratio): 1920x1080 becomes 1280x720. Smaller is cheaper and
# faster, but small buttons and text get harder for the model to hit.
MAX_WIDTH = 1280
JPEG_QUALITY = 80


def make_dpi_aware():
    """Make Windows report real pixels. Without this, on a screen scaled to
    125% or 150% the screenshot and the mouse disagree about where things are.
    Call it once, before anything touches the screen or the mouse."""
    if sys.platform != "win32":
        return
    try:  # Windows 10 1703+: per-monitor v2
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:  # Windows 8.1+
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


@dataclass
class Screenshot:
    jpeg: bytes
    width: int          # size of the image the model sees
    height: int
    left: int           # where the captured monitor sits on the real desktop
    top: int
    screen_width: int   # real size of the monitor, in pixels
    screen_height: int

    def to_screen(self, x, y):
        """Screenshot pixel -> real screen pixel."""
        sx = self.left + int((x + 0.5) * self.screen_width / self.width)
        sy = self.top + int((y + 0.5) * self.screen_height / self.height)
        sx = min(max(sx, self.left), self.left + self.screen_width - 1)
        sy = min(max(sy, self.top), self.top + self.screen_height - 1)
        return sx, sy


def capture():
    """Screenshot the whole main monitor and shrink it to MAX_WIDTH."""
    with mss.mss() as sct:
        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(monitor)
    image = Image.frombytes("RGB", shot.size, shot.rgb)

    width, height = image.size
    if width > MAX_WIDTH:
        height = round(height * MAX_WIDTH / width)
        width = MAX_WIDTH
        image = image.resize((width, height), Image.LANCZOS)

    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=JPEG_QUALITY)
    return Screenshot(
        jpeg=buf.getvalue(), width=width, height=height,
        left=monitor["left"], top=monitor["top"],
        screen_width=shot.size[0], screen_height=shot.size[1],
    )
