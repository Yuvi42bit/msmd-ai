"""Voice input: hold Shift, talk, release Shift. Whisper Large v3 Turbo (via
OpenRouter) turns it into text.

    python dictate.py     try it on its own: prints what you said

main.py uses ShiftDictation to send what you say to the bot; hotkeys.py feeds
it the Shift presses.

Holding Shift only counts as dictation when Shift is held on its own: press
any other key (a capital letter, Shift+P) or a mouse button while holding it
and the recording is thrown away, so normal typing isn't affected.
"""

import collections
import io
import threading
import time
import wave

import requests

from .apikey import explain_http_error
from .config import OPENROUTER_URL, WHISPER_MODEL, auth_headers

LANGUAGE = "en"          # skips language detection; None = automatic

SAMPLE_RATE = 16_000     # what Whisper uses internally
PREROLL_SECONDS = 0.3    # audio kept from just before Shift went down, so the first word isn't cut
MIN_HOLD_SECONDS = 0.35  # shorter Shift presses are ignored (normal typing)
MIN_SPEECH_SECONDS = 0.3
SILENCE_RMS = 120        # quieter than this (int16 RMS) counts as silence and isn't sent
FINAL_RETRIES = 5            # retries for the transcription that gets sent to the bot
RETRY_SECONDS = 0.25         # pause before a retry (doubles each time)
PARTIAL_EVERY_SECONDS = 1.0  # while you talk, how often the audio so far is transcribed, for the
                             # pop-up and so the model can start on its answer
PAUSE_SECONDS = 0.25         # ...and also right away when you've been quiet this long: you may be done
PARTIAL_POLL = 0.05          # how often to check for that pause
PARTIAL_GAP = 0.4            # ...but leave at least this long between two of these requests

_http = requests.Session()   # reuses one open connection: saves a secure handshake each time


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

    def peek(self):
        """The audio recorded so far in the current clip (recording goes on)."""
        with self._lock:
            chunks = list(self._clip or [])
        if not chunks:
            return self._np.zeros(0, dtype="int16")
        return self._np.concatenate(chunks)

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


def is_quiet(samples):
    """True if there's no sound worth transcribing anywhere in `samples`,
    however short it is."""
    window = int(0.05 * SAMPLE_RATE)
    for i in range(0, len(samples), window):
        part = samples[i:i + window].astype("float64")
        if (part ** 2).mean() ** 0.5 >= SILENCE_RMS:
            return False
    return True


def transcribe(wav_bytes, retries=0):
    """Send WAV audio to Whisper; returns the text. A 402 or 429 (credits
    held by other requests still running, or rate limits) is retried up to
    `retries` times, after a short pause, so what you said isn't lost."""
    data = {"model": WHISPER_MODEL}
    if LANGUAGE:
        data["language"] = LANGUAGE
    for attempt in range(retries + 1):
        response = _http.post(
            OPENROUTER_URL + "/audio/transcriptions",
            headers=auth_headers(),
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            data=data,
            timeout=60,
        )
        if response.status_code in (402, 429) and attempt < retries:
            time.sleep(RETRY_SECONDS * 2 ** attempt)
            continue
        if response.status_code >= 400:
            error = RuntimeError(explain_http_error(response.status_code, response.text[:300]))
            error.status = response.status_code
            raise error
        return (response.json().get("text") or "").strip()


