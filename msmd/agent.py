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
import uuid

import requests

from .apikey import OpenRouterError
from .config import CHAT_MODEL, CHAT_PROVIDER, OPENROUTER_URL, SUMMARY_MODEL, auth_headers
from . import instant
from .instant import front_window
from .prompt import SYSTEM_PROMPT
from .speech import WAIT_REPLY, Speech, changes_mind, is_risky, is_wait
from .tools import ACTIONS_TOOL, MAX_WAIT_MS, TOOLS

REASONING_EFFORT = "none"     # none / minimal / low / medium / high: higher is slower but more
                              # careful. Even "minimal", which hardly thinks, starts answering
                              # ~0.3 s later than "none" on every step.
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
SETTLE_MIN_SECONDS = 0.08     # ...and at least this long. Short on purpose: if a slow app reacts
                              # later, WATCH_SCREEN notices
SETTLE_POLL = 0.03            # how often to look while waiting
WATCH_SCREEN = True           # keep an eye on the screen while the model answers. If it changed
                              # before the first step ran, ask again with a new screenshot
WATCH_POLL = 0.08             # how often to look while the model answers
MAX_FRESH_LOOKS = 1           # ask again at most this often per step (each costs one more request)
SLOW_SECONDS = 5              # no word from the model after this long (normally under 1 s): the
                              # request is stuck, so send it again (counts as a fresh look)
READ_OUT_SECONDS = 4          # keep reading an answer that isn't needed any more for at most this long
LONG_REPLY_CHARS = 200        # a reply longer than this is a chat answer, not the lead-in to actions
KEYS_LAND_SECONDS = 0.05      # after the bot pressed keys, how long keys in the terminal are its own
WARM_SECONDS = 30             # reopen the connection ahead of time if it's been idle this long
SETTLE_TOLERANCE = 1.0        # average change per thumbnail pixel (0-255) that still counts as still
VERIFY_DONE = True            # when the model sets done, look at one more screenshot before
                              # going idle, so a step that silently did nothing gets caught
MAX_STEPS_PER_MESSAGE = 60    # pause and check in after this many model turns without a user message
MAX_API_FAILURES = 3
BALANCE_RETRIES = 4           # try again this often when OpenRouter says the balance is empty
LOW_BALANCE_SECONDS = 60      # after that happened while you talk, don't drop a request to ask again
                              # with newer words for this long: the new one would be refused
INSTANT_COMMANDS = True       # do things like "scroll down" without asking the model (instant.py)
ACT_WHILE_TALKING = True      # do what's already clear while you're still talking (Agent.hear).
                              # False: only think ahead (next line)
DRAFT_WHILE_TALKING = True    # start on the answer while you're still talking; nothing is done
                              # until you let go of Shift, and only if the words didn't change
DRAFT_MAX_SECONDS = 30        # a draft older than this isn't used
REPEAT_LIMIT = 3              # warn the model after this many turns in a row with the same actions
REPEAT_PIXELS = 15            # clicks this close together count as the same action

# One connection pool for every request, so each step reuses the open
# connection to OpenRouter instead of opening a new secure connection first.
_http = requests.Session()
_last_request = 0.0           # when the connection was last used (time.monotonic())


def warm_connection(force=False):
    """Open the secure connection to OpenRouter in the background, so the next
    request doesn't have to. Cheap and free to call often."""
    global _last_request
    if not force and time.monotonic() - _last_request < WARM_SECONDS:
        return
    _last_request = time.monotonic()

    def work():
        try:
            _http.get(OPENROUTER_URL + "/key", headers=auth_headers(), timeout=10)
        except Exception:
            pass   # the real request will report it

    threading.Thread(target=work, daemon=True).start()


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


def _read_out(lines):
    """Read the rest of an answer nobody needs any more. Hanging up on it is
    worse: OpenRouter then holds back the most it could have cost for several
    seconds, which makes a small balance look empty (402), and the next
    request needs a new connection. Answers are short, so this is quick."""
    end = time.monotonic() + READ_OUT_SECONDS
    for _ in lines:
        if time.monotonic() > end:
            return


