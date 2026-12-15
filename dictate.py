"""Voice input: hold Shift, talk, release Shift. Whisper Large v3 Turbo (via
OpenRouter) turns it into text.

    python dictate.py     try it on its own: prints what you said

main.py uses ShiftDictation to send what you say to the bot.

Holding Shift only counts as dictation when Shift is held on its own: press
any other key (a capital letter, Shift+P) or a mouse button while holding it
and the recording is thrown away, so normal typing isn't affected.
"""

import collections
import io
import os
import threading
import time
import wave

import requests

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args, **kwargs):
        return False

MODEL = "openai/whisper-large-v3-turbo"
TRANSCRIBE_URL = "https://openrouter.ai/api/v1/audio/transcriptions"
LANGUAGE = "en"          # skips language detection; None = automatic

SAMPLE_RATE = 16_000     # what Whisper uses internally
PREROLL_SECONDS = 0.3    # audio kept from just before Shift went down, so the first word isn't cut
MIN_HOLD_SECONDS = 0.35  # shorter Shift presses are ignored (normal typing)
MIN_SPEECH_SECONDS = 0.3
SILENCE_RMS = 120        # quieter than this (int16 RMS) counts as silence and isn't sent

LLKHF_INJECTED = 0x10    # keyboard events sent by software (the bot)
LLMHF_INJECTED = 0x01    # same for the mouse

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def _headers():
    key = os.environ.get("OPENROUTER_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


class Microphone:
    """Keeps the mic open and records clips on demand. Staying open means
    recording starts instantly, and the last PREROLL_SECONDS before a clip
    starts are kept too. Nothing is stored or sent outside a clip."""

    def __init__(self):
        import numpy as np
        import sounddevice as sd

        self._np = np
        self._lock = threading.Lock()
        self._preroll = collections.deque()
        self._preroll_frames = 0
        self._clip = None  # list of chunks while recording
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=self._callback
        )
        self._stream.start()

    def _callback(self, indata, frames, time_info, status):
        chunk = indata[:, 0].copy()
        with self._lock:
            if self._clip is not None:
                self._clip.append(chunk)
            self._preroll.append(chunk)
            self._preroll_frames += len(chunk)
            while self._preroll_frames - len(self._preroll[0]) >= PREROLL_SECONDS * SAMPLE_RATE:
                self._preroll_frames -= len(self._preroll.popleft())

    def start_clip(self):
        with self._lock:
            self._clip = list(self._preroll)

    def end_clip(self):
        """Stop recording; returns the audio as an int16 numpy array."""
        with self._lock:
            chunks, self._clip = self._clip or [], None
        if not chunks:
            return self._np.zeros(0, dtype="int16")
        return self._np.concatenate(chunks)

    def close(self):
        self._stream.stop()
        self._stream.close()


def to_wav(samples):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


def is_silent(samples):
    if len(samples) < MIN_SPEECH_SECONDS * SAMPLE_RATE:
        return True
    rms = float((samples.astype("float64") ** 2).mean() ** 0.5)
    return rms < SILENCE_RMS


def transcribe(wav_bytes):
    """Send WAV audio to Whisper; returns the text."""
    data = {"model": MODEL}
    if LANGUAGE:
        data["language"] = LANGUAGE
    response = requests.post(
        TRANSCRIBE_URL,
        headers=_headers(),
        files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        data=data,
        timeout=60,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:300]}")
    return (response.json().get("text") or "").strip()


def dictate(stop, cancel=None, mic=None, on_transcribing=None):
    """Record until `stop` (a threading.Event) is set, then transcribe with
    Whisper and return the text. Returns "" if `cancel` was set, nothing was
    said, or Whisper only heard punctuation."""
    own_mic = mic is None
    if own_mic:
        mic = Microphone()
    try:
        mic.start_clip()
        stop.wait()
        samples = mic.end_clip()
    finally:
        if own_mic:
            mic.close()

    if (cancel is not None and cancel.is_set()) or is_silent(samples):
        return ""
    if on_transcribing:
        on_transcribing()
    text = transcribe(to_wav(samples))
    # Whisper returns things like " ." for noise.
    return text if any(ch.isalnum() for ch in text) else ""


