"""Windows computer-use bot. Run:  python main.py

Type an instruction and press Enter. The bot works on it and you can keep
typing to steer it at any time.

  Hold Shift   talk to the bot: hold Shift on its own, speak, release
  Shift+P      pause / resume (anywhere; in this terminal, on an empty line)
  Esc          throw away the line you're typing
  /clear       forget the conversation and start fresh
  /quit        exit (or Ctrl+C)

While you're typing or talking the bot holds still, so it can't click away
from this window mid-sentence. When you finish, it reads your message.
"""

import sys
import threading
import time

from screen import capture, make_dpi_aware

make_dpi_aware()  # before anything touches the screen or the mouse

from agent import MODEL, Agent  # noqa: E402
from tools import Computer      # noqa: E402

SHOW_OVERLAY = True   # the pop-up at the top of the screen (only you see it)

LLKHF_INJECTED = 0x10  # set on key events sent by software (i.e. by the bot itself)
VK_P = 0x50

HELP = __doc__.split("\n\n", 1)[1].strip()


class Console:
    def __init__(self, agent):
        self.agent = agent
        self.lock = threading.Lock()
        self.buffer = []          # what the user is typing
        self.held_logs = []       # bot output that arrived while the user was typing
        self.typing = False       # a line is open (set on the first key, cleared by Enter/Esc)
        self.running = True

    # --- output ---
    def log(self, text):
        with self.lock:
            if self.typing:
                self.held_logs.append(text)
            else:
                print(text, flush=True)

    def _flush_held(self):
        for text in self.held_logs:
            print(text)
        self.held_logs.clear()
        sys.stdout.flush()

    # --- pause ---
    def toggle_pause(self):
        agent = self.agent
        if agent.manual_pause.is_set():
            agent.manual_pause.clear()
            if agent.busy or not agent.inbox.empty():
                self.log("[resumed]")
            else:
                self.log("[resumed: nothing to do yet, type an instruction]")
        else:
            agent.manual_pause.set()
            self.log("[paused: type to give instructions, Shift+P to resume]")

    # --- input ---
    def submit(self, line):
        line = line.strip()
        if not line:
            return
        command = line.lower()
        if command in ("/quit", "/exit", "/q"):
            self.running = False
        elif command == "/clear":
            self.agent.clear()
            self.log("[conversation cleared]")
        elif command in ("/help", "/?"):
            self.log(HELP)
        else:
            self.agent.send(line)
            if self.agent.manual_pause.is_set():
                self.log("[queued: press Shift+P to start]")

    def _start_typing(self):
        self.typing = True
        self.agent.typing_pause.set()
        sys.stdout.write("> ")

    def _stop_typing(self):
        self.typing = False
        self.buffer.clear()
        self._flush_held()
        self.agent.typing_pause.clear()

    def read_windows(self):
        """Read keys one at a time so Shift+P on an empty line can toggle the
        pause, and so we know when the user starts typing."""
        import msvcrt

        while self.running:
            if not msvcrt.kbhit():
                time.sleep(0.02)
                continue
            ch = msvcrt.getwch()
            if self.agent.acting.is_set():
                continue  # the bot is pressing keys; don't treat them as the user's
            if ch in ("\x00", "\xe0"):   # arrows, F-keys, etc.: ignore
                msvcrt.getwch()
                continue

            if ch == "\x03":
                raise KeyboardInterrupt

            then = None  # something to do once the lock is released
            with self.lock:
                if ch == "\r":
                    if self.typing:
                        line = "".join(self.buffer)
                        sys.stdout.write("\n")
                        self._stop_typing()
                        then = lambda: self.submit(line)
                elif ch == "\x08":       # Backspace
                    if self.buffer:
                        self.buffer.pop()
                        sys.stdout.write("\b \b")
                elif ch == "\x1b":       # Esc
                    if self.typing:
                        sys.stdout.write("  [cancelled]\n")
                        self._stop_typing()
                elif ch == "P" and not self.typing:
                    then = self.toggle_pause
                elif ch.isprintable():
                    if not self.typing:
                        self._start_typing()
                    self.buffer.append(ch)
                    sys.stdout.write(ch)
                sys.stdout.flush()
            if then:
                then()

    def read_plain(self):
        """Fallback for non-Windows (testing): plain line input, no hotkey."""
        while self.running:
            try:
                line = input()
            except EOFError:
                break
            if line.strip().lower() == "p":
                self.toggle_pause()
            else:
                self.submit(line)


