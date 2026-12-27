"""The agent loop: screenshot -> model -> tool calls -> results -> screenshot ...

Runs in a background thread. The terminal (main.py) talks to it through
send(), clear(), manual_pause and hold()/release(). Everything it has to say
goes out as events to whoever called add_listener() (the terminal and the
pop-up):

  ("turn", {})                    the model starts a new answer
  ("reasoning", {"text": delta})  a piece of its thinking summary
  ("text", {"text": delta})       a piece of its reply
  ("tool", {"name", "args"})      it is about to run a tool
  ("done", {"text", "tools"})     the answer is complete (tools = number of tool calls)
  ("status", {"state"})           idle / thinking / acting / replanning / error
  ("notice", {"text"})            a one-line message for the user, e.g. an error
"""

import base64
import re
import json
import queue
import threading
import time

import requests

from .apikey import OpenRouterError
from . import config   # its CHAT_MODEL and CHAT_PROVIDER can change while running (/model)
from .config import OPENROUTER_URL, SUMMARY_MODEL, auth_headers
from .prompt import SYSTEM_PROMPT
from .tools import ACTIONS_TOOL, MAX_WAIT_MS, TOOLS

REASONING_EFFORT = "minimal"  # none / minimal / low / medium / high: higher is slower but more
                              # careful. Terra thinks for only ~15 tokens per step even on
                              # "medium", so "minimal" costs almost no time.
REASONING_SUMMARY = "auto"    # readable summary of the thinking for the pop-up (unused with "none")
REQUEST_TIMEOUT = 90
MAX_OUTPUT_TOKENS = 4000      # a step is ~200 tokens. Without a cap OpenRouter reserves the cost of
                              # the model's 128k-token maximum (~$1.28 on the fast tier) for every
                              # request in flight, and a few at once exhaust a small balance (402)
STREAM_TOOLS = True           # run each step as soon as it has streamed in, while the model
                              # is still writing the rest (False: wait for the whole answer)

KEEP_SCREENSHOTS = 1          # only the newest screenshot is sent; older steps keep their
                              # text (your messages, mouse position, replies, tool results)
KEEP_FULL_STEPS = 6           # the newest steps keep every detail; older ones are summarized
COMPACT_BATCH = 10            # summarize this many steps at a time, so the start of the history
                              # stays the same between requests (helps prompt caching)
COMPACT_TEXT_CHARS = 300      # how much of each old reply / tool result the summarizer reads
SUMMARY_PROMPT = (
    "You compress the earlier history of a session where an AI operates a Windows PC for a "
    "user. The user's newest request is kept separately, so this is only about what came "
    "before it. Write a very short summary: at most 3 short sentences, under 60 words. Say "
    "what the user asked for and whether each request was finished, and any detail needed "
    "later (file names, paths, values, the user's preferences). Say clearly that finished "
    "requests are done. Don't describe anything as still to do: the user has moved on. "
    "Plain text, no lists."
)
SUMMARY_MARK = "(Summary of earlier requests, all handled before the latest one)"
MAX_TASK_LOG_LINES = 60       # the current task's shortened log keeps this many newest lines
SETTLE_SECONDS = 0.5          # after actions, wait at most this long for the screen to stop
                              # changing before the next screenshot
SETTLE_MIN_SECONDS = 0.15     # ...and at least this long, so a slow app has a moment to react
SETTLE_POLL = 0.05            # how often to look while waiting
SETTLE_TOLERANCE = 1.0        # average change per thumbnail pixel (0-255) that still counts as still
VERIFY_DONE = True            # when the model sets done, look at one more screenshot before
                              # going idle, so a step that silently did nothing gets caught
MAX_STEPS_PER_MESSAGE = 60    # pause and check in after this many model turns without a user message
MAX_API_FAILURES = 3
REPEAT_LIMIT = 3              # warn the model after this many turns in a row with the same actions
REPEAT_PIXELS = 15            # clicks this close together count as the same action

