# Closes a real MSMD console window on Windows and checks that MSMD carries on in the background.
import ctypes, faulthandler, os, subprocess, sys, time, traceback
OUT = os.path.abspath("result.txt"); os.environ["OPENROUTER_API_KEY"] = "dummy"
from msmd import apikey, background as B, main as M, overlay, updater
if len(sys.argv) > 1:      # the chat, in its own window
    log = open(OUT, "a", encoding="utf-8", buffering=1); faulthandler.enable(log)
    M.ensure_api_key = apikey.ensure_api_key = lambda: None
    try: M.main([])
    except BaseException: log.write(traceback.format_exc())
    log.write("chat ended by itself\n"); os._exit(0)
sys.stdout.reconfigure(encoding="utf-8"); u = ctypes.windll.user32; bad = []
def check(name, ok, *more):
    print("ok  " if ok else "FAIL", name, *more, flush=True)
    if not ok: bad.append(name)
def until(f, s=15):
    end = time.time() + s
    while time.time() < end:
        if f(): return True
        time.sleep(.1)
    return False
def windows():
    found = []
    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def f(h, _):
        c = ctypes.create_unicode_buffer(64); u.GetClassNameW(ctypes.c_void_p(h), c, 64); p = ctypes.c_uint32(); u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(p))
        r = (ctypes.c_long * 4)(); u.GetWindowRect(ctypes.c_void_p(h), r)
        if u.IsWindowVisible(ctypes.c_void_p(h)): found.append((c.value, p.value, h, tuple(r)))
        return 1
    u.EnumWindows(f, None); return found
tk = lambda: [w for w in windows() if w[0].startswith("Tk")]
def chat():
    p = subprocess.Popen(["conhost.exe", sys.executable, __file__, "child"])
    check("chat opens", until(lambda: B.is_running(B.CHAT)) and until(lambda: len(tk()) == 1), tk()); time.sleep(3); return p
print("installed as", updater.install_kind(), B._command())
c = chat(); con = [w for w in windows() if w[0] == "ConsoleWindowClass" and w[1] != os.getpid()]; print("console", con)
t = time.time(); u.PostMessageW(ctypes.c_void_p(con[-1][2]), 0x10, 0, 0)
check("window closes", until(lambda: not B.is_running(B.CHAT)), f"{time.time() - t:.1f} s")
check("carries on in the background", until(lambda: B.is_running(B.BACKGROUND)), f"{time.time() - t:.1f} s")
check("pop-up shows", until(lambda: len(tk()) == 1), f"{time.time() - t:.1f} s"); time.sleep(4); check("still there", B.is_running(B.BACKGROUND) and len(tk()) == 1, tk())
c = chat(); check("opening the chat takes over", not B.is_running(B.BACKGROUND) and len(tk()) == 1)
con = [w for w in windows() if w[0] == "ConsoleWindowClass" and w[1] != os.getpid()]; u.PostMessageW(ctypes.c_void_p(con[-1][2]), 0x10, 0, 0)
check("background again", until(lambda: B.is_running(B.BACKGROUND)) and until(lambda: not B.is_running(B.CHAT)) and until(lambda: len(tk()) == 1)); time.sleep(1.5)
r = tk()[0][3]; u.SetCursorPos(r[2] - 6, r[1] + 7); time.sleep(.3); u.mouse_event(2, 0, 0, 0, 0); time.sleep(.05); u.mouse_event(4, 0, 0, 0, 0)
check("the x closes it", until(lambda: not B.is_running(B.BACKGROUND), 6), r); B.stop()
B.start(); check("starts without a chat", until(lambda: B.is_running(B.BACKGROUND)) and until(lambda: len(tk()) == 1))
B.start(); time.sleep(4); check("only one at a time", len(tk()) == 1)
out = subprocess.run([sys.executable, "-I", "-m", "msmd", "stop"], capture_output=True, text=True); check("msmd stop", "closed" in out.stdout and not B.is_running(B.BACKGROUND), out)
print(open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else ""); print("WINDOWS OK" if not bad else f"FAILED: {bad}"); sys.exit(bool(bad))
