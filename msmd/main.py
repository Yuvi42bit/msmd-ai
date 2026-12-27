"""Windows computer-use bot. Run:  msmd   (or: python -m msmd).  msmd --help lists the commands.

Type an instruction and press Enter. The bot works on it and you can keep
typing to steer it at any time.

  Hold Shift   talk to the bot: hold Shift on its own, speak, release
  Shift+P      pause / resume (anywhere; in this terminal, on an empty line)
  Esc          throw away the line you're typing
  /model       choose which AI model to use (/model default: back to the standard one)
  /tier        choose the model's tier: cheaper or faster
  /clear       forget the conversation and start fresh
  /quit        exit (or Ctrl+C)

While you're typing or talking the bot holds still, so it can't click away
from this window mid-sentence. When you finish, it reads your message.
"""

import sys
import threading
import time

from . import __version__
from .config import CHAT_MODEL, VERSION

SHOW_OVERLAY = True   # the pop-up at the top of the screen (only you see it)

HELP = __doc__.split("\n\n", 1)[1].strip()

USAGE = f"""MSMD {__version__} - Monkey See Monkey Do, an AI that uses your Windows computer.

  msmd            start MSMD
  msmd key        show your OpenRouter API key, and change it
  msmd model      choose which AI model MSMD uses
  msmd update     update MSMD to the newest version
  msmd version    show the version
  msmd --help     show this help"""


def duration(seconds):
    """8.4 -> '8.4 s', 83 -> '1 min 23 s'."""
    if seconds < 59.95:
        return f"{seconds:.1f} s"
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes} min {seconds} s"


class Console:
    def __init__(self, agent):
        self.agent = agent
        self.lock = threading.Lock()
        self.buffer = []          # what the user is typing
        self.held_logs = []       # bot output that arrived while the user was typing
        self.typing = False       # a line is open (set on the first key, cleared by Enter/Esc)
        self.running = True
        self.question = None      # /model or /tier was typed: read_keys runs this
        self.started = None       # when the prompt for the current task was sent
        self.last_sent = None     # when the newest message was sent
        self.last_state = "idle"
        agent.add_listener(self.on_event)

    def on_event(self, kind, data):
        """Print what the agent reports."""
        if kind == "done" and data["text"]:
            self.log(f"AI: {data['text']}")
        elif kind == "tool":
            args = ", ".join(f"{k}={v!r}" for k, v in data["args"].items() if v is not None)
            self.log(f"  -> {data['name']}({args if len(args) <= 120 else args[:117] + '...'})")
        elif kind == "notice":
            self.log(data["text"])
        elif kind == "status":
            state = data["state"]
            if state == "idle" and self.last_state != "idle":
                if self.started is not None:
                    self.log(f"[done in {duration(time.monotonic() - self.started)}]")
                # A message sent at the last moment is the next task.
                self.started = None if self.agent.inbox.empty() else self.last_sent
                self.log("[waiting for your next message]")
            elif state == "replanning":
                self.log("[got your message: re-planning]")
            self.last_state = state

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
            self.started = None
            self.agent.clear()
            self.log("[conversation cleared]")
        elif command == "/model":
            from .model import model_command
            self.question = model_command
        elif command.split() == ["/model", "default"]:
            from .model import use_default
            self.question = use_default
        elif command.startswith("/model "):
            self.log("[type /model to choose a model, or /model default for the standard one]")
        elif command == "/tier":
            from .model import tier_command
            self.question = tier_command
        elif command in ("/help", "/?"):
            self.log(HELP)
        else:
            self.last_sent = time.monotonic()
            if self.started is None:
                self.started = self.last_sent
            self.agent.send(line)
            if self.agent.manual_pause.is_set():
                self.log("[queued: press Shift+P to start]")

    def _start_typing(self):
        self.typing = True
        self.agent.hold("typing")
        sys.stdout.write("> ")

    def _stop_typing(self):
        self.typing = False
        self.buffer.clear()
        self._flush_held()
        self.agent.release("typing")

    def ask_question(self, question):
        """Run /model or /tier here in this terminal. The bot holds still and
        its messages wait until it's done."""
        with self.lock:
            self.typing = True
            self.agent.hold("typing")
        try:
            question(running=True)
        except SystemExit:   # Ctrl+C at a question: back to MSMD, don't close it
            print("Nothing changed.")
        except Exception as e:
            print(f"Couldn't change the model: {e}")
        finally:
            with self.lock:
                self._stop_typing()

    def read_keys(self):
        """Read keys one at a time so Shift+P on an empty line can toggle the
        pause, and so we know when the user starts typing."""
        import msvcrt

        while self.running:
            if self.question:
                question, self.question = self.question, None
                self.ask_question(question)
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


