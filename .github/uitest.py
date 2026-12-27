import subprocess, sys, os
OUT = os.path.abspath("result.txt")
if len(sys.argv) == 1:
    p = subprocess.Popen(["conhost.exe", sys.executable, __file__, "child"]); 
    try: p.wait(60)
    except subprocess.TimeoutExpired: p.kill(); print("TIMEOUT")
    t = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else "no result"
    sys.stdout.reconfigure(encoding="utf-8"); print(t); sys.exit(0 if "WINDOWS OK" in t else 1)
import ctypes, threading, time, traceback, msvcrt
from ctypes import wintypes as w
from unittest.mock import MagicMock
log = open(OUT, "w", encoding="utf-8")
try:
    os.environ.setdefault("OPENROUTER_API_KEY", "dummy")
    from msmd import agent as A, main as M
    k = ctypes.WinDLL("kernel32"); k.GetStdHandle.restype = w.HANDLE
    k.ReadConsoleOutputCharacterW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD, ctypes.POINTER(w.DWORD)]
    h = k.GetStdHandle(-11)
    def text():
        cols = os.get_terminal_size().columns; out = []
        for y in range(120):
            b = ctypes.create_unicode_buffer(cols + 1); n = w.DWORD()
            k.ReadConsoleOutputCharacterW(h, b, cols, y << 16, ctypes.byref(n)); out.append(b.value.rstrip())
        return "\n".join(out).rstrip()
    keys = []
    msvcrt.kbhit = lambda: bool(keys)
    msvcrt.getwch = lambda: keys.pop(0)
    def ty(s): keys.extend(s)
    def fake(m, **kw): time.sleep(1.5); return {"content": "Hello from MSMD", "tool_calls": []}
    ag = A.Agent(MagicMock(held={}, release_all=lambda: []), lambda: MagicMock(width=1, height=1, cursor=None, jpeg=b""), call_model=fake)
    c = M.Console(ag); assert c.screen.fancy, "colors were not turned on"
    threading.Thread(target=ag.run, daemon=True).start()
    c.screen.header("1.3.2", "openai/gpt-6.1-terra", "openai/flex")
    threading.Thread(target=c.read_keys, daemon=True).start()
    time.sleep(.3); ty("hello there\r"); time.sleep(.7); mid = text(); time.sleep(2)
    ty("half"); time.sleep(.3); t = text()
    log.write("size %s\n%s\n" % (os.get_terminal_size(), t))
    assert "Thinking" in mid and "Hello from MSMD" in t and "Done in" in t and "› half" in t
    assert t.count("┌") == 1 and "\x1b" not in t
    for i in range(40): c.log(f"filler {i}")
    time.sleep(.3); t = text(); assert t.count("┌") == 1, "box repeated after scrolling"
    log.write("WINDOWS OK\n")
except BaseException: log.write(traceback.format_exc())
log.close(); os._exit(0)