def call_openrouter(messages, on_delta=None, cancel=None, on_tool_update=None):
    """Stream one answer from the model. on_delta(kind, text) gets each piece
    of thinking ("reasoning") and reply ("text") as it arrives.
    on_tool_update(calls, finished) is called whenever a tool call grows
    (calls: index -> call so far), and once more with finished=True when the
    stream has ended, so tool calls can start running before the answer is
    complete. Setting the `cancel` Event makes it ignore the rest.
    Returns {"content": str, "tool_calls": [...]}."""
    global _last_request
    _last_request = time.monotonic()
    response = _http.post(
        OPENROUTER_URL + "/chat/completions",
        headers=auth_headers(),
        json={
            "model": CHAT_MODEL,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": MAX_OUTPUT_TOKENS,
            "reasoning": ({"effort": "none"} if REASONING_EFFORT == "none"
                          else {"effort": REASONING_EFFORT, "summary": REASONING_SUMMARY}),
            "provider": CHAT_PROVIDER,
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
        lines = response.iter_lines()
        for raw in lines:
            if cancel is not None and cancel.is_set():
                _read_out(lines)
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


class _Answer:
    """One request to the model, streaming in the background from the moment
    it's made. Until go_live() nothing it says is shown (steps never run by
    themselves: they wait in `pending` for the agent)."""

    def __init__(self, agent, messages):
        self.agent = agent
        self.messages = messages
        self.result = {}                  # "message" or "error" once it's over
        self.cancel = threading.Event()
        self.pending = queue.Queue()      # (call index, call, step) for steps that have streamed
                                          # in, then None when the answer is over
        self.heard = threading.Event()    # the answer has started
        if REASONING_EFFORT not in ("none", "minimal"):
            self.heard.set()              # it may think for a while before it says anything
        self.keep = threading.Event()     # too late to throw it away and ask again
        self.asked_at = time.monotonic()
        self._progress = {}               # call index -> where parse_steps carries on
        self._said = 0
        self._unshown = []                # what it said before go_live(); None afterwards
        self._lock = threading.Lock()
        threading.Thread(target=self._work, daemon=True).start()

    def go_live(self):
        """Show what it has said so far, and everything from now on."""
        with self._lock:
            unshown, self._unshown = self._unshown or [], None
            for kind, text in unshown:
                self.agent.emit(kind, text=text)

    def _on_delta(self, kind, text):
        self.heard.set()
        if self.cancel.is_set():
            return
        with self._lock:
            if self._unshown is not None:
                self._unshown.append((kind, text))
            else:
                self.agent.emit(kind, text=text)
        if kind == "text":
            self._said += len(text)
            if self._said > LONG_REPLY_CHARS:
                self.keep.set()   # it's chatting: don't start the reply over

    def _on_tool_update(self, calls, finished):
        self.heard.set()
        if self.cancel.is_set():
            return
        for index in sorted(calls):   # queue every step that has fully arrived
            call = calls[index]
            if not call["id"] or call["function"]["name"] != ACTIONS_TOOL:
                continue
            steps, self._progress[index] = parse_steps(call["function"]["arguments"],
                                                       self._progress.get(index))
            for step in steps:
                self.pending.put((index, call, step))

    def _work(self):
        extra = {"on_tool_update": self._on_tool_update} if STREAM_TOOLS else {}
        try:
            self.result["message"] = self.agent.call_model(
                self.messages, on_delta=self._on_delta, cancel=self.cancel, **extra)
        except Exception as e:
            self.result["error"] = e
        self.pending.put(None)


class Agent:
    def __init__(self, computer, capture, call_model=call_openrouter,
                 summarize=summarize_openrouter, screen_signature=None, warm_up=None):
        self.computer = computer
        self.capture = capture
        # screen_signature() -> bytes, a tiny thumbnail used to see when the
        # screen has settled after actions. None: always wait SETTLE_SECONDS.
        self.screen_signature = screen_signature
        # Whether to look for changes while the model answers. main.py turns it
        # off when the pop-up shows in screenshots: that changes all the time.
        self.watch_screen = WATCH_SCREEN
        self.terminal = None   # handle of the window MSMD runs in (set by main.py)
        self.warm_up = warm_up or (lambda **k: None)   # see warm_connection()
        self.call_model = call_model
        self.summarize = summarize

        self.inbox = queue.Queue()          # user messages not yet shown to the model
        self.manual_pause = threading.Event()   # Shift+P
        self.holds = set()                  # why the user wants it to hold still: "typing", "voice"
        self.stopped = threading.Event()
        self.acting = threading.Event()     # set while the bot is pressing keys (type / keypress)
        self._clear_requested = threading.Event()
        self._draft = None                  # see draft()
        self._draft_lock = threading.Lock()
        self._speech = None                 # the dictation going on, see hear()
        self._speech_lock = threading.Lock()
        self._live = None                   # the dictation the current turn is about, if it's
                                            # about unfinished words
        self._low_balance_until = 0.0       # until then, only one request at a time while talking
        self._speech_note = ""              # told to the model with the finished message
        self.free_shift = lambda: None      # makes the Shift the user holds not count (main.py)
        self._acting_off = None             # timer that clears `acting` once the keys have landed
        self._acted_at = 0.0                # when the last step finished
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
        with self._speech_lock:
            speech = self._speech
            if speech and speech.talking:
                if speech.asked is not None and _same_words(speech.asked, text):
                    speech.final = text   # the model is already on exactly this
                    return
                speech.over = True
            self.inbox.put(text)

    def hear(self, text, paused=True):
        """The user is dictating and has said `text` so far; `paused` if
        they're quiet now. Start on it right away: the agent thread does what's
        already certain, and takes another turn whenever there are new words.
        Called from the dictation thread, between hold("voice") and release."""
        if not ACT_WHILE_TALKING:
            self.draft(text)
            return
        with self._speech_lock:
            speech = self._speech
            if speech is None or not speech.talking or _same_words(speech.text, text):
                return
            speech.changed_mind |= changes_mind(speech.asked or "", text)
            speech.text, speech.paused = text, paused

    def clear(self):
        """Forget the conversation (takes effect before the next step)."""
        self._clear_requested.set()

    def stop(self):
        self.stopped.set()
        self.drop_draft()

    def hold(self, reason):
        """The user is typing or talking: hold still until release(reason)."""
        if reason == "voice" and ACT_WHILE_TALKING:
            self._speech = Speech(self.busy)
        self.holds.add(reason)
        self.warm_up()   # a message is coming: have the connection ready

    def release(self, reason):
        if reason == "voice" and self.inbox.empty():
            self.drop_draft()   # nothing was sent after all
        if reason == "voice":
            with self._speech_lock:
                if self._speech and self._speech.talking:
                    self._speech.cancelled = True
        self.holds.discard(reason)

    @property
    def paused(self):
        return self.manual_pause.is_set() or self._held_back()

    def _held_back(self):
        """The user is typing, or has started talking and no words are there
        yet. (Once there are words, it works on them.)"""
        speech = self._speech
        return bool(self.holds - {"voice"}) or (
            "voice" in self.holds and not (speech and speech.text))

    def interruption(self):
        """Why the current step should stop, or None to carry on."""
        if self.stopped.is_set():
            return "the agent was stopped"
        if not self.inbox.empty():
            return "the user sent a new message"
        speech = self._live
        if speech and speech.cancelled:
            return "the user cancelled what they were saying"
        if speech and speech.changed_mind and not speech.final:
            return "the user is changing what they asked for"
        if speech is None and self._new_words():
            return "the user is saying something new"
        if self.paused:
            return "the user paused you"
        return None

    def _new_words(self):
        """The user is talking and the model hasn't been told anything of it."""
        speech = self._speech
        return bool(speech and speech.talking and speech.text and speech.asked is None)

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
        self.warm_up()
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
                    self._speech_note = ""
                    if self._speech:
                        self._speech.settled = True
                    self.busy = False
                    self.release_held("the conversation was cleared")
                    self._set_state("idle")
                if self.paused and self.held():
                    self.release_held("the user took over")
                speech = self._speech
                if speech and not speech.settled and not speech.talking:
                    self._settle(speech)
                    continue
                talking = speech is not None and speech.talking
                if self.paused or (not talking and not self.busy and self.inbox.empty()):
                    time.sleep(0.01)
                    continue
                if talking:
                    if self.inbox.empty() and not (
                            speech.waiting and _same_words(speech.text, speech.asked)):
                        self._live_step(speech)
                    else:
                        time.sleep(0.01)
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
        was_busy = self.busy
        if new_texts:
            self.busy = True
            self.steps_since_user = 0
            self._last_actions, self._repeats = None, 0
            self._nudged = self._checking = False
        # Show "thinking" right away, not after the screenshot, so the pop-up
        # never says idle while a step is starting.
        self._set_state("thinking")
        self._prepare_history()
        if len(new_texts) == 1 and not was_busy and self._run_instantly(new_texts[0]):
            return

        notes = self._take_notes()
        looks = 0
        draft = self._take_draft(new_texts, notes)
        while True:
            if draft:
                shot, question, answer = draft["shot"], draft["question"], draft["answer"]
                draft = None
            else:
                shot, answer = self.capture(), None
                question = {"role": "user", "content": self._describe(new_texts, shot, notes)}
            self.messages.append(question)
            self.messages = _without_old_screenshots(self.messages)
            message = self._ask_model(new_texts, shot, looks < MAX_FRESH_LOOKS, answer)
            if message is not _STALE:
                break
            # The screen changed while the model was still thinking, so its
            # answer is about the past: show it the new screen instead.
            looks += 1
            self.messages.pop()
        self._handle_answer(message, new_texts, shot)

    def _take_notes(self):
        notes = self._speech_note + self._released_note + self._repeat_note + self._check_note
        self._speech_note = self._released_note = self._repeat_note = self._check_note = ""
        return notes

    # --- live: working while the user is still talking ---
    def _live_step(self, speech):
        """One turn about what the user has said so far. The model does what's
        certain already, or answers WAIT_REPLY; anything else it says is kept
        until the user has finished (speech.reply)."""
        with self._speech_lock:
            if not speech.talking:
                return
            same = _same_words(speech.text, speech.asked or "")
            speech.asked = speech.text
            speech.changed_mind = speech.waiting = speech.paused = False
            speech.reply = None
        speech.looks = speech.looks + 1 if same else 0
        self._live = speech
        try:
            self._set_state("thinking")
            self._prepare_history()
            found = self._instant(speech.asked) if not self.busy else None
            if found:
                self._live_instantly(speech, *found)
                return
            notes = self._take_notes()
            shot = self.capture()
            self.messages.append({"role": "user", "content": self._describe(
                [], shot, notes, so_far=speech.asked)})
            self.messages = _without_old_screenshots(self.messages)
            try:
                message = self._call_interruptibly(shot, speech.looks <= MAX_FRESH_LOOKS,
                                                   speech=speech)
            except Exception as e:
                # Not worth troubling the user with while they talk: the
                # finished message is sent anyway, and reports what's wrong.
                self.messages.pop()
                if getattr(e, "status", None) == 402 and speech.looks < BALANCE_RETRIES:
                    # Another request holds back the balance (see _ask_model).
                    self._low_balance_until = time.monotonic() + LOW_BALANCE_SECONDS
                    time.sleep(0.25)
                else:
                    speech.waiting = True
                return
            if message in (_STEERED, _STALE):
                self.messages.pop()
                return
            with self._speech_lock:
                final = speech.final
                speech.settled = bool(final)
            if final:   # they finished meanwhile, and that was the whole message
                self._live = None
                self.messages[-1]["content"][0]["text"] = "User: " + final
                self._handle_answer(message, [final], shot)
            elif message.get("tool_calls"):
                self.busy = speech.acted = True
                self._handle_answer(message, [], shot, speech)
            else:
                self.messages.pop()
                text = (message.get("content") or "").strip()
                speech.waiting = True
                speech.reply = None if is_wait(text) or _promises_action(text) else text
        finally:
            self._live = None

    def _live_instantly(self, speech, steps, reply, shot):
        """An instant command, but the user may go on ("scroll down... to the
        end"): do it now only if it's harmless."""
        speech.waiting = True
        if any(step["tool"] != "scroll" for step in steps) and not reply.startswith("Opening"):
            return   # step() does it once they've finished
        call = _make_call(steps)
        self.messages.append({"role": "user", "content": _so_far(speech.asked)})
        self.messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        self.busy = speech.acted = True
        self._set_state("acting")
        state = self._run_tool_calls([call], shot)
        if not (state["failed"] or state["interrupted"]):
            speech.reply = reply
        self._wait_for_screen(self._acted_at)

    def _settle(self, speech):
        """The user has finished talking (or cancelled) between two turns."""
        speech.settled = True
        if speech.cancelled:
            if speech.asked is not None and not speech.was_busy:
                self._finish()
            return
        if speech.final and speech.reply is not None:   # everything is done: say so
            self.messages.append({"role": "user", "content": "User: " + speech.final})
            self.messages.append({"role": "assistant", "content": speech.reply})
            self.emit("turn")
            self.emit("done", text=speech.reply, tools=0)
            self._finish()
            return
        if speech.acted:
            self._speech_note = (" The user has finished talking; this is their whole message. What "
                                 "you did while they talked is above: carry on from there, and don't "
                                 "do any of it twice.")
        if speech.final:
            self.inbox.put(speech.final)

    def _finish(self):
        """The task is over: wait for the user."""
        self.busy = False
        self.release_held("the task is done")
        self._released_note = ""
        self._set_state("idle")

    # --- instant commands ---
    def _instant(self, text):
        """(steps, reply, screenshot) if `text` is an instant command, or None."""
        handle, title = front_window()
        if not handle or handle == self.terminal:
            title = None
        if not INSTANT_COMMANDS or not instant.match(text, title, (0, 0)):
            return None   # don't take a screenshot for nothing
        shot = self.capture()
        found = instant.match(text, title, shot.cursor)
        return found and (*found, shot)

    def _run_instantly(self, text):
        """Do what `text` says without asking the model, if it's that simple.
        Returns False if the model should handle it."""
        found = self._instant(text)
        if not found:
            return False
        self.drop_draft()
        steps, reply, shot = found
        self.emit("turn")
        self._set_state("acting")
        call = _make_call(steps, done=reply)
        self.messages.append({"role": "user", "content": "User: " + text})
        self.messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        state = self._run_tool_calls([call], shot)
        if state["failed"] or state["interrupted"]:
            self._wait_for_screen(self._acted_at)
            return True   # still busy: the model takes over from here
        self.messages.append({"role": "assistant", "content": reply})
        self.emit("done", text=reply, tools=0)
        self.busy = False
        self._set_state("idle")
        return True

    # --- drafts: working on the answer while the user is still talking ---
    def draft(self, text):
        """The user is dictating and has said `text` so far: start on the
        answer now, without doing or showing anything. If that turns out to be
        the whole message, step() carries on from here; if not, it's dropped.
        Called from the dictation thread, while hold("voice") keeps the agent
        thread still."""
        if (not DRAFT_WHILE_TALKING or self.busy or self.manual_pause.is_set()
                or "voice" not in self.holds or not self.inbox.empty()
                or self._clear_requested.is_set()):
            return   # mid-task, the answer would depend on steps that aren't finished
        if self._draft and _same_words(self._draft["text"], text):
            return
        if self._instant(text):
            return   # it won't need the model
        notes = self._released_note + self._repeat_note + self._check_note
        try:
            shot = self.capture()
        except Exception:
            return   # step() will try again, and report it
        question = {"role": "user", "content": self._describe([text], shot, notes)}
        answer = _Answer(self, _without_old_screenshots(self.messages + [question]))
        with self._draft_lock:
            old, self._draft = self._draft, {
                "text": text, "notes": notes, "shot": shot, "question": question,
                "answer": answer, "generation": self._generation}
            if "voice" not in self.holds:   # it ended while we were getting ready
                old, self._draft = self._draft, None
        if old:
            old["answer"].cancel.set()

    def _pop_draft(self):
        with self._draft_lock:
            draft, self._draft = self._draft, None
        return draft

    def drop_draft(self):
        draft = self._pop_draft()
        if draft:
            draft["answer"].cancel.set()

    def _take_draft(self, new_texts, notes):
        """The draft, if it answers exactly this message about this screen."""
        draft = self._pop_draft()
        if draft is None:
            return None
        fits = (len(new_texts) == 1 and _same_words(draft["text"], new_texts[0])
                and draft["notes"] == notes and draft["generation"] == self._generation
                and "error" not in draft["answer"].result
                and time.monotonic() - draft["answer"].asked_at < DRAFT_MAX_SECONDS)
        if fits and self.screen_signature is not None and getattr(draft["shot"], "signature", None):
            try:
                fits = _same_screen(draft["shot"].signature, self.screen_signature())
            except Exception:
                fits = False
        if not fits:
            draft["answer"].cancel.set()
            return None
        return draft

    def _describe(self, new_texts, shot, notes, so_far=None):
        """The user message for one step: what they said (`so_far`: what they
        said while they're still talking), facts about the screen, and the
        screenshot."""
        content = [{"type": "text", "text": "User: " + t} for t in new_texts]
        if so_far is not None:
            content.append({"type": "text", "text": _so_far(so_far)})
        info = f"Current screenshot: {shot.width}x{shot.height} pixels."
        if shot.cursor:
            info += f" Mouse cursor at ({shot.cursor[0]}, {shot.cursor[1]})."
        else:
            info += " Mouse cursor hidden."
        held = self.held()
        if held:
            info += f" You are holding: {', '.join(held)}."
        info += notes
        content.append({"type": "text", "text": info})
        content.append({
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(shot.jpeg).decode()},
        })
        return content

    def _handle_answer(self, message, new_texts, shot, speech=None):
        """Store the answer and run what hasn't run yet. `speech`: the answer
        is about unfinished words, so its summary waits until they're finished."""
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
            self._finish()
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
        if (done and VERIFY_DONE and not checking and not _ends_confirmed(tool_calls)
                and self.interruption() is None):
            # Every step "worked", but a key can land before a window opens or
            # a click can miss. Take one more look before going idle (unless
            # the last step already waited for the result to show up).
            self._check_note = (f" You said these steps finish the task (\"{shorten(done, 200)}\"). "
                                "Check this screenshot. If the task really is done, reply with a "
                                "one-line summary and no actions call. If not, carry on.")
            self._checking = True
            done = None
        if done and self.interruption() is None:
            # The model said these steps finish the task and they all worked:
            # end now instead of spending another turn looking at the result.
            if speech:
                speech.reply, speech.waiting = done, True
                return
            self.messages.append({"role": "assistant", "content": done})
            self.emit("done", text=done, tools=0)
            self._finish()
            return
        self.steps_since_user += 1
        if self.steps_since_user >= MAX_STEPS_PER_MESSAGE:
            self.manual_pause.set()
            self.steps_since_user = 0
            self.notice(f"[paused after {MAX_STEPS_PER_MESSAGE} steps: press Shift+P to "
                        f"let it keep going, or type a message]")
        # While the screen settles, get the history ready, so the next step
        # only has to take the screenshot and send it.
        self._prepare_history()
        self._wait_for_screen(self._acted_at)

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

    def _watch(self, shot, stale, stop):
        """Runs beside the model call: sets `stale` once the screen looks
        different from `shot` and has stopped changing. A screen that never
        stops (a video, a game) doesn't count: asking again wouldn't help."""
        previous = None
        while not stop.wait(WATCH_POLL if previous is None else SETTLE_POLL):
            try:
                current = self.screen_signature()
            except Exception:
                return
            if _same_screen(shot.signature, current):
                previous = None
                continue
            if previous is None:
                self.warm_up(force=True)   # the first answer still uses the open connection
            elif _same_screen(previous, current):
                stale.set()
                return
            previous = current

    def _prepare_history(self):
        """Work for the next request that doesn't need the new screenshot: put
        in a finished summary of old steps and start the next one if due. The
        summary is written in the background, so no step waits for it."""
        self._apply_summary()
        self._start_summary()

    def _call_interruptibly(self, shot, watch=False, answer=None, speech=None):
        """Call the model in a helper thread so a new user message (or quitting)
        doesn't have to wait for a slow answer. `answer` is a request that's
        already running (a draft), if there is one. Returns _STEERED if abandoned,
        or, with `watch`, _STALE if the screen changed before a step ran or
        the model isn't answering. With `speech` (the user is still talking)
        nothing it says is shown until it acts or they've finished.

        With STREAM_TOOLS, each step of an `actions` call runs here as soon as
        it has streamed in, while the model is still writing the next one. The
        answer then carries "results" (one tool message per call), and its
        "tool_calls" hold only the steps that were handed over. Once a step has
        run, the answer is never abandoned or retried: that would lose or
        repeat it."""
        ran = {}                  # call index -> {"call", "steps", "lines"} for steps handed over
        state = {"interrupted": None, "failed": None}
        if answer is None:
            answer = _Answer(self, list(self.messages))
        shown = False

        def show():
            nonlocal shown
            if not shown:
                shown = True
                self.emit("turn")
                answer.go_live()

        if speech is None:
            show()
        result, pending, cancel = answer.result, answer.pending, answer.cancel

        stale, stop_watching = threading.Event(), answer.keep   # keep: don't ask again any more
        if (watch and self.watch_screen and self.screen_signature is not None
                and getattr(shot, "signature", None)):
            threading.Thread(target=self._watch, args=(shot, stale, stop_watching),
                             daemon=True).start()
        while True:
            if not ran and (self.stopped.is_set() or not self.inbox.empty()):
                cancel.set()  # the rest is ignored
                stop_watching.set()
                return _STEERED
            if speech is not None and not speech.final and not ran and (
                    speech.cancelled or speech.changed_mind
                    or speech.paused and not answer.heard.is_set()
                    and time.monotonic() > self._low_balance_until
                    and not _same_words(speech.text, speech.asked)):
                cancel.set()   # better to start over with the newest words
                stop_watching.set()
                return _STEERED
            if speech is not None and speech.final:
                show()
            if not ran and stale.is_set() and not stop_watching.is_set():
                cancel.set()
                return _STALE
            if (watch and not answer.heard.is_set()
                    and time.monotonic() - answer.asked_at > SLOW_SECONDS):
                cancel.set()
                stop_watching.set()
                return _STALE
            if cancel.is_set() and pending.empty():
                break         # stopped after an interruption or failure: don't wait for the stream
            try:
                item = pending.get(timeout=0.02)
            except queue.Empty:
                continue
            stop_watching.set()   # from here on the bot changes the screen itself
            if item is None:
                break
            index, call, step = item
            if not ran:
                show()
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
                done = _call_text(entry["call"], "done") if complete else None
                plan = _call_text(entry["call"], "next") if complete else None
                # Store only the steps that were handed over, as valid JSON, even
                # if the stream stopped partway through this call.
                arguments = {"steps": entry["steps"], **({"done": done} if done else {}),
                             **({"next": plan} if plan else {})}
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": ACTIONS_TOOL, "arguments": json.dumps(arguments)}})
                results.append({"role": "tool", "tool_call_id": call_id,
                                "content": "\n".join(entry["lines"])})
            message = result.get("message") or {}
            return {"content": message.get("content"), "tool_calls": calls, "results": results,
                    "done": done}
        if "error" in result:
            raise result["error"]
        return result["message"]

    def _ask_model(self, new_texts, shot, watch=False, answer=None):
        failures = 0
        while not self.stopped.is_set():
            try:
                draft, answer = answer, None   # a draft that failed isn't used again
                return self._call_interruptibly(shot, watch, draft)
            except OpenRouterError as e:
                if e.status == 402 and failures < BALANCE_RETRIES:
                    # Requests still running (or just cancelled) hold back part
                    # of the balance for a moment: it may not really be empty.
                    time.sleep(0.25 * 2 ** failures)
                    failures += 1
                    continue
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
        args = {k: v for k, v in step.items() if k != "tool" and v is not None}

        if state["interrupted"] is None:
            # While the user is typing or talking, hold still rather than
            # give up: if they cancel, carry on; if they send a message,
            # skip the rest.
            while (self._held_back() and not self.manual_pause.is_set()
                    and not self.stopped.is_set()):
                time.sleep(0.02)
            state["interrupted"] = self.interruption() or self._too_early(step, shot)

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
        self._acted_at = time.time()
        return f"{name}: {result}"

    def _too_early(self, step, shot):
        """While the user is still talking, keep a step that may be hard to
        undo waiting until they've finished. Returns why it can't be done
        after all, or None if it can."""
        speech = self._live
        if speech is None or not speech.talking or not is_risky(step, shot_label(shot)):
            return None
        while speech.talking and _same_words(speech.text, speech.asked):
            why = self.interruption()
            if why:
                return why
            time.sleep(0.01)
        if speech.talking:
            return "the user is still talking, and this step has to wait until they've finished"
        return self.interruption()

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
            if self._acting_off is not None:
                self._acting_off.cancel()
            self.acting.set()
        if "voice" in self.holds:
            self.free_shift()   # or it would type capitals and Shift+click
        try:
            self.computer.should_stop = lambda: self.interruption() is not None  # long `type` stops partway
            return self.computer.run(name, args, shot)
        finally:
            if sends_keys:
                # Let the last keys arrive before we listen again, without
                # holding up the next step.
                self._acting_off = threading.Timer(KEYS_LAND_SECONDS, self.acting.clear)
                self._acting_off.daemon = True
                self._acting_off.start()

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


def _make_call(steps, **extra):
    """An `actions` call as the model would have written it."""
    return {"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function", "function": {
        "name": ACTIONS_TOOL, "arguments": json.dumps({"steps": steps, **extra})}}


def _so_far(text):
    return f"User, still talking: {text} {WAIT_REPLY}"


def shot_label(shot):
    """A function (x, y) -> name of the control at that point of the screenshot."""
    def label_at(x, y):
        try:
            from . import uia
            return uia.name_at(shot.to_screen(x, y))
        except Exception:
            return ""   # can't tell
    return label_at


def _without_old_screenshots(messages):
    """A copy of the list with all but the newest KEEP_SCREENSHOTS images
    replaced by a note."""
    out, seen = list(messages), 0
    for i in range(len(out) - 1, -1, -1):
        content = out[i]["content"]
        if out[i]["role"] != "user" or not isinstance(content, list):
            continue
        if not any(part.get("type") == "image_url" for part in content):
            continue
        seen += 1
        if seen > KEEP_SCREENSHOTS:
            out[i] = {**out[i], "content": [
                part if part.get("type") != "image_url"
                else {"type": "text", "text": "(older screenshot removed)"}
                for part in content]}
    return out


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
    return _call_text(tool_calls[-1], "done") if tool_calls else None


def _call_text(call, field):
    """A text field ("done" or "next") of an `actions` call, or None."""
    try:
        args = json.loads(call.get("function", {}).get("arguments") or "{}")
    except json.JSONDecodeError:
        return None
    text = args.get(field) if isinstance(args, dict) else None
    return text.strip() if isinstance(text, str) and text.strip() else None


def _ends_confirmed(tool_calls):
    """True when the last step was a wait_for: the result was seen on screen."""
    steps = _call_steps(tool_calls[-1]) if tool_calls else None
    return bool(steps) and isinstance(steps[-1], dict) and steps[-1].get("tool") == "wait_for"


_PROMISE = re.compile(r"^(i'll|i will|i'm going to|i am going to|let me|let's|now i|next,? i|going to)\b")


def _promises_action(text):
    """True when a reply says what it's about to do ("I'll open...") rather
    than reporting a result or asking something."""
    text = text.strip().lower().replace("\u2019", "'")
    return bool(text) and not text.endswith("?") and bool(_PROMISE.match(text))


def _same_words(a, b):
    """The same message, give or take capitals, spaces and punctuation between
    words. Marks inside a word or before it count: 3.5 isn't 35, -5 isn't 5."""
    a, b = (re.sub(r"[.,!?;:]+(?=\s|$)", "", " ".join((text or "").split())).casefold().split()
            for text in (a, b))
    return a == b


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
_STALE = object()    # ...and when it should be asked again: the screen changed before the
                     # answer's first step, or no answer came