# One connection pool for every request, so each step reuses the open
# connection to OpenRouter instead of opening a new secure connection first.
_http = requests.Session()


_json = json.JSONDecoder()


def parse_steps(arguments, pos=None):
    """Steps of an `actions` call that have fully streamed in. `arguments` is
    the call's JSON so far, e.g. '{"steps":[{"tool":"click",...},{"too';
    start at `pos` (None: the beginning). Returns (new steps, where to carry
    on next time). A step is only returned once its closing brace is in."""
    if pos is None:
        start = arguments.find("[")
        if start < 0:
            return [], None
        pos = start + 1
    steps = []
    while True:
        while pos < len(arguments) and arguments[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(arguments) or arguments[pos] != "{":
            return steps, pos
        try:
            step, end = _json.raw_decode(arguments, pos)
        except ValueError:
            return steps, pos   # this step hasn't fully arrived yet
        steps.append(step)
        pos = end


def call_openrouter(messages, on_delta=None, cancel=None, on_tool_update=None):
    """Stream one answer from the model. on_delta(kind, text) gets each piece
    of thinking ("reasoning") and reply ("text") as it arrives.
    on_tool_update(calls, finished) is called whenever a tool call grows
    (calls: index -> call so far), and once more with finished=True when the
    stream has ended, so tool calls can start running before the answer is
    complete. Setting the `cancel` Event stops reading.
    Returns {"content": str, "tool_calls": [...]}."""
    response = _http.post(
        OPENROUTER_URL + "/chat/completions",
        headers=auth_headers(),
        json={
            "model": config.CHAT_MODEL,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": MAX_OUTPUT_TOKENS,
            "reasoning": ({"effort": "none"} if REASONING_EFFORT == "none"
                          else {"effort": REASONING_EFFORT, "summary": REASONING_SUMMARY}),
            "provider": config.CHAT_PROVIDER,
            "stream": True,
        },
        timeout=REQUEST_TIMEOUT,
        stream=True,
    )
    with response:
        if response.status_code >= 400:
            raise OpenRouterError(response.status_code, response.text[:500])
        content = []
        calls = {}  # index -> {"id", "type", "function": {"name", "arguments"}}
        for raw in response.iter_lines():
            if cancel is not None and cancel.is_set():
                return {"content": "".join(content), "tool_calls": [calls[i] for i in sorted(calls)]}
            line = raw.decode("utf-8", errors="replace")
            if not line.startswith("data: "):
                continue  # blank lines and ": OPENROUTER PROCESSING" keep-alives
            if line == "data: [DONE]":
                break
            event = json.loads(line[6:])
            if "error" in event:
                error = event["error"]
                code = error.get("code") if isinstance(error, dict) else None
                if code in (401, 402):
                    raise OpenRouterError(code, str(error.get("message", ""))[:500])
                raise RuntimeError(str(error)[:500])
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
                if delta.get("tool_calls") and on_tool_update:
                    on_tool_update(calls, False)
        if on_tool_update:
            on_tool_update(calls, True)
    return {"content": "".join(content), "tool_calls": [calls[i] for i in sorted(calls)]}


def summarize_openrouter(history):
    """A very short summary of `history` (plain text) from SUMMARY_MODEL."""
    response = _http.post(
        OPENROUTER_URL + "/chat/completions",
        headers=auth_headers(),
        json={
            "model": SUMMARY_MODEL,
            "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                         {"role": "user", "content": history}],
            "max_tokens": 200,
        },
        timeout=REQUEST_TIMEOUT,
    )
    if response.status_code >= 400:
        raise OpenRouterError(response.status_code, response.text[:300])
    text = (response.json()["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise RuntimeError("empty summary")
    return text


class Agent:
    def __init__(self, computer, capture, call_model=call_openrouter,
                 summarize=summarize_openrouter, screen_signature=None):
        self.computer = computer
        self.capture = capture
        # screen_signature() -> bytes, a tiny thumbnail used to see when the
        # screen has settled after actions. None: always wait SETTLE_SECONDS.
        self.screen_signature = screen_signature
        self.call_model = call_model
        self.summarize = summarize

        self.inbox = queue.Queue()          # user messages not yet shown to the model
        self.manual_pause = threading.Event()   # Shift+P
        self.holds = set()                  # why the user wants it to hold still: "typing", "voice"
        self.stopped = threading.Event()
        self.acting = threading.Event()     # set while the bot is pressing keys (type / keypress)
        self._clear_requested = threading.Event()
        self._released_note = ""            # told to the model on its next step

        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        self._compacted_upto = 1            # messages before this index are already compacted
        self._summary_job = None            # the summary being written in the background
        self._generation = 0                # bumped on /clear, so a late summary is ignored
        self.busy = False                   # working on a task (vs. waiting for the user)
        self.steps_since_user = 0
        self._last_actions = None           # the previous turn's actions, to spot a loop
        self._repeats = 0                   # turns in a row with those same actions
        self._repeat_note = ""              # told to the model on its next step
        self._check_note = ""               # asks the model to confirm the task is done
        self._nudged = False                # already told it to act instead of narrating
        self._checking = False              # this turn is the look that confirms done
        self.state = "idle"                 # idle / thinking / acting / replanning / error
        self._listeners = []

    # --- events (for the terminal and the pop-up) ---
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

    def notice(self, text):
        self.emit("notice", text=text)

    # --- called from the UI thread ---
    def send(self, text):
        self.inbox.put(text)

    def clear(self):
        """Forget the conversation (takes effect before the next step)."""
        self._clear_requested.set()

    def stop(self):
        self.stopped.set()

    def hold(self, reason):
        """The user is typing or talking: hold still until release(reason)."""
        self.holds.add(reason)

    def release(self, reason):
        self.holds.discard(reason)

    @property
    def paused(self):
        return self.manual_pause.is_set() or bool(self.holds)

    def interruption(self):
        """Why the current step should stop, or None to carry on."""
        if self.stopped.is_set():
            return "the agent was stopped"
        if not self.inbox.empty():
            return "the user sent a new message"
        if self.paused:
            return "the user paused you"
        return None

    # --- keys and buttons held with the hold tool ---
    def held(self):
        return list(getattr(self.computer, "held", {}))

    def release_held(self, why):
        """Let go of everything the bot is holding, so nothing stays stuck down
        while the user has control."""
        release_all = getattr(self.computer, "release_all", None)
        released = release_all() if release_all else []
        if released:
            self.notice(f"[released {', '.join(released)}: {why}]")
            self._released_note = f" Released automatically ({why}): {', '.join(released)}."

    # --- the loop ---
    def run(self):
        try:
            self._run()
        finally:
            self.release_held("the agent stopped")

    def _run(self):
        while not self.stopped.is_set():
            try:
                if self._clear_requested.is_set():
                    self._clear_requested.clear()
                    self.messages = self.messages[:1]
                    self._compacted_upto = 1
                    self._summary_job = None
                    self._last_actions, self._repeats, self._repeat_note = None, 0, ""
                    self._check_note, self._nudged, self._checking = "", False, False
                    self._generation += 1
                    self.busy = False
                    self.release_held("the conversation was cleared")
                    self._set_state("idle")
                if self.paused and self.held():
                    self.release_held("the user took over")
                if self.paused or (not self.busy and self.inbox.empty()):
                    time.sleep(0.05)
                    continue
                self.step()
            except Exception as e:  # never let the thread die
                self.notice(f"[error] {e}")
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
            self._last_actions, self._repeats = None, 0
            self._nudged = self._checking = False
        # Show "thinking" right away, not after the screenshot, so the pop-up
        # never says idle while a step is starting.
        self._set_state("thinking")
        self._prepare_history()

        shot = self.capture()
        content = [{"type": "text", "text": "User: " + t} for t in new_texts]
        info = f"Current screenshot: {shot.width}x{shot.height} pixels."
        if shot.cursor:
            info += f" Mouse cursor at ({shot.cursor[0]}, {shot.cursor[1]})."
        else:
            info += " Mouse cursor hidden."
        held = self.held()
        if held:
            info += f" You are holding: {', '.join(held)}."
        info += self._released_note + self._repeat_note + self._check_note
        self._released_note = self._repeat_note = self._check_note = ""
        content.append({"type": "text", "text": info})
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(shot.jpeg).decode()},
        })
        self.messages.append({"role": "user", "content": content})
        self._drop_old_screenshots()

        message = self._ask_model(new_texts, shot)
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
            return

        text = (message.get("content") or "").strip()
        tool_calls = message.get("tool_calls") or []
        results = message.get("results")  # set when the calls already ran while streaming
        stored = {"role": "assistant", "content": message.get("content"), "tool_calls": tool_calls}
        if not tool_calls:
            stored.pop("tool_calls")
        self.messages.append(stored)
        self.emit("done", text=text, tools=len(tool_calls))
        if not tool_calls and self.steps_since_user > 0 and not self._nudged and _promises_action(text):
            # Mid-task it said what it will do but didn't call actions: that
            # would end the task with nothing done. Ask it to act, once.
            self._nudged = True
            self._check_note = (" You said what you'd do next but made no actions call, so "
                                "nothing happened. If the task isn't finished, call actions now.")
            return
        if not tool_calls:
            self.busy = False
            self.release_held("the task is done")
            self._released_note = ""
            self._set_state("idle")
            return

        self._set_state("acting")

        if results is None:
            state = self._run_tool_calls(tool_calls, shot)
            done = None if state["interrupted"] or state["failed"] else _call_done(tool_calls)
        else:
            self.messages.extend(results)
            done = message.get("done")
        self._check_repeats(tool_calls)
        checking, self._checking = self._checking, False
        if done and VERIFY_DONE and not checking and self.interruption() is None:
            # Every step "worked", but a key can land before a window opens or
            # a click can miss. Take one more look before going idle.
            self._check_note = (f" You said these steps finish the task (\"{shorten(done, 200)}\"). "
                                "Check this screenshot. If the task really is done, reply with a "
                                "one-line summary and no actions call. If not, carry on.")
            self._checking = True
            done = None
        if done and self.interruption() is None:
            # The model said these steps finish the task and they all worked:
            # end now instead of spending another turn looking at the result.
            self.messages.append({"role": "assistant", "content": done})
            self.emit("done", text=done, tools=0)
            self.busy = False
            self.release_held("the task is done")
            self._released_note = ""
            self._set_state("idle")
            return
        acted_at = time.time()
        self.steps_since_user += 1
        if self.steps_since_user >= MAX_STEPS_PER_MESSAGE:
            self.manual_pause.set()
            self.steps_since_user = 0
            self.notice(f"[paused after {MAX_STEPS_PER_MESSAGE} steps: press Shift+P to "
                        f"let it keep going, or type a message]")
        # While the screen settles, get the history ready, so the next step
        # only has to take the screenshot and send it.
        self._prepare_history()
        self._wait_for_screen(acted_at)

    def _wait_for_screen(self, acted_at):
        """Wait until the screen has stopped changing after the actions (two
        thumbnails in a row match), but at least SETTLE_MIN_SECONDS and at
        most SETTLE_SECONDS after `acted_at`."""
        latest = acted_at + SETTLE_SECONDS
        if self.screen_signature is None:
            time.sleep(max(0.0, latest - time.time()))
            return
        previous = None
        while time.time() < latest:
            try:
                current = self.screen_signature()
            except Exception:
                time.sleep(max(0.0, latest - time.time()))
                return
            if (previous is not None and time.time() >= acted_at + SETTLE_MIN_SECONDS
                    and _same_screen(previous, current)):
                return
            previous = current
            time.sleep(SETTLE_POLL)

    def _prepare_history(self):
        """Work for the next request that doesn't need the new screenshot: put
        in a finished summary of old steps and start the next one if due. The
        summary is written in the background, so no step waits for it."""
        self._apply_summary()
        self._start_summary()

    def _call_interruptibly(self, shot):
        """Call the model in a helper thread so a new user message (or quitting)
        doesn't have to wait for a slow answer. Returns _STEERED if abandoned.

        With STREAM_TOOLS, each step of an `actions` call runs here as soon as
        it has streamed in, while the model is still writing the next one. The
        answer then carries "results" (one tool message per call), and its
        "tool_calls" hold only the steps that were handed over. Once a step has
        run, the answer is never abandoned or retried: that would lose or
        repeat it."""
        result = {}
        snapshot = list(self.messages)
        cancel = threading.Event()
        pending = queue.Queue()   # (call index, call, step) for steps that have streamed in
        progress = {}             # call index -> where parse_steps carries on
        ran = {}                  # call index -> {"call", "steps", "lines"} for steps handed over
        state = {"interrupted": None, "failed": None}
        self.emit("turn")

        def on_delta(kind, text):
            if not cancel.is_set():
                self.emit(kind, text=text)

        def on_tool_update(calls, finished):
            # In the helper thread: queue every step that has fully arrived.
            if cancel.is_set():
                return
            for index in sorted(calls):
                call = calls[index]
                if not call["id"] or call["function"]["name"] != ACTIONS_TOOL:
                    continue
                steps, progress[index] = parse_steps(call["function"]["arguments"], progress.get(index))
                for step in steps:
                    pending.put((index, call, step))

        extra = {"on_tool_update": on_tool_update} if STREAM_TOOLS else {}

        def worker():
            try:
                result["message"] = self.call_model(snapshot, on_delta=on_delta, cancel=cancel, **extra)
            except Exception as e:
                result["error"] = e

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        while thread.is_alive() or not pending.empty():
            if not ran and (self.stopped.is_set() or not self.inbox.empty()):
                cancel.set()  # the stream stops in the background and is ignored
                return _STEERED
            if cancel.is_set() and pending.empty():
                break         # stopped after an interruption or failure: don't wait for the stream
            try:
                index, call, step = pending.get(timeout=0.05)
            except queue.Empty:
                continue
            if not ran:
                self._set_state("acting")
            entry = ran.setdefault(index, {"call": call, "steps": [], "lines": []})
            entry["steps"].append(step)
            entry["lines"].append(f"{len(entry['steps'])}. {self._run_step(step, shot, state)}")
            if state["interrupted"] or state["failed"]:
                cancel.set()  # the rest of this answer would go wrong: stop reading it

        if ran:
            if "error" in result:
                self.notice(f"[the answer was cut off after some steps ran: {result['error']}]")
            # `done` only counts when the whole answer arrived and every step worked.
            complete = "error" not in result and not cancel.is_set()
            calls, results, done = [], [], None
            for index in sorted(ran):
                entry = ran[index]
                call_id = entry["call"]["id"]
                done = _call_done([entry["call"]]) if complete else None
                # Store only the steps that were handed over, as valid JSON, even
                # if the stream stopped partway through this call.
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": ACTIONS_TOOL,
                    "arguments": json.dumps({"steps": entry["steps"], "done": done})}})
                results.append({"role": "tool", "tool_call_id": call_id,
                                "content": "\n".join(entry["lines"])})
            message = result.get("message") or {}
            return {"content": message.get("content"), "tool_calls": calls, "results": results,
                    "done": done}
        if "error" in result:
            raise result["error"]
        return result["message"]

    def _ask_model(self, new_texts, shot):
        failures = 0
        while not self.stopped.is_set():
            try:
                return self._call_interruptibly(shot)
            except OpenRouterError as e:
                if e.status in (401, 402):   # retrying won't help: the user has to fix it
                    self._pause_on_api_error(new_texts, f"[{e}]")
                    return None
                failures += 1
                self.notice(f"[API error {failures}/{MAX_API_FAILURES}] {e}")
                if failures >= MAX_API_FAILURES:
                    break
                time.sleep(2 * failures)
            except Exception as e:
                failures += 1
                self.notice(f"[API error {failures}/{MAX_API_FAILURES}] {e}")
                if failures >= MAX_API_FAILURES:
                    break
                time.sleep(2 * failures)
        self._pause_on_api_error(new_texts)
        return None

    def _pause_on_api_error(self, new_texts, reason=None):
        """Give up on this step: drop the screenshot turn and keep the user's
        text so it's sent again next time, then pause."""
        self.messages.pop()
        for t in new_texts:
            self.inbox.put(t)
        self.manual_pause.set()
        if reason:
            self.notice(reason)
            self.notice("[paused: fix that, then press Shift+P to retry]")
        else:
            self.notice("[paused: the model didn't answer. Press Shift+P to retry]")

    def _run_tool_calls(self, tool_calls, shot):
        """Run each call's steps and add one tool message per call (the API
        requires an answer for every tool_call_id, even the ones we skip).
        Returns the shared state: whether a step was interrupted or failed."""
        state = {"interrupted": None, "failed": None}
        for call in tool_calls:
            steps = _call_steps(call)
            if steps is None:
                lines = [f"Error: expected an {ACTIONS_TOOL} call with a list of steps."]
            else:
                lines = [f"{n}. {self._run_step(step, shot, state)}" for n, step in enumerate(steps, 1)]
            self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                  "content": "\n".join(lines) or "No steps were given."})
        return state

    def _run_step(self, step, shot, state):
        """Run one step and return "tool: result" for the model. `state` is
        shared by the steps of one answer: once one is interrupted or fails
        ("interrupted" / "failed"), the ones after it are skipped."""
        step = step if isinstance(step, dict) else {}
        name = str(step.get("tool", ""))
        args = {k: v for k, v in step.items() if k != "tool"}

        if state["interrupted"] is None:
            # While the user is typing or talking, hold still rather than
            # give up: if they cancel, carry on; if they send a message,
            # skip the rest.
            while self.holds and not self.manual_pause.is_set() and not self.stopped.is_set():
                time.sleep(0.05)
            state["interrupted"] = self.interruption()

        if state["interrupted"]:
            result = f"Not run: {state['interrupted']}. Look at the new screenshot before acting again."
        elif state["failed"]:
            result = (f"Not run: an earlier step failed ({state['failed']}). "
                      "Look at the new screenshot and plan again.")
        else:
            try:
                self.emit("tool", name=name, args=args)
                result = self._run_one(name, args, shot)
            except Exception as e:
                result = f"Error: {e}"
            if result.startswith("Error"):
                self.notice(f"     {result}")
                state["failed"] = name
        return f"{name}: {result}"

    def _run_one(self, name, args, shot):
        if name == "wait":
            ms = max(0, min(int(args.get("ms", 0)), MAX_WAIT_MS))
            end = time.time() + ms / 1000
            while time.time() < end:  # stays responsive to Shift+P and new messages
                if self.interruption():
                    return f"Waited {ms - int((end - time.time()) * 1000)} ms (interrupted)."
                time.sleep(0.05)
            return f"Waited {ms} ms."
        # Only keyboard tools send keys; while they run, keys that land in the
        # terminal are the bot's, not the user's.
        sends_keys = name in ("type", "keypress", "hold", "release")
        if sends_keys:
            self.acting.set()
        try:
            self.computer.should_stop = lambda: self.interruption() is not None  # long `type` stops partway
            return self.computer.run(name, args, shot)
        finally:
            if sends_keys:
                time.sleep(0.05)  # let the last keys arrive before we listen again
                self.acting.clear()

    def _check_repeats(self, tool_calls):
        """If the model sends the same actions REPEAT_LIMIT turns in a row,
        they aren't working: say so on its next step."""
        actions = _actions(tool_calls)
        if self._last_actions is not None and _same_actions(actions, self._last_actions):
            self._repeats += 1
        else:
            self._repeats = 1
        self._last_actions = actions
        if self._repeats >= REPEAT_LIMIT:
            what = ", ".join(f"{name}({', '.join(f'{k}={v!r}' for k, v in args.items() if v is not None)})"
                             for name, args in actions)
            self._repeat_note = (
                f" WARNING: you have sent the same action ({what}) {self._repeats} turns in a "
                f"row and it isn't working. Do not send it again. Do something different. To "
                f"enter text in a field, use ONE type call with its x, y, the text and submit=true.")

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

    def _start_summary(self):
        """Once there are more than KEEP_FULL_STEPS + COMPACT_BATCH steps, start
        writing a very short summary of everything older than the newest
        KEEP_FULL_STEPS (including the last summary) in a background thread.
        _apply_summary() puts it in once it's ready."""
        if self._summary_job is not None:
            return
        start = self._compacted_upto
        turns = [i for i in range(start, len(self.messages))
                 if self.messages[i]["role"] == "user"]
        if len(turns) <= KEEP_FULL_STEPS + COMPACT_BATCH:
            return
        end = turns[-KEEP_FULL_STEPS]  # a step boundary: tool calls stay with their results
        # The current task (the user's latest message onward) is never
        # summarized: only what came before it is.
        split = min(end, self._latest_request())
        job = {"start": start, "end": end, "split": split, "generation": self._generation}
        old = self.messages[1:split]
        if not old or (len(old) == 1 and _is_summary(old[0])):
            job["summary"] = None   # nothing new to summarize; just shorten the current task
            job["thread"] = threading.Thread(target=lambda: None)
            job["thread"].start()
            self._summary_job = job
            return
        log = "\n".join(m["content"] for m in compact(old))

        def work():
            try:
                job["summary"] = self.summarize(log)
            except Exception as e:
                job["error"] = e

        job["thread"] = threading.Thread(target=work, daemon=True)
        job["thread"].start()
        self._summary_job = job

    def _latest_request(self):
        """Index of the user's newest message (len(messages) if there is none)."""
        for i in range(len(self.messages) - 1, 0, -1):
            if _is_request(self.messages[i]):
                return i
        return len(self.messages)

    def _apply_summary(self):
        """Swap the old steps for the finished summary, followed by the
        current task shortened to a log that keeps the user's words exactly.
        Messages are only added at the end while the summary is written, so
        its indexes still hold. If the summary failed, the old steps are
        shortened to a log instead."""
        job = self._summary_job
        if job is None or job["thread"].is_alive():
            return
        self._summary_job = None
        if job["generation"] != self._generation:
            return  # the conversation was cleared meanwhile
        start, end, split = job["start"], job["end"], job["split"]
        if "error" in job:
            self.notice(f"[couldn't summarize old steps ({job['error']}); shortening them instead]")
            compacted = compact(self.messages[start:end], max_log_lines=MAX_TASK_LOG_LINES)
            self.messages[start:end] = compacted
            self._compacted_upto = start + len(compacted)
            return
        if job["summary"] is None:
            head = self.messages[1:split]   # the existing summary, if any
        else:
            head = [{"role": "user",
                     "content": SUMMARY_MARK + " " + job["summary"]}]
        task = compact(self.messages[split:end], max_log_lines=MAX_TASK_LOG_LINES)
        self.messages[1:end] = head + task
        self._compacted_upto = 1 + len(head) + len(task)


