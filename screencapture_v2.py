import mss
import numpy as np
import cv2

# The whole main screen is shrunk to this width (height follows the screen's
# aspect ratio). 960 wide cost more image tokens; 768 is 20% fewer pixels.
FRAME_WIDTH = 768
JPEG_QUALITY = 80


def get_frame():
    """Screenshot the whole main screen. Returns (jpeg_bytes, width, height)."""
    with mss.mss() as sct:
        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        screenshot = sct.grab(monitor)
    frame = np.array(screenshot)
    frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

    src_h, src_w = frame.shape[:2]
    width = min(FRAME_WIDTH, src_w)
    height = round(src_h * width / src_w)
    frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)

    success, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not success:
        raise RuntimeError("Failed to encode screenshot")
    return encoded.tobytes(), width, height
