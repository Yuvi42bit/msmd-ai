"""The one global keyboard + mouse hook: Shift+P to pause, hold Shift to dictate.
Keys and clicks the bot sends itself are ignored."""

import ctypes

from .config import LLKHF_INJECTED, LLMHF_INJECTED

VK_P = 0x50


def start_hotkeys(on_pause=None, dictation=None, terminal=None):
    """on_pause() runs on Shift+P, except in the `terminal` window (default:
    the one focused now), where the line reader handles it so you can still
    type a capital P. `dictation` (a ShiftDictation) gets shift_down() /
    shift_up() / cancel()."""
    from pynput import keyboard, mouse

    user32 = ctypes.windll.user32
    terminal = terminal or user32.GetForegroundWindow()
    shifts = (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)
    state = {"shift": False, "p_down": False}

    def is_p(key):
        return getattr(key, "vk", None) == VK_P or getattr(key, "char", None) in ("p", "P")

    def on_press(key):
        if key in shifts:
            if not state["shift"]:  # ignore key repeat while held
                state["shift"] = True
                if dictation:
                    dictation.shift_down()
            return
        if dictation:
            dictation.cancel()  # Shift + another key is typing, not talking
        if is_p(key) and not state["p_down"]:
            state["p_down"] = True
            if state["shift"] and on_pause and user32.GetForegroundWindow() != terminal:
                on_pause()

    def on_release(key):
        if key in shifts:
            state["shift"] = False
            if dictation:
                dictation.shift_up()
        elif is_p(key):
            state["p_down"] = False

    def on_click(x, y, button, pressed):
        if pressed and dictation:
            dictation.cancel()  # Shift+click: not a dictation

    listeners = [
        keyboard.Listener(on_press=on_press, on_release=on_release,
                          win32_event_filter=lambda msg, data: not data.flags & LLKHF_INJECTED),
        mouse.Listener(on_click=on_click,
                       win32_event_filter=lambda msg, data: not data.flags & LLMHF_INJECTED),
    ]
    for listener in listeners:
        listener.daemon = True
        listener.start()
    return listeners
