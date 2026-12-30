"""Windows computer-use bot. Run:  msmd   (or: python -m msmd).  msmd --help lists the commands.

Type an instruction and press Enter. The bot works on it and you can keep
typing to steer it at any time.

  Hold Shift   talk to the bot: hold Shift on its own, speak, release
  Shift+P      pause / resume, in any window (while you type a message, it's a capital P)
  Esc          throw away the line you're typing
  Click MSMD   show or hide what it did for that message
  Ctrl+C       copy the text you selected with the mouse; with none selected, exit
  /model       choose which AI model to use (/model default: back to the standard one)
  /tier        choose the model's tier: cheaper or faster
  /clear       forget the conversation and start fresh
  /quit        exit

Closing this window doesn't stop MSMD: you can still hold Shift to talk. To
close it then, click the ✕ on the pop-up or type  msmd stop

While you're typing or talking the bot holds still, so it can't click away
from this window mid-sentence. When you finish, it reads your message.
"""

import os
import queue
import sys
import threading
import time

from . import __version__, config, model
from .model import tier_name
from .overlay import describe_tool
from .ui import ChatApp

SHOW_OVERLAY = True   # the pop-up at the top of the screen (only you see it)

PAUSE_KEY_SECONDS = 0.6   # Shift+P and the "p" it types arrive within this time

HELP = __doc__.split("\n\n", 1)[1].strip()

USAGE = f"""MSMD {__version__} - Monkey See Monkey Do, an AI that uses your Windows computer.

  msmd            start MSMD
  msmd background start MSMD without its window: hold Shift to talk
  msmd stop       close the MSMD that runs in the background
  msmd key        show your OpenRouter API key, and change it
  msmd model      choose which AI model MSMD uses
  msmd update     update MSMD to the newest version
  msmd version    show the version
  msmd set version 1.4.1
                  change to that version, older or newer
  msmd --help     show this help"""


def duration(seconds):
    """8.4 -> '8.4 s', 83 -> '1 min 23 s'."""
    if seconds < 59.95:
        return f"{seconds:.1f} s"
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes} min {seconds} s"


def foreground_window():
    """The window in front now."""
    if sys.platform != "win32":
        return 0
    import ctypes
    return ctypes.windll.user32.GetForegroundWindow()