def _call_steps(call):
    """The list of steps in an `actions` call, or None if it isn't one."""
    fn = call.get("function", {})
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        return None
    if fn.get("name") != ACTIONS_TOOL or not isinstance(args, dict) or not isinstance(args.get("steps"), list):
        return None
    return args["steps"]


def _call_done(tool_calls):
    """The last call's `done` summary, or None."""
    if not tool_calls:
        return None
    try:
        args = json.loads(tool_calls[-1].get("function", {}).get("arguments") or "{}")
    except json.JSONDecodeError:
        return None
    done = args.get("done") if isinstance(args, dict) else None
    return done.strip() if isinstance(done, str) and done.strip() else None


_PROMISE = re.compile(r"^(i'll|i will|i'm going to|i am going to|let me|let's|now i|next,? i|going to)\b")


def _promises_action(text):
    """True when a reply says what it's about to do ("I'll open...") rather
    than reporting a result or asking something."""
    text = text.strip().lower().replace("\u2019", "'")
    return bool(text) and not text.endswith("?") and bool(_PROMISE.match(text))


def _same_screen(a, b):
    """True when two screen thumbnails are the same, give or take a blinking
    text cursor or a little noise."""
    if len(a) != len(b) or not a:
        return False
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a) <= SETTLE_TOLERANCE


