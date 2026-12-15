"""The agent loop: screenshot -> model -> tool calls -> results -> screenshot ...

Runs in a background thread. The terminal UI (main.py) talks to it through
send(), pause flags and clear(). Anything that wants to follow along live
(the on-screen pop-up) registers with add_listener() and gets events:

  ("turn", {})                    the model starts a new answer
  ("reasoning", {"text": delta})  a piece of its thinking summary
  ("text", {"text": delta})       a piece of its reply
  ("tool", {"name", "args"})      it is about to run a tool
  ("done", {"text", "tools"})     the answer is complete (tools = number of tool calls)
  ("status", {"state"})           idle / thinking / acting / replanning / error
"""

import base64
import json
import os
import queue
import threading
import time

import requests

from prompt import SYSTEM_PROMPT
from tools import MAX_WAIT_MS, TOOLS

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args, **kwargs):
        return False

MODEL = "openai/gpt-6.1-terra"
REASONING_EFFORT = "low"      # none / low / medium / high: higher is slower but more careful
REASONING_SUMMARY = "auto"    # ask for a readable summary of the thinking (shown in the pop-up)
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
REQUEST_TIMEOUT = 90

KEEP_SCREENSHOTS = 3          # older screenshots are dropped from the history to save tokens
SETTLE_SECONDS = 0.5          # let the screen update after actions before the next screenshot
MAX_STEPS_PER_MESSAGE = 60    # pause and check in after this many model turns without a user message
MAX_API_FAILURES = 3

# OPENROUTER_API_KEY from a .env file in the project folder; a real
# environment variable wins. With no key we send no Authorization header
# (in Claude Code cloud a proxy adds it).
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
API_KEY = os.environ.get("OPENROUTER_API_KEY")