def dictate(stop, cancel=None, mic=None, on_transcribing=None, already_heard=None):
    """Record until `stop` (a threading.Event) is set, then transcribe with
    Whisper and return the text. already_heard(samples) may return the text
    if it has been transcribed before, or None. Returns "" if `cancel` was set, nothing was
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
    text = already_heard(samples) if already_heard else None
    if text is None:
        text = transcribe(to_wav(samples), retries=FINAL_RETRIES)
    return clean(text)


def clean(text):
    """Whisper returns things like " ." for noise: treat that as nothing."""
    return text if any(ch.isalnum() for ch in text) else ""


class ShiftDictation:
    """Hold Shift (on its own) to dictate; release to finish. hotkeys.py calls
    shift_down(), shift_up() and cancel() (another key or a click while Shift
    is held).

    Callbacks (all optional):
      on_press()        Shift went down: a recording might be starting
      on_listening()    held long enough: it's really a dictation
      on_partial(text)  while Shift is held: what's been said so far (about once a second,
                        and when you pause)
      on_draft(text, paused)   the same, when it's a good moment to start on the answer; paused
                        if the user is quiet right now
      on_transcribing() Shift released, the audio is being turned into text
      on_text(text)     what was said (only called with non-empty text)
      on_error(error)
      on_done()         always called last, whatever happened
    """

    def __init__(self, on_text, on_press=None, on_listening=None, on_transcribing=None,
                 on_error=None, on_done=None, on_partial=None, on_draft=None):
        nothing = lambda *a: None
        self.on_text = on_text
        self.on_press = on_press or nothing
        self.on_listening = on_listening or nothing
        self.on_transcribing = on_transcribing or nothing
        self.on_partial = on_partial
        self.on_draft = on_draft or nothing
        # Set once OpenRouter refused a transcription because another request
        # was running (it does that when the balance is low): from then on
        # only draft when the user pauses, so drafts don't hold up the voice.
        self._low_balance = False
        self.on_error = on_error or nothing
        self.on_done = on_done or nothing

        self.mic = Microphone()
        self._lock = threading.Lock()
        self._held = False
        self._busy = False  # a recording or transcription is in progress
        self._pressed_at = 0.0
        self._stop = self._cancel = None

    def shift_down(self):
        with self._lock:
            if self._busy:
                return  # still transcribing the last one
            self._held = self._busy = True
            self._pressed_at = time.time()
            self._stop, self._cancel = threading.Event(), threading.Event()
            stop, cancel = self._stop, self._cancel
        self.on_press()
        heard = {}
        threading.Thread(target=self._record, args=(stop, cancel, heard), daemon=True).start()
        if self.on_partial:
            threading.Thread(target=self._partials, args=(stop, cancel, heard), daemon=True).start()
        threading.Timer(MIN_HOLD_SECONDS, self._announce, args=(cancel,)).start()

    def shift_up(self):
        with self._lock:
            if not self._held:
                return
            self._held = False
            if time.time() - self._pressed_at < MIN_HOLD_SECONDS:
                self._cancel.set()
            self._stop.set()

    def cancel(self):
        with self._lock:
            if self._held:
                self._cancel.set()
                self._stop.set()

    def _announce(self, cancel):
        with self._lock:
            still_going = self._held and not cancel.is_set()
        if still_going:
            self.on_listening()

    def _already_heard(self, samples, heard):
        """The text of a live transcription, if everything recorded after it
        was silence: then there's nothing new to transcribe."""
        if not heard or not is_quiet(samples[heard["length"]:]):
            return None
        heard["over"].wait(60)     # it may still be on its way
        return heard.get("text")   # None if it failed

    def _partials(self, stop, cancel, heard):
        """While Shift is held, transcribe the audio so far now and then, so the
        pop-up can show the words as they come. One request at a time; errors
        are left to the final transcription to report. `heard` always
        describes the newest one: {"length", "over", "text" once it's there}."""
        last = time.time()
        held_back = ""   # text that wasn't drafted, because the user was still talking
        while not stop.wait(PARTIAL_POLL):
            if cancel.is_set():
                return
            samples = self.mic.peek()
            new = samples[heard.get("length", 0):]
            pause = int(PAUSE_SECONDS * SAMPLE_RATE)
            paused = len(new) > pause and is_quiet(new[-pause:])
            if held_back and len(new) > pause and is_quiet(new):
                self.on_draft(held_back, True)   # that was everything, and now it's quiet
                held_back = ""
            if time.time() - last < (PARTIAL_GAP if paused else PARTIAL_EVERY_SECONDS):
                continue
            if is_silent(samples) or is_quiet(new):
                continue   # nothing said yet, or nothing new since last time
            last = time.time()
            over = threading.Event()
            heard.pop("text", None)
            heard.update(length=len(samples), over=over)
            try:
                text = heard["text"] = clean(transcribe(to_wav(samples)))
            except Exception as e:
                heard["length"] = 0   # nothing was heard: the next try starts over
                if getattr(e, "status", None) == 402:
                    self._low_balance = True
                continue
            finally:
                over.set()
            if text and not stop.is_set() and not cancel.is_set():
                self.on_partial(text)
                held_back = ""
                if paused or not self._low_balance:
                    self.on_draft(text, paused)
                else:
                    held_back = text

    def _record(self, stop, cancel, heard):
        try:
            text = dictate(stop, cancel, self.mic, on_transcribing=self.on_transcribing,
                           already_heard=lambda samples: self._already_heard(samples, heard))
            if text and not cancel.is_set():
                self.on_text(text)
        except Exception as e:
            self.on_error(e)
        finally:
            with self._lock:
                self._busy = False
            self.on_done()


if __name__ == "__main__":
    from .hotkeys import start_hotkeys

    print("Hold Shift and talk; release to transcribe. Ctrl+C to quit.")
    start_hotkeys(dictation=ShiftDictation(
        on_text=lambda t: print("You said:", t),
        on_listening=lambda: print("[listening...]"),
        on_partial=lambda t: print("  ...", t),
        on_error=lambda e: print("[dictation error]", e),
    ))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