class Console:
    """The chat in the terminal: what to show and what to do with what you
    type. ui.py draws it. Any thread may call this; see `events`."""

    STATUS = {"thinking": "Thinking", "acting": "Working", "replanning": "Got it, re-planning"}

    close = None      # what the ✕ on the pop-up does; without this, there's no ✕

    def __init__(self, agent):
        self.agent = agent
        self.events = queue.Queue()   # (what, arguments): what the app still has to draw
        self.typed = ""               # what's in the typing box
        self.terminal = None          # this terminal's window, known once the user has typed in it
        self.pause_key_until = 0.0    # a "p" typed before this is from Shift+P
        self.last_typed = 0.0         # when the last letter was typed
        self.answers = None           # while /model or /tier runs: where the answers go
        self.asking = False           # ...and it's waiting for one now
        self.voice = ""               # "", "listening" or "transcribing"
        self.running = True
        self.started = None           # when the prompt for the current task was sent
        self.last_sent = None         # when the newest message was sent
        self.last_state = "idle"
        agent.add_listener(self.on_event)

    def run(self):
        """Show the chat until the user leaves."""
        self.app = ChatApp(self)
        self.app.run()

    def on_event(self, kind, data):
        """Show what the agent reports."""
        if kind == "done" and data["text"]:
            self.show("reply", data["text"], not data["tools"])
        elif kind == "tool":
            self.show("action", describe_tool(data["name"], data["args"]))
        elif kind == "notice":
            self.log(data["text"])
        elif kind == "status":
            state = data["state"]
            if state == "idle" and self.last_state != "idle":
                if self.started is not None:
                    self.show("done", duration(time.monotonic() - self.started))
                # A message sent at the last moment is the next task.
                self.started = None if self.agent.inbox.empty() else self.last_sent
            self.last_state = state

    # --- output ---
    def show(self, what, *args):
        """Add something to the chat: one of ChatApp's show_ methods and its arguments."""
        self.events.put((what, args))

    def log(self, text):
        self.show("note", text, "error" in text.lower() or "(HTTP " in text)

    def model(self):
        """The model and tier in use now."""
        return config.CHAT_MODEL, tier_name(config.CHAT_PROVIDER)

    def status(self):
        """The line above the typing box: (which monkey, text, moving dots)."""
        if self.voice == "listening":
            return "listening", "Listening. Release Shift to send", True
        if self.voice == "transcribing":
            return "transcribing", "Writing down what you said", True
        if self.agent.manual_pause.is_set():
            return "paused", "Paused. Press Shift+P to resume", False
        if self.typed or self.answers:
            return "typing", "Waiting while you type" if self.last_state in self.STATUS else "", False
        if self.last_state in self.STATUS:
            seconds = "" if self.started is None else f"  {int(time.monotonic() - self.started)} s"
            return self.last_state, self.STATUS[self.last_state] + seconds, True
        if self.last_state == "error":
            return "error", "Couldn't reach the model", False
        return "idle", "", False

    # --- Shift+P ---
    def pause_key(self):
        """Shift+P was pressed, in any window (hotkeys.py calls this). It
        pauses or resumes, unless it's a capital P in a message."""
        now = time.monotonic()
        if self.typed and foreground_window() == self.terminal:
            # The letter can get here before the hotkey does.
            if self.typed not in ("p", "P") or now - self.last_typed > PAUSE_KEY_SECONDS:
                return
            self.show("remove_pause_key")
        self.pause_key_until = now + PAUSE_KEY_SECONDS
        self.toggle_pause()

    def is_pause_key(self, typed):
        """Is the "p" that just arrived from Shift+P, not part of a message?"""
        now = time.monotonic()
        if typed or now > self.pause_key_until:
            return False
        self.pause_key_until = now + PAUSE_KEY_SECONDS   # it repeats while it's held down
        return True

    def toggle_pause(self):
        pause = self.agent.manual_pause
        if pause.is_set():
            pause.clear()
        else:
            pause.set()

    # --- input ---
    def ignore_keys(self):
        """True while the bot is pressing keys, which can land in this terminal."""
        return self.agent.acting.is_set()

    def typed_here(self):
        """The user typed a letter in the box, so this terminal is in front."""
        self.last_typed = time.monotonic()
        self.terminal = self.agent.terminal = foreground_window()

    def typing_changed(self, text):
        self.typed = text
        self._hold_still()

    def _hold_still(self):
        """The bot waits while there's something in the box or a question open."""
        if self.typed or self.answers:
            self.agent.hold("typing")
        else:
            self.agent.release("typing")

    def entered(self, line):
        """Enter was pressed."""
        if self.answers:
            if self.asking:
                self.asking = False
                self.show("answered", line)
                self.answers.put(line)
        else:
            self.submit(line)   # before the bot stops holding still, so it reads this first
        self.typing_changed("")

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
            self.log("Conversation cleared")
        elif command == "/model":
            self.ask_questions(model.model_command)
        elif command.split() == ["/model", "default"]:
            self.ask_questions(model.use_default)
        elif command.startswith("/model "):
            self.log("Type /model to choose a model, or /model default for the standard one")
        elif command == "/tier":
            self.ask_questions(model.tier_command)
        elif command in ("/help", "/?"):
            self.show("help", HELP)
        else:
            self.show("user", line)
            self.last_sent = time.monotonic()
            if self.started is None:
                self.started = self.last_sent
            self.agent.send(line)
            if self.agent.manual_pause.is_set():
                self.log("Paused: press Shift+P to start")

    # --- /model and /tier ---
    def ask_questions(self, questions):
        """Run /model or /tier in the chat. The bot holds still until it's done.
        Then the questions make way for one line on what changed, unless
        something went wrong: that stays."""
        self.answers = answers = queue.Queue()
        self._hold_still()

        def ask(prompt, cancelled=""):
            self.show("asking", prompt.strip().rstrip(":"))
            self.asking = True
            answer = answers.get()
            if answer is None:
                raise SystemExit(cancelled)
            return answer

        def work():
            model_before, tier_before = self.model()
            summary = "Nothing changed."
            try:
                with model.talking_through(lambda text: self.show("said", text), ask):
                    if questions(running=True):    # it didn't work, and it has said why
                        summary = None
            except SystemExit:    # cancelled
                pass
            except Exception as e:
                self.show("said", f"Couldn't change the model: {e}")
                summary = None
            finally:
                model_now, tier_now = self.model()
                changed = [f"{what} to {now}" for what, before, now in (
                    ("model", model_before, model_now), ("tier", tier_before, tier_now)) if now != before]
                if changed:
                    summary = "Changed " + " and ".join(changed)
                self.show("asked", summary)
                self.answers, self.asking = None, False
                self._hold_still()

        threading.Thread(target=work, daemon=True).start()

    def cancel_question(self):
        """Returns False if there was no question."""
        answers = self.answers
        if answers:
            answers.put(None)
        return bool(answers)

    def copy(self, text):
        from .clipboard import set_text
        try:
            set_text(text)
        except Exception as e:
            self.log(f"Couldn't copy that: {e}")


