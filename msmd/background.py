"""MSMD without its window: only the pop-up, Shift to talk and Shift+P.

Closing the chat window starts it, and so does `msmd background`. The ✕ on the
pop-up, `msmd stop` and opening the chat again close it. (/quit and Ctrl+C in
the chat close MSMD completely, so they don't start it.)

Two named Windows events tell the programs about each other. An event is gone
as soon as every program that has it open has ended.
"""

import ctypes
import functools
import os
import subprocess
import sys
import time

CHAT = "Local\\MSMD-chat"               # there while a chat window is open
BACKGROUND = "Local\\MSMD-background"   # there while MSMD runs in the background; set: close it
CLOSE_SECONDS = 6                       # how long it gets to close

_SYNCHRONIZE, _MODIFY = 0x100000, 0x2
_ALREADY_EXISTS = 183
_CTRL_CLOSE = 2                         # the user closed the terminal window or tab
_NO_WINDOW, _NEW_GROUP, _OUTSIDE_JOB = 0x08000000, 0x200, 0x01000000

_keep = []    # things Windows still uses, so Python mustn't free them


@functools.cache
def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p    # by default ctypes would cut handles to 32 bits
    kernel32.CreateEventW.restype = kernel32.OpenEventW.restype = handle
    kernel32.CreateEventW.argtypes = [handle, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.SetEvent.argtypes = kernel32.CloseHandle.argtypes = [handle]
    kernel32.WaitForSingleObject.argtypes = [handle, ctypes.c_uint32]
    return kernel32


def announce(name):
    """Create the event `name`, which stays until this program ends. Returns
    (its handle, whether another program already had it)."""
    kernel32 = _kernel32()
    handle = kernel32.CreateEventW(None, True, False, name)
    return handle, ctypes.get_last_error() == _ALREADY_EXISTS


def is_running(name):
    kernel32 = _kernel32()
    handle = kernel32.OpenEventW(_SYNCHRONIZE, False, name)
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle)


def is_set(handle):
    return _kernel32().WaitForSingleObject(handle, 0) == 0


def wait_until_gone(name, seconds):
    """Returns False if it's still there after that long."""
    end = time.monotonic() + seconds
    while is_running(name):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def stop():
    """Close the MSMD in the background and wait until it's gone. Returns
    whether there was one."""
    if sys.platform != "win32":
        return False
    kernel32 = _kernel32()
    handle = kernel32.OpenEventW(_MODIFY, False, BACKGROUND)
    if not handle:
        return False
    kernel32.SetEvent(handle)
    kernel32.CloseHandle(handle)
    wait_until_gone(BACKGROUND, CLOSE_SECONDS)
    return True


def _command():
    from .updater import SOURCE_DIR, install_kind
    if install_kind() == "git":
        return [sys.executable, os.path.join(SOURCE_DIR, "main.py"), "run-background"]
    return [sys.executable, "-I", "-m", "msmd", "run-background"]


def start():
    """Start MSMD in the background, as a program of its own."""
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   cwd=os.path.expanduser("~"))
    flags = _NO_WINDOW | _NEW_GROUP
    try:
        # Some terminals end every program they started when they close.
        subprocess.Popen(_command(), creationflags=flags | _OUTSIDE_JOB, **options)
    except OSError:   # not every terminal lets a program out
        subprocess.Popen(_command(), creationflags=flags, **options)


def keep_running_when_closed(clean_up):
    """When the user closes this terminal window, carry on in the background.
    `clean_up` runs before this program ends."""
    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint32)
    def on_console_event(event):
        if event != _CTRL_CLOSE:
            return False      # not ours: Ctrl+C and so on work as always
        try:
            start()
            clean_up()        # Windows ends this program after 5 seconds anyway
        finally:
            os._exit(0)

    _keep.append(on_console_event)
    _kernel32().SetConsoleCtrlHandler(on_console_event, True)


def background_command():
    """`msmd background`. Returns the exit code."""
    if sys.platform != "win32":
        print("This bot runs on Windows.")
        return 1
    from .apikey import ensure_api_key
    if is_running(CHAT):
        print("MSMD is already open. Close its window and it keeps running in the background.")
        return 0
    ensure_api_key()   # the one in the background can't ask for it, but it gets this one
    stop()
    start()
    print("MSMD is starting in the background: hold Shift to talk. To close it, click the x on "
          "the pop-up or type  msmd stop")
    return 0


def stop_command():
    """`msmd stop`. Returns the exit code."""
    print("MSMD is closed." if stop() else "MSMD isn't running in the background.")
    return 0