def start_overlay(agent):
    """The pop-up at the top of the screen. Returns None if it can't start."""
    try:
        from .overlay import Overlay
        overlay = Overlay(agent).start()
    except Exception as e:  # e.g. Python installed without tkinter
        print(f"Pop-up off: {e}")
        return None
    if not overlay.excluded_from_capture:
        print("Note: this Windows version can't hide the pop-up from screenshots, "
              "so the AI will see it too (needs Windows 10 version 2004 or later).")
    return overlay


def make_dictation(console, overlay=None):
    """Hold Shift to talk to the bot. Returns None if there's no mic or the
    audio packages aren't installed."""
    try:
        from .dictate import ShiftDictation
    except ImportError as e:
        print(f"Voice input off ({e}). Install it with: pip install sounddevice numpy")
        return None

    agent = console.agent
    state = {"listening": False, "heard": False}
    set_voice = overlay.set_voice if overlay else (lambda s: None)
    set_voice_text = overlay.set_voice_text if overlay else None  # live transcript in the pop-up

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
        agent.release("voice")  # after on_text, so the message is already queued
        if state["listening"] and not state["heard"]:
            console.log("[nothing sent]")
        state["listening"] = False

    try:
        return ShiftDictation(
            on_text=on_text,
            on_press=lambda: agent.hold("voice"),  # hold still while Shift is down
            on_listening=on_listening,
            on_transcribing=lambda: set_voice("transcribing"),
            on_partial=set_voice_text,
            on_error=lambda e: console.log(f"[dictation error] {e}"),
            on_done=on_done,
        )
    except ImportError as e:  # sounddevice / numpy are imported when the mic opens
        print(f"Voice input off ({e}). Install it with: pip install -r requirements.txt")
        return None
    except Exception as e:  # e.g. no microphone
        print(f"Voice input off: {e}")
        return None


def run_command(args):
    """Handle `msmd <command>`. Returns an exit code, or None to start MSMD."""
    if not args:
        return None
    command = args[0].lower()
    if command in ("update", "upgrade", "--update"):
        from .updater import update
        return update()
    if command == "install-launcher":   # used by the installer and `msmd update`
        from .launcher import launcher_command
        return launcher_command()
    if command in ("key", "--key", "api-key"):
        from .apikey import key_command
        return key_command()
    if command in ("model", "--model"):
        from .model import model_command
        return model_command()
    # --version isn't shown in the help any more, but `msmd update` in 1.3.1 and
    # older runs it on the version it just installed.
    if command in ("version", "--version", "-v"):
        print(f"MSMD {__version__}")
        return 0
    if command in ("--help", "-h", "help", "/?"):
        print(USAGE)
        return 0
    print(f"Unknown command: {args[0]}\n")
    print(USAGE)
    return 2


def main(args=None):
    code = run_command(sys.argv[1:] if args is None else args)
    if code is not None:
        sys.exit(code)
    if sys.platform != "win32":
        sys.exit("This bot runs on Windows.")

    from .agent import Agent
    from .apikey import ensure_api_key
    from .hotkeys import start_hotkeys
    from .screen import capture, make_dpi_aware, screen_signature
    from .tools import Computer

    ensure_api_key()  # asks for a key (and saves it) if there's no working one; checks the balance
    make_dpi_aware()  # before anything touches the screen or the mouse
    import ctypes
    terminal = ctypes.windll.user32.GetForegroundWindow()  # the window you started MSMD from

    agent = Agent(Computer(), capture, screen_signature=screen_signature)
    console = Console(agent)
    threading.Thread(target=agent.run, daemon=True).start()

    overlay = start_overlay(agent) if SHOW_OVERLAY else None
    start_hotkeys(on_pause=console.toggle_pause, dictation=make_dictation(console, overlay),
                  terminal=terminal)

    print(f"Computer-use bot v{VERSION}, using {CHAT_MODEL}. Type an instruction and press Enter.")
    print("Hold Shift to talk, or type. Shift+P pauses/resumes. /help for more.\n")
    try:
        console.read_keys()
    except KeyboardInterrupt:
        pass
    finally:
        agent.stop()
        agent.release_held("the bot is closing")  # don't leave a key stuck down
        print("\nBye.")


if __name__ == "__main__":
    main()