def start_hotkey(console):
    """Global Shift+P. Ignored in the terminal itself (there it's handled by
    the line reader) and for keys the bot presses."""
    import ctypes
    from pynput import keyboard

    user32 = ctypes.windll.user32
    terminal = user32.GetForegroundWindow()  # the window you started main.py from
    state = {"shift": False, "p_down": False}
    shifts = (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)

    def is_p(key):
        return getattr(key, "vk", None) == VK_P or getattr(key, "char", None) in ("p", "P")

    def on_press(key):
        if key in shifts:
            state["shift"] = True
        elif is_p(key) and not state["p_down"]:
            state["p_down"] = True  # ignore key repeat while held
            if state["shift"] and user32.GetForegroundWindow() != terminal:
                console.toggle_pause()

    def on_release(key):
        if key in shifts:
            state["shift"] = False
        elif is_p(key):
            state["p_down"] = False

    def win32_event_filter(msg, data):
        return not (data.flags & LLKHF_INJECTED)

    listener = keyboard.Listener(
        on_press=on_press, on_release=on_release, win32_event_filter=win32_event_filter
    )
    listener.daemon = True
    listener.start()
    return listener


def start_overlay(agent):
    """The pop-up at the top of the screen. Returns None if it can't start."""
    try:
        from overlay import Overlay
        overlay = Overlay(agent).start()
    except Exception as e:  # e.g. Python installed without tkinter
        print(f"Pop-up off: {e}")
        return None
    agent.capture = overlay.wrap_capture(agent.capture)  # keep it out of the AI's screenshots
    return overlay


def start_dictation(console, overlay=None):
    """Hold Shift to talk to the bot. Returns None if there's no mic or the
    audio packages aren't installed."""
    try:
        from dictate import ShiftDictation
    except ImportError as e:
        print(f"Voice input off ({e}). Install it with: pip install sounddevice numpy")
        return None

    agent = console.agent
    state = {"listening": False, "heard": False}
    set_voice = overlay.set_voice if overlay else (lambda s: None)

    def on_listening():
        state.update(listening=True, heard=False)
        set_voice("listening")
        console.log("[listening... release Shift to send]")

    def on_text(text):
        state["heard"] = True
        console.log(f"You (voice): {text}")
        console.submit(text)

    def on_done():
        set_voice("")
        agent.voice_pause.clear()  # after on_text, so the message is already queued
        if state["listening"] and not state["heard"]:
            console.log("[nothing sent]")
        state["listening"] = False

    try:
        return ShiftDictation(
            on_text=on_text,
            on_press=agent.voice_pause.set,      # hold still while Shift is down
            on_listening=on_listening,
            on_transcribing=lambda: set_voice("transcribing"),
            on_error=lambda e: console.log(f"[dictation error] {e}"),
            on_done=on_done,
        ).start()
    except Exception as e:  # e.g. no microphone
        print(f"Voice input off: {e}")
        return None


def main():
    windows = sys.platform == "win32"
    if not windows:
        print("Warning: this bot is made for Windows.")

    agent = Agent(Computer(), capture)
    console = Console(agent)
    agent.log = console.log

    threading.Thread(target=agent.run, daemon=True).start()
    if windows:
        start_hotkey(console)  # first: it remembers this terminal as the focused window
        overlay = start_overlay(agent) if SHOW_OVERLAY else None
        start_dictation(console, overlay)

    print(f"Computer-use bot ({MODEL}). Type an instruction and press Enter.")
    print("Hold Shift to talk, or type. Shift+P pauses/resumes. /help for more.\n")
    try:
        console.read_windows() if windows else console.read_plain()
    except KeyboardInterrupt:
        pass
    finally:
        agent.stop()
        print("\nBye.")


if __name__ == "__main__":
    main()