def _actions(tool_calls):
    """[(name, args)] for a turn's steps, with repeats in a row collapsed into one."""
    out = []
    for call in tool_calls:
        for step in _call_steps(call) or []:
            if not isinstance(step, dict):
                continue
            action = (str(step.get("tool", "")), {k: v for k, v in step.items() if k != "tool"})
            if not out or not _same_action(out[-1], action):
                out.append(action)
    return out


def _same_action(a, b):
    """Same tool and arguments, counting numbers within REPEAT_PIXELS as equal."""
    (name_a, args_a), (name_b, args_b) = a, b
    if name_a != name_b or set(args_a) != set(args_b):
        return False
    for key, va in args_a.items():
        vb = args_b[key]
        numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (va, vb))
        if not (abs(va - vb) <= REPEAT_PIXELS if numbers else va == vb):
            return False
    return True


def _same_actions(a, b):
    return len(a) == len(b) and all(_same_action(x, y) for x, y in zip(a, b))


def shorten(text, limit=COMPACT_TEXT_CHARS):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _is_summary(message):
    content = message.get("content")
    return message["role"] == "user" and isinstance(content, str) and content.startswith(SUMMARY_MARK)


def _is_request(message):
    """A message holding something the user said (not just a screenshot or a summary)."""
    if message["role"] != "user":
        return False
    content = message.get("content")
    if isinstance(content, list):
        return any(part.get("type") == "text" and part["text"].startswith("User: ")
                   for part in content)
    return isinstance(content, str) and content.startswith("User: ")