class Background(Console):
    """Takes the chat's place when there's no window: only the pop-up shows
    what happens. See background.py."""

    overlay = None

    def run(self, quit_event):
        """Until the user closes it, or opens the chat."""
        from .background import is_set
        while self.running and not is_set(quit_event):
            time.sleep(0.1)

    def close(self):
        self.running = False

    def show(self, what, *args):
        pass          # there's no chat

    def log(self, text):
        important = ("error" in text.lower() or "(HTTP " in text or text.startswith("Voice input off"))
        if important and self.overlay:
            self.overlay.note(text)


def start_overlay(console):
    """The pop-up at the top of the screen. Returns None if it can't start."""
    try:
        from .overlay import Overlay
        overlay = Overlay(console.agent, on_close=console.close).start()
    except Exception as e:  # e.g. Python installed without tkinter
        console.log(f"Pop-up off: {e}")
        return None
    if not overlay.excluded_from_capture:
        console.log("This Windows version can't hide the pop-up from screenshots, "
                    "so the AI will see it too (needs Windows 10 version 2004 or later).")
    return overlay


def make_dictation(console, overlay=None):
    """Hold Shift to talk to the bot. Returns None if there's no mic or the
    audio packages aren't installed."""
    try:
        from .dictate import ShiftDictation
    except ImportError as e:
        console.log(f"Voice input off ({e}). Install it with: pip install sounddevice numpy")
        return None

    agent = console.agent
    state = {"listening": False, "heard": False}
    set_voice = overlay.set_voice if overlay else (lambda s: None)
    set_voice_text = overlay.set_voice_text if overlay else None  # live transcript in the pop-up

    def on_listening():
        state.update(listening=True, heard=False)
        set_voice("listening")
        console.voice = "listening"

    def on_text(text):
        state["heard"] = True
        console.submit(text)

    def on_transcribing():
        set_voice("transcribing")
        console.voice = "transcribing"

    def on_done():
        set_voice("")
        console.voice = ""
        agent.release("voice")  # after on_text, so the message is already queued
        if state["listening"] and not state["heard"]:
            console.log("Nothing heard, so nothing was sent")
        state["listening"] = False

    try:
        return ShiftDictation(
            on_text=on_text,
            on_press=lambda: agent.hold("voice"),  # hold still while Shift is down
            on_listening=on_listening,
            on_transcribing=on_transcribing,
            on_partial=set_voice_text or (lambda text: None),
            on_draft=agent.draft,  # start on the answer; nothing happens until you let go of Shift
            on_error=lambda e: console.log(f"[dictation error] {e}"),
            on_done=on_done,
        )
    except ImportError as e:  # sounddevice / numpy are imported when the mic opens
        console.log(f"Voice input off ({e}). Install it with: pip install -r requirements.txt")
        return None
    except Exception as e:  # e.g. no microphone
        console.log(f"Voice input off: {e}")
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
    if command == "background":
        from .background import background_command
        return background_command()
    if command == "stop":
        from .background import stop_command
        return stop_command()
    if command == "run-background":     # what `msmd background` and closing the window start
        return run_background()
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
    if command == "set":
        from .versions import USAGE as SET_USAGE, set_version
        if [a.lower() for a in args[1:2]] == ["version"]:
            return set_version(args[2:])
        print(SET_USAGE)
        return 2
    if command in ("--help", "-h", "help", "/?"):
        print(USAGE)
        return 0
    print(f"Unknown command: {args[0]}\n")
    print(USAGE)
    return 2


