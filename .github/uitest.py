# Runs the real chat, hotkeys and pop-up in a real console window, with real key presses and clicks.
import subprocess, sys, os
OUT = os.path.abspath("result.txt")
if len(sys.argv) == 1:
    p = subprocess.Popen(["conhost.exe", sys.executable, __file__, "child"])
    try: p.wait(75)
    except subprocess.TimeoutExpired: p.kill(); print("TIMEOUT")
    t = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else "no result"
    sys.stdout.reconfigure(encoding="utf-8"); print(t); sys.exit(0 if "WINDOWS OK" in t else 1)
import ctypes, threading, time, traceback, json
from ctypes import wintypes as w
from unittest.mock import MagicMock
log = open(OUT, "w", encoding="utf-8", buffering=1)
os.environ.setdefault("OPENROUTER_API_KEY", "dummy")
def fail(): log.write(traceback.format_exc()); log.close(); os._exit(1)
try:
    from msmd import agent as A, main as M, config, hotkeys
    hotkeys.LLKHF_INJECTED = 0; hotkeys.LLMHF_INJECTED = 0   # the test's own key presses are injected
    k = ctypes.WinDLL("kernel32"); u = ctypes.WinDLL("user32")
    k.CreateFileW.restype = w.HANDLE; k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.ReadConsoleOutputCharacterW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD, ctypes.POINTER(w.DWORD)]
    def text():
        h = k.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None); cols, rows = os.get_terminal_size(); out = []
        for y in range(rows):
            b = ctypes.create_unicode_buffer(cols + 1); n = w.DWORD()
            k.ReadConsoleOutputCharacterW(h, b, cols, y << 16, ctypes.byref(n)); out.append(b.value.rstrip())
        k.CloseHandle(w.HANDLE(h)); return "\n".join(out)
    from pynput.keyboard import Controller, Key; kb = Controller()
    def ty(s):
        for ch in s: kb.press(ch); kb.release(ch); time.sleep(.03)
        time.sleep(.2)
    def tap(*ks):
        for x in ks: kb.press(x); kb.release(x); time.sleep(.05)
        time.sleep(.2)
    turn = [0]
    def fake(m, on_tool_update=None, **kw):
        turn[0] += 1; time.sleep(1)
        if turn[0] == 1:
            c = {0: {"id": "a", "type": "function", "function": {"name": "actions", "arguments": json.dumps({"steps": [{"tool": "wait", "ms": 5}, {"tool": "wait_for", "name": "Notepad"}], "done": None})}}}
            on_tool_update(c, True); return {"content": "", "tool_calls": [c[0]]}
        return {"content": "Hello from MSMD", "tool_calls": []}
    comp = MagicMock(held={}, release_all=lambda: []); comp.run = lambda n, a, s: "ok"
    ag = A.Agent(comp, lambda: MagicMock(width=1, height=1, cursor=None, jpeg=b""), call_model=fake)
    c = M.Console(ag); threading.Thread(target=ag.run, daemon=True).start()
    overlay = M.start_overlay(c); hotkeys.start_hotkeys(on_pause=c.pause_key)
    P = ag.manual_pause
    def test():
        try:
            time.sleep(2.5); t = text(); log.write(f"size {os.get_terminal_size()}\n"); assert "Message MSMD" in t, t
            u.SetForegroundWindow(k.GetConsoleWindow()); time.sleep(.3)
            log.write(f"console in front: {u.GetForegroundWindow() == k.GetConsoleWindow()}\n")
            ty("helo there"); tap(*[Key.left] * 7); ty("l"); assert c.typed == "hello there", c.typed
            tap(Key.enter); time.sleep(4); t = text(); log.write(t + "\n"); assert "Hello from MSMD" in t and "Done in" in t and "hide 2 steps" in t
            def shift_p():
                kb.press(Key.shift); time.sleep(.1); kb.press("P"); time.sleep(.05); kb.release("P"); kb.release(Key.shift); time.sleep(.9)
            for i in range(6):
                shift_p(); assert P.is_set() == (i % 2 == 0) and c.typed == "", ("shift+p", i, P.is_set(), c.typed)
            ty("say "); shift_p(); assert c.typed == "say P" and not P.is_set(), c.typed
            tap(Key.esc); assert c.typed == ""
            lines = text().split("\n"); y = next(i for i, l in enumerate(lines) if "● MSMD" in l); x = lines[y].index("MSMD")
            cols, rows = os.get_terminal_size(); r = w.RECT(); hw = k.GetConsoleWindow(); u.GetClientRect(hw, ctypes.byref(r)); pt = w.POINT(int((x + 1.5) * r.right / cols), int((y + .5) * r.bottom / rows)); u.ClientToScreen(hw, ctypes.byref(pt))
            u.SetCursorPos(pt.x, pt.y); time.sleep(.2); u.mouse_event(2, 0, 0, 0, 0); u.mouse_event(4, 0, 0, 0, 0); time.sleep(.5)
            t = text(); assert "show 2 steps" in t and "waiting for" not in t, "click: " + t
            ty("/tier"); tap(Key.enter); time.sleep(4); ty("3"); tap(Key.enter); time.sleep(.7); t = text()
            assert "terra  openai/fast" in t.split("\n")[5] + t.split("\n")[4] + t.split("\n")[6], t
            c.copy("copied!"); from msmd import clipboard; assert clipboard.get_text_if_only_text() == "copied!"
            states = set(); end = time.time() + 1.5
            while time.time() < end: states.add("\n".join(text().split("\n")[:9])); time.sleep(.1)
            log.write(f"monkey frames seen: {len(states)}\n"); assert len(states) > 1
            ty("/quit"); tap(Key.enter); time.sleep(2); fail_late.set()
        except BaseException: fail()
    fail_late = threading.Event()
    threading.Thread(target=test, daemon=True).start()
    c.run(); log.write("WINDOWS OK: left with /quit\n"); log.close(); os._exit(0)
except BaseException: fail()