def compact(messages, max_log_lines=None):
    """Turn full steps into: the user's messages, word for word, and between
    them one assistant message with a log of what the bot said and did (only
    its newest max_log_lines lines, if given)."""
    out, log, calls = [], [], {}

    def flush():
        if log:
            lines = log
            if max_log_lines and len(lines) > max_log_lines:
                lines = [f"(... {len(lines) - max_log_lines} earlier lines left out)"] + lines[-max_log_lines:]
            out.append({"role": "assistant",
                        "content": "(earlier steps, shortened)\n" + "\n".join(lines)})
            log.clear()

    for message in messages:
        role, content = message["role"], message.get("content")
        if role == "user":
            if isinstance(content, list):
                texts = [part["text"] for part in content
                         if part.get("type") == "text" and part["text"].startswith("User: ")]
            else:
                texts = [content] if content else []
            if texts:
                flush()
                out.append({"role": "user", "content": "\n".join(texts)})
        elif role == "assistant":
            if content and content.startswith("(earlier steps, shortened)"):
                log.extend(content.split("\n")[1:])  # already short: keep its lines
            elif content and content.strip():
                log.append(shorten(content))
            for call in message.get("tool_calls") or []:
                fn = call.get("function", {})
                calls[call.get("id")] = f"{fn.get('name', '')}({shorten(fn.get('arguments', ''), 100)})"
        elif role == "tool":
            what = calls.pop(message.get("tool_call_id"), "tool")
            log.append(f"  {what} -> {shorten(content, 120)}")
    flush()
    return out


_STEERED = object()  # _ask_model's answer when a new user message cut it short