def call_openrouter(messages, on_delta=None, cancel=None):
    """Stream one answer from the model. on_delta(kind, text) gets each piece
    of thinking ("reasoning") and reply ("text") as it arrives. Setting the
    `cancel` Event stops reading. Returns {"content": str, "tool_calls": [...]}."""
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    response = requests.post(
        OPENROUTER_URL,
        headers=headers,
        json={
            "model": MODEL,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "reasoning": {"effort": REASONING_EFFORT, "summary": REASONING_SUMMARY},
            "stream": True,
        },
        timeout=REQUEST_TIMEOUT,
        stream=True,
    )
    with response:
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")
        content = []
        calls = {}  # index -> {"id", "type", "function": {"name", "arguments"}}
        for raw in response.iter_lines():
            if cancel is not None and cancel.is_set():
                break
            line = raw.decode("utf-8", errors="replace")
            if not line.startswith("data: "):
                continue  # blank lines and ": OPENROUTER PROCESSING" keep-alives
            if line == "data: [DONE]":
                break
            event = json.loads(line[6:])
            if "error" in event:
                raise RuntimeError(str(event["error"])[:500])
            for choice in event.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("reasoning") and on_delta:
                    on_delta("reasoning", delta["reasoning"])
                if delta.get("content"):
                    content.append(delta["content"])
                    if on_delta:
                        on_delta("text", delta["content"])
                for piece in delta.get("tool_calls") or []:
                    call = calls.setdefault(piece.get("index", 0), {
                        "id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                    if piece.get("id"):
                        call["id"] = piece["id"]
                    fn = piece.get("function") or {}
                    call["function"]["name"] += fn.get("name") or ""
                    call["function"]["arguments"] += fn.get("arguments") or ""
    return {"content": "".join(content), "tool_calls": [calls[i] for i in sorted(calls)]}


class Agent:
    def __init__(self, computer, capture, call_model=call_openrouter, log=print):
        self.computer = computer
        self.capture = capture
        self.call_model = call_model
        self.log = log

        self.inbox = queue.Queue()          # user messages not yet shown to the model
        self.manual_pause = threading.Event()   # Shift+P
        self.typing_pause = threading.Event()   # the user is typing a message
        self.voice_pause = threading.Event()    # the user is holding Shift to dictate
        self.stopped = threading.Event()
        self.acting = threading.Event()     # set while the bot is pressing keys (type / keypress)
        self._clear_requested = threading.Event()

        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.busy = False                   # working on a task (vs. waiting for the user)
        self.steps_since_user = 0
        self.state = "idle"                 # idle / thinking / acting / replanning / error
        self._listeners = []

    # --- live events (for the pop-up) ---
    def add_listener(self, callback):
        """callback(kind, data) is called from the agent's threads; keep it quick."""
        self._listeners.append(callback)

    def emit(self, kind, **data):
        for callback in self._listeners:
            try:
                callback(kind, data)
            except Exception:
                pass

    def _set_state(self, state):
        self.state = state
        self.emit("status", state=state)

    # --- called from the UI thread ---
    def send(self, text):
        self.inbox.put(text)

    def clear(self):
        """Forget the conversation (takes effect before the next step)."""
        self._clear_requested.set()

    def stop(self):
        self.stopped.set()

    @property
    def holding(self):
        """The user is typing or talking: hold still until they finish."""
        return self.typing_pause.is_set() or self.voice_pause.is_set()

    @property
    def paused(self):
        return self.manual_pause.is_set() or self.holding

    # --- the loop ---
    def run(self):
        while not self.stopped.is_set():
            try:
                if self._clear_requested.is_set():
                    self._clear_requested.clear()
                    self.messages = self.messages[:1]
                    self.busy = False
                    self._set_state("idle")
                if self.paused or (not self.busy and self.inbox.empty()):
                    time.sleep(0.05)
                    continue
                self.step()
            except Exception as e:  # never let the thread die
                self.log(f"[error] {e}")
                time.sleep(1)

    def _drain_inbox(self):
        texts = []
        while True:
            try:
                texts.append(self.inbox.get_nowait())
            except queue.Empty:
                return texts

    def step(self):
        new_texts = self._drain_inbox()
        if new_texts:
            self.busy = True
            self.steps_since_user = 0

        shot = self.capture()
        content = [{"type": "text", "text": "User: " + t} for t in new_texts]
        info = f"Current screenshot: {shot.width}x{shot.height} pixels."
        if shot.cursor:
            info += f" Mouse cursor at ({shot.cursor[0]}, {shot.cursor[1]})."
        else:
            info += " Mouse cursor hidden."
        content.append({"type": "text", "text": info})
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(shot.jpeg).decode()},
        })
        self.messages.append({"role": "user", "content": content})
        self._drop_old_screenshots()

        self._set_state("thinking")
        message = self._ask_model(new_texts)
        if message is None:
            self._set_state("error")
            return
        if message is _STEERED:
            self._set_state("replanning")
            # A new message came in while the model was thinking: throw that
            # answer away and ask again right away with the new message.
            self.messages.pop()
            for t in new_texts + self._drain_inbox():
                self.inbox.put(t)
            self.log("[got your message: re-planning]")
            return

        text = (message.get("content") or "").strip()
        tool_calls = message.get("tool_calls") or []
        stored = {"role": "assistant", "content": message.get("content"), "tool_calls": tool_calls}
        if not tool_calls:
            stored.pop("tool_calls")
        self.messages.append(stored)
        self.emit("done", text=text, tools=len(tool_calls))

        if text:
            self.log(f"AI: {text}")
        if not tool_calls:
            self.busy = False
            self._set_state("idle")
            self.log("[waiting for your next message]")
            return

        self._set_state("acting")

        self._run_tool_calls(tool_calls, shot)
        self.steps_since_user += 1
        if self.steps_since_user >= MAX_STEPS_PER_MESSAGE:
            self.manual_pause.set()
            self.steps_since_user = 0
            self.log(f"[paused after {MAX_STEPS_PER_MESSAGE} steps: press Shift+P to "
                     f"let it keep going, or type a message]")
        time.sleep(SETTLE_SECONDS)

    def _call_interruptibly(self):
        """Call the model in a helper thread so a new user message (or quitting)
        doesn't have to wait for a slow answer. Returns _STEERED if abandoned."""
        result = {}
        snapshot = list(self.messages)
        cancel = threading.Event()
        self.emit("turn")

        def on_delta(kind, text):
            if not cancel.is_set():
                self.emit(kind, text=text)

        def worker():
            try:
                result["message"] = self.call_model(snapshot, on_delta=on_delta, cancel=cancel)
            except Exception as e:
                result["error"] = e

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        while thread.is_alive():
            if self.stopped.is_set() or not self.inbox.empty():
                cancel.set()  # the stream stops in the background and is ignored
                return _STEERED
            thread.join(0.05)
        if "error" in result:
            raise result["error"]
        return result["message"]

    def _ask_model(self, new_texts):
        failures = 0
        while not self.stopped.is_set():
            try:
                return self._call_interruptibly()
            except Exception as e:
                failures += 1
                self.log(f"[API error {failures}/{MAX_API_FAILURES}] {e}")
                if failures >= MAX_API_FAILURES:
                    break
                time.sleep(2 * failures)
        # Give up on this step: drop the screenshot turn and keep the user's
        # text so it's sent again next time.
        self.messages.pop()
        for t in new_texts:
            self.inbox.put(t)
        self.manual_pause.set()
        self.log("[paused: the model didn't answer. Press Shift+P to retry]")
        return None

    def _run_tool_calls(self, tool_calls, shot):
        """Run each call and add one tool message per call (the API requires an
        answer for every tool_call_id, even the ones we skip)."""
        interrupted = None
        for call in tool_calls:
            name = call.get("function", {}).get("name", "")
            raw_args = call.get("function", {}).get("arguments") or "{}"

            if interrupted is None:
                # While the user is typing or talking, hold still rather than
                # give up: if they cancel, carry on; if they send a message,
                # skip the rest.
                while self.holding and not self.manual_pause.is_set() and not self.stopped.is_set():
                    time.sleep(0.05)
                interrupted = self._interrupt_reason()

            if interrupted:
                result = f"Not run: {interrupted}. Look at the new screenshot before acting again."
            else:
                try:
                    args = json.loads(raw_args)
                    self.log(f"  -> {name}({_short_args(args)})")
                    self.emit("tool", name=name, args=args)
                    result = self._run_one(name, args, shot)
                except json.JSONDecodeError:
                    result = "Error: the arguments were not valid JSON."
                except Exception as e:
                    result = f"Error: {e}"
                if result.startswith("Error"):
                    self.log(f"     {result}")

            self.messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result})

    def _interrupt_reason(self):
        if self.stopped.is_set():
            return "the agent was stopped"
        if not self.inbox.empty():
            return "the user sent a new message"
        if self.paused:
            return "the user paused you"
        return None

    def should_stop_action(self):
        """For long actions (typing a long text): stop partway if the user
        sends a message, pauses, or quits."""
        return (self.stopped.is_set() or self.manual_pause.is_set()
                or self.voice_pause.is_set() or not self.inbox.empty())

    def _run_one(self, name, args, shot):
        if name == "wait":
            ms = max(0, min(int(args.get("ms", 0)), MAX_WAIT_MS))
            end = time.time() + ms / 1000
            while time.time() < end:  # stays responsive to Shift+P and new messages
                if self.paused or self.stopped.is_set() or not self.inbox.empty():
                    return f"Waited {ms - int((end - time.time()) * 1000)} ms (interrupted)."
                time.sleep(0.05)
            return f"Waited {ms} ms."
        # Only keyboard tools send keys; while they run, keys that land in the
        # terminal are the bot's, not the user's.
        sends_keys = name in ("type", "keypress")
        if sends_keys:
            self.acting.set()
        try:
            if hasattr(self.computer, "should_stop"):
                self.computer.should_stop = self.should_stop_action
            return self.computer.run(name, args, shot)
        finally:
            if sends_keys:
                time.sleep(0.05)  # let the last keys arrive before we listen again
                self.acting.clear()

    def _drop_old_screenshots(self):
        """Replace all but the newest KEEP_SCREENSHOTS images with a note."""
        seen = 0
        for message in reversed(self.messages):
            if message["role"] != "user" or not isinstance(message["content"], list):
                continue
            has_image = any(part.get("type") == "image_url" for part in message["content"])
            if not has_image:
                continue
            seen += 1
            if seen > KEEP_SCREENSHOTS:
                message["content"] = [
                    part if part.get("type") != "image_url"
                    else {"type": "text", "text": "(older screenshot removed)"}
                    for part in message["content"]
                ]


_STEERED = object()  # _ask_model's answer when a new user message cut it short


def _short_args(args):
    text = ", ".join(f"{k}={v!r}" for k, v in args.items() if v is not None)
    return text if len(text) <= 120 else text[:117] + "..."