class ShiftDictation:
    """Hold Shift (on its own) to dictate; release to finish.

    Callbacks (all optional):
      on_press()        Shift went down: a recording might be starting
      on_listening()    held long enough: it's really a dictation
      on_transcribing() Shift released, the audio is being turned into text
      on_text(text)     what was said (only called with non-empty text)
      on_error(error)
      on_done()         always called last, whatever happened
    """

    def __init__(self, on_text, on_press=None, on_listening=None, on_error=None, on_done=None,
                 on_transcribing=None):
        from pynput import keyboard, mouse

        self._keyboard, self._mouse = keyboard, mouse
        self.on_text = on_text
        self.on_press = on_press or (lambda: None)
        self.on_listening = on_listening or (lambda: None)
        self.on_error = on_error or (lambda e: None)
        self.on_done = on_done or (lambda: None)
        self.on_transcribing = on_transcribing or (lambda: None)

        self.mic = Microphone()
        self._shifts = (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)
        self._lock = threading.Lock()
        self._held = False
        self._pressed_at = 0.0
        self._stop = None
        self._cancel = None
        self._busy = False  # a recording or transcription is in progress

    # --- key / mouse events ---
    def _key_down(self, key):
        with self._lock:
            if key in self._shifts:
                if self._held or self._busy:
                    return  # key repeat, or still transcribing the last one
                self._held = True
                self._busy = True
                self._pressed_at = time.time()
                self._stop, self._cancel = threading.Event(), threading.Event()
                stop, cancel = self._stop, self._cancel
            else:
                self._cancel_current()
                return
        self.on_press()
        threading.Thread(target=self._record, args=(stop, cancel), daemon=True).start()
        threading.Timer(MIN_HOLD_SECONDS, self._announce, args=(cancel,)).start()

    def _key_up(self, key):
        if key not in self._shifts:
            return
        with self._lock:
            if not self._held:
                return
            self._held = False
            if time.time() - self._pressed_at < MIN_HOLD_SECONDS:
                self._cancel.set()
            self._stop.set()

    def _mouse_down(self, x, y, button, pressed):
        if pressed:
            with self._lock:
                self._cancel_current()  # Shift+click: not a dictation

    def _cancel_current(self):
        if self._held and self._cancel is not None:
            self._cancel.set()
            self._stop.set()

    def _announce(self, cancel):
        with self._lock:
            still_going = self._held and not cancel.is_set()
        if still_going:
            self.on_listening()

    def _record(self, stop, cancel):
        try:
            text = dictate(stop, cancel, self.mic, on_transcribing=self.on_transcribing)
            if text and not cancel.is_set():
                self.on_text(text)
        except Exception as e:
            self.on_error(e)
        finally:
            with self._lock:
                self._busy = False
            self.on_done()

    # --- start / stop ---
    def start(self):
        def key_filter(msg, data):
            return not (data.flags & LLKHF_INJECTED)

        def mouse_filter(msg, data):
            return not (data.flags & LLMHF_INJECTED)

        self._kb_listener = self._keyboard.Listener(
            on_press=self._key_down, on_release=self._key_up, win32_event_filter=key_filter
        )
        self._mouse_listener = self._mouse.Listener(
            on_click=self._mouse_down, win32_event_filter=mouse_filter
        )
        for listener in (self._kb_listener, self._mouse_listener):
            listener.daemon = True
            listener.start()
        return self

    def stop(self):
        self._kb_listener.stop()
        self._mouse_listener.stop()
        self.mic.close()


if __name__ == "__main__":
    print("Hold Shift and talk; release to transcribe. Ctrl+C to quit.")
    ShiftDictation(
        on_text=lambda t: print("You said:", t),
        on_listening=lambda: print("[listening...]"),
        on_error=lambda e: print("[dictation error]", e),
    ).start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
