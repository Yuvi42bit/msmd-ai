"""The one global keyboard + mouse hook: Shift+P to pause, hold Shift to dictate.
Keys and clicks the bot sends itself are ignored.

The bot works while you hold Shift and talk, so its keys and clicks would turn
into Shift+key and Shift+click. Before it acts it calls free_shift(): Windows is
told that Shift went up, and the repeats your keyboard keeps sending are
swallowed until you really let go."""

import ctypes
import threading

from .config import LLKHF_INJECTED, LLMHF_INJECTED

VK_P = 0x50
SHIFT_CODES = (0x10, 0xA0, 0xA1)   # VK_SHIFT, VK_LSHIFT, VK_RSHIFT
KEY_DOWN = (0x100, 0x104)          # WM_KEYDOWN, WM_SYSKEYDOWN


def start_hotkeys(on_pause=None, dictation=None, terminal=None):
    """on_pause() runs on Shift+P, except in the `terminal` window (default:
    the one focused now), where the line reader handles it so you can still
    type a capital P. `dictation` (a ShiftDictation) gets shift_down() /
    shift_up() / cancel(). Returns free_shift()."""
    from pynput import keyboard, mouse

    user32 = ctypes.windll.user32
    terminal = terminal or user32.GetForegroundWindow()
    shifts = (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)
    state = {"shift": None, "p_down": False, "freed": False}   # "shift": the one held down
    lock = threading.Lock()
    sender = keyboard.Controller()

    def free_shift():
        with lock:
            if state["shift"] is not None and not state["freed"]:
                state["freed"] = True
                sender.release(state["shift"])

    def give_back_shift():
        """The user is typing, not talking: Shift counts again."""
        with lock:
            if state["shift"] is not None and state["freed"]:
                state["freed"] = False
                sender.press(state["shift"])

    def key_filter(msg, data):
        if data.flags & LLKHF_INJECTED:
            return False
        if state["freed"] and data.vkCode in SHIFT_CODES and msg in KEY_DOWN:
            keys.suppress_event()   # a repeat: don't let it press Shift again
        return True

    def is_p(key):
        return getattr(key, "vk", None) == VK_P or getattr(key, "char", None) in ("p", "P")

    def on_press(key):
        if key in shifts:
            if state["shift"] is None:  # ignore key repeat while held
                state["shift"] = key
                if dictation:
                    dictation.shift_down()
            return
        if dictation:
            dictation.cancel()  # Shift + another key is typing, not talking
        give_back_shift()
        if is_p(key) and not state["p_down"]:
            state["p_down"] = True
            if state["shift"] is not None and on_pause and user32.GetForegroundWindow() != terminal:
                on_pause()

    def on_release(key):
        if key in shifts:
            with lock:
                state.update(shift=None, freed=False)
            if dictation:
                dictation.shift_up()
        elif is_p(key):
            state["p_down"] = False

    def on_click(x, y, button, pressed):
        if pressed and dictation:
            dictation.cancel()  # Shift+click: not a dictation

    keys = keyboard.Listener(on_press=on_press, on_release=on_release, win32_event_filter=key_filter)
    listeners = [
        keys,
        mouse.Listener(on_click=on_click,
                       win32_event_filter=lambda msg, data: not data.flags & LLMHF_INJECTED),
    ]
    for listener in listeners:
        listener.daemon = True
        listener.start()
    return free_shift