def start_agent(console_class, terminal):
    """Start everything but the chat itself. `terminal` is the window that MSMD
    runs in, if there is one. Returns (console, a function that cleans up)."""
    from . import screen, uia
    from .agent import Agent, warm_connection
    from .hotkeys import start_hotkeys
    from .screen import capture, make_dpi_aware, screen_signature
    from .tools import Computer

    make_dpi_aware()  # before anything touches the screen or the mouse

    agent = Agent(Computer(), capture, screen_signature=screen_signature, warm_up=warm_connection)
    if terminal:
        agent.terminal = terminal
        screen.own_window = lambda: uia.where_visible(agent.terminal)
    console = console_class(agent)
    threading.Thread(target=agent.run, daemon=True).start()

    overlay = console.overlay = start_overlay(console) if SHOW_OVERLAY else None
    if overlay and not overlay.excluded_from_capture:
        agent.watch_screen = False  # it would see the pop-up move, not just the apps
    start_hotkeys(on_pause=console.pause_key, dictation=make_dictation(console, overlay))

    def clean_up():
        agent.stop()
        agent.release_held("the bot is closing")  # don't leave a key stuck down
        agent.computer.finish_paste()  # or your clipboard text swapped out

    return console, clean_up


def run_background():
    """MSMD without a window. Returns the exit code."""
    from . import background
    from .apikey import read_saved_key

    if sys.platform != "win32":
        return 1
    quit_event, already_running = background.announce(background.BACKGROUND)
    # A chat that was just closed needs a moment. One that stays is another
    # window: it already listens for Shift, and two would both answer.
    if already_running or not background.wait_until_gone(background.CHAT, 3):
        return 0
    if not os.environ.get("OPENROUTER_API_KEY"):
        os.environ["OPENROUTER_API_KEY"] = read_saved_key() or ""
    console, clean_up = start_agent(Background, None)
    if console.overlay:       # without the pop-up you couldn't see that it's running
        console.run(quit_event)
    clean_up()
    return 0


def main(args=None):
    code = run_command(sys.argv[1:] if args is None else args)
    if code is not None:
        sys.exit(code)
    if sys.platform != "win32":
        sys.exit("This bot runs on Windows.")

    from . import background
    from .apikey import ensure_api_key

    if not sys.stdout.isatty():
        sys.exit("MSMD needs a terminal window, such as Windows Terminal or PowerShell.")
    ensure_api_key()  # asks for a key (and saves it) if there's no working one; checks the balance
    problem = None
    try:
        background.announce(background.CHAT)
        background.stop()  # this window takes over
    except Exception as e:
        problem = e

    console, clean_up = start_agent(Console, foreground_window())   # the window you started MSMD from
    try:
        background.keep_running_when_closed(clean_up)
    except Exception as e:
        problem = e
    if problem:
        console.log(f"MSMD will stop when you close this window: {problem}")
    try:
        console.run()
    except KeyboardInterrupt:
        pass
    finally:
        clean_up()
        print("Bye.")


if __name__ == "__main__":
    main()
