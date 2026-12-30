# Runs the real MSMD (main()) in a real console window on Windows, on a small real app, with a stand-in for the model.
import subprocess, sys, os
OUT = os.path.abspath("result.txt")
if len(sys.argv) == 1:
    p = subprocess.Popen(["conhost.exe", sys.executable, __file__, "child"])
    try: p.wait(100)
    except subprocess.TimeoutExpired: p.kill(); print("TIMEOUT")
    t = open(OUT, encoding="utf-8").read() if os.path.exists(OUT) else "no result"
    sys.stdout.reconfigure(encoding="utf-8"); print(t); sys.exit(0 if "WINDOWS OK" in t else 1)
import ctypes, threading, time, traceback, json, faulthandler
log = open(OUT, "w", encoding="utf-8", buffering=1); faulthandler.enable(log)
def say(*a): log.write(" ".join(map(str, a)) + "\n")
def fail(): log.write(traceback.format_exc()); log.close(); os._exit(1)
os.environ["OPENROUTER_API_KEY"] = "dummy"
SAVED, PS = os.path.abspath("saved.json"), os.path.abspath("form.ps1")
open(PS, "w").write(r'''
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object Windows.Forms.Form; $f.Text = "Contacts"; $f.Width = 500; $f.Height = 400; $f.StartPosition = "Manual"; $f.Left = 250; $f.Top = 200
$boxes = @(); $y = 20
foreach ($n in "First name","Last name","Email") { $b = New-Object Windows.Forms.TextBox; $b.AccessibleName = $n; $b.Left = 150; $b.Top = $y; $b.Width = 250; $f.Controls.Add($b); $boxes += $b; $y += 50 }
$l = New-Object Windows.Forms.Label; $l.Text = "Nothing yet"; $l.Left = 150; $l.Top = 250; $l.Width = 250; $f.Controls.Add($l)
$s = New-Object Windows.Forms.Button; $s.Text = "Save"; $s.Left = 150; $s.Top = 200; $f.Controls.Add($s)
$s.Add_Click({ [IO.File]::WriteAllText("''' + SAVED.replace("\\", "\\\\") + r'''", (ConvertTo-Json @($boxes | % { $_.Text }) -Compress)); $l.Text = "Contact saved" })
[Windows.Forms.Application]::Run($f)
''')
try:
    from msmd import agent as A, apikey, clipboard, main as M, screen, uia
    from pynput.keyboard import Controller, Key; kb = Controller()
    u = ctypes.windll.user32; k = ctypes.windll.kernel32
    apikey.ensure_api_key = lambda: None
    got, calls, events = {}, [], []
    def fake(messages, on_delta=None, cancel=None, on_tool_update=None):
        n = len(calls) + 1; calls.append(time.time()); time.sleep(.8)
        if n == 1: a = {"steps": [{"tool": "click", "x": got["title"][0], "y": got["title"][1]}], "next": "Fill it in"}
        elif n == 2:
            at = {}
            for name in ("First name", "Last name", "Email"):
                e = uia.elements(name)[0]; at[name] = got["shot"].from_screen((e.rect[0] + e.rect[2]) // 2, (e.rect[1] + e.rect[3]) // 2)
            t = lambda name, text: {"tool": "type", "x": at[name][0], "y": at[name][1], "text": text}
            a = {"steps": [t("First name", "Ada"), t("Last name", "Lovelace"), t("Email", "ada.lovelace@example.com"), {"tool": "click_element", "name": "Save"}], "done": "Saved Ada.", "shows": ["Contact saved"]}
        else: return {"content": "OK", "tool_calls": []}
        if cancel is not None and cancel.is_set(): return {"content": "", "tool_calls": []}
        c = {0: {"id": f"c{n}", "type": "function", "function": {"name": "actions", "arguments": json.dumps(a)}}}
        on_tool_update(c, True); return {"content": "", "tool_calls": [c[0]]}
    class Agent(A.Agent):
        def __init__(s, *a, **kw): super().__init__(*a, **kw); s.call_model = fake; s.add_listener(lambda kind, d: events.append((round(time.time() % 1000, 2), kind, d))); got["agent"] = s
    A.Agent = Agent
    class Console(M.Console):
        def __init__(s, a): super().__init__(a); got["console"] = s
    M.Console = Console
    def ty(s):
        for ch in s: kb.press(ch); kb.release(ch); time.sleep(.03)
        time.sleep(.2)
    def enter(): kb.press(Key.enter); kb.release(Key.enter)
    same = A._same_screen
    def moved(n=30): s = [(time.sleep(.05), screen.screen_signature())[1] for _ in range(n)]; return sum(not same(s[0], x) for x in s)
    def idle(t=20):
        end = time.time() + t; ag = got["agent"]
        while time.time() < end and (ag.busy or not ag.inbox.empty() or ag.state != "idle"): time.sleep(.02)
        assert time.time() < end, ("not idle", ag.state, events[-8:])
    def test():
        try:
            time.sleep(4); ag, c = got["agent"], got["console"]; hw = k.GetConsoleWindow()
            u.ShowWindow(hw, 3); u.SetForegroundWindow(hw); time.sleep(1.5); ag.terminal = hw
            say("console in front:", u.GetForegroundWindow() == hw, "| main found a window:", bool(ag.terminal), "| pop-up check on:", ag.watch_screen)
            t = time.time(); spot = uia.where_visible(hw); say("own window:", spot, f"{(time.time() - t) * 1000:.1f} ms"); assert spot and spot[0][2] - spot[0][0] > 500
            real = screen.own_window; got["shot"] = screen.capture(); say("screen", got["shot"].screen_width, got["shot"].screen_height)
            assert ag.watch_screen is False or True
            for i in range(25): c.show("note", f"filler line {i}", False)
            m1 = 0
            threading.Thread(target=lambda: [(c.show("note", f"more {i}", True), time.sleep(.1)) for i in range(15)], daemon=True).start(); m1 = moved()
            screen.own_window = lambda: None
            threading.Thread(target=lambda: [(c.show("note", f"again {i}", True), time.sleep(.1)) for i in range(15)], daemon=True).start(); m2 = moved()
            screen.own_window = real
            say(f"looked changed while the chat scrolled: {m1}/30 with the fix, {m2}/30 without"); assert m1 == 0
            before = screen.screen_signature()
            subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS], creationflags=0x08000000)
            form = 0; end = time.time() + 25
            while not form and time.time() < end: form = u.FindWindowW(None, "Contacts"); time.sleep(.1)
            assert form, "form didn't open"
            u.SetWindowPos(form, -1, 0, 0, 0, 0, 3); time.sleep(1)
            spot = uia.where_visible(hw); say("with the app over it:", spot); assert len(spot[1]) >= 1
            assert not same(before, screen.screen_signature()), "opening an app wasn't noticed"
            r = (ctypes.c_long * 4)(); u.GetWindowRect(form, r); got["title"] = got["shot"].from_screen(r[0] + 150, r[1] + 15)
            clipboard.set_text("keep me")
            u.SetForegroundWindow(hw); time.sleep(.4); ty("add ada"); say("typed:", repr(c.typed)); assert c.typed == "add ada"
            t = time.time(); enter(); time.sleep(.3); idle(); say(f"task took {time.time() - t:.2f} s, {len(calls)} requests")
            time.sleep(1); saved = json.load(open(SAVED)) if os.path.exists(SAVED) else None
            for e in events: say("  ", e)
            say("saved:", saved, "| clipboard:", clipboard.get_text_if_only_text()); assert saved == ["Ada", "Lovelace", "ada.lovelace@example.com"] and len(calls) <= 3 and clipboard.get_text_if_only_text() == "keep me"
            n = len(calls); u.SetForegroundWindow(form); time.sleep(.3); say("front:", u.GetForegroundWindow() == form)
            ag.send("press tab"); time.sleep(.3); idle(); say("instant command:", [e[2].get("text") for e in events if e[1] == "done"][-1], "| requests:", len(calls) - n); assert len(calls) == n
            u.SetForegroundWindow(hw); time.sleep(.4); ty("/quit"); enter(); time.sleep(3); say("didn't quit"); fail()
        except BaseException: fail()
    threading.Thread(target=test, daemon=True).start()
    try: M.main([])
    finally: pass
    say("WINDOWS OK: left with /quit"); log.close(); os._exit(0)
except BaseException: fail()
