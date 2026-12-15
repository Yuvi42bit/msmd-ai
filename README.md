# Windows computer-use agent

**Version 1.0 (MVP)**

An AI agent that controls a Windows PC. It sees the screen through screenshots and
uses the mouse and keyboard through native tool calls to GPT-6.1 Terra (via OpenRouter).

## Setup

```
pip install -r requirements.txt
```

Put your OpenRouter key in a `.env` file in this folder:

```
OPENROUTER_API_KEY=sk-or-...
```

## Run

```
python main.py
```

Type an instruction and press Enter, e.g. `open notepad and write a haiku about rain`.

| Key | What it does |
| --- | --- |
| Hold Shift | Talk to the bot. Hold Shift on its own, speak, then release. Whisper Large v3 Turbo turns it into text and sends it to the bot. |
| Shift+P | Pause / resume. Works anywhere; in the terminal, on an empty line. |
| Typing in the terminal | Steer the bot. It holds still while you type, and your message goes to it when you press Enter. |
| Esc | Throw away the line you're typing |
| `/clear` | Forget the conversation |
| `/quit` or Ctrl+C | Exit |

When the bot finishes or needs something from you, it says so and waits for your next message.

### Chatting

It's not just for tasks. Ask a question or brainstorm and it simply answers. Ask it to do
something and it switches to using the computer. When it starts a task it states its plan,
and at each step it says what it's trying to do.

### Pop-up

A small bar at the top of the screen shows what's going on:

- its thinking, live (a summary of the model's reasoning, when it reasons)
- its replies
- the action it's taking, e.g. `Working: double click at (90, 90)`
- whether you're dictating, it's transcribing, you're typing, or it's paused

Only you see it. The window is excluded from screen capture, so it never appears in the AI's
screenshots (this needs Windows 10 version 2004 or later; on older versions the bot warns you
that the AI can see it). Clicks pass straight through it. Turn it off with `SHOW_OVERLAY = False` in `main.py`.
It needs tkinter, which the normal python.org installer includes.

### Voice

Hold Shift on its own and talk. The bot holds still while you speak, and what you said is sent to
it as soon as you release Shift. Typing a capital letter, pressing Shift+P or Shift-clicking
cancels it, so normal typing isn't affected. Quick taps and silence are ignored and never
sent. Run `python dictate.py` to try the microphone on its own. The microphone stays open
while the bot runs, so Windows shows the mic-in-use icon, but audio is only kept and sent while
you hold Shift.

### Steering

You can send a message at any time, and the bot reacts right away, whatever it's doing:

- **Thinking** (waiting for the model): the request is dropped and it re-plans with your message.
- **About to act:** it holds still while you type. Enter skips its planned actions so it can
  read your message. Esc lets it carry on.
- **Typing a long text or waiting:** stops partway.
- **Finished or idle:** your message starts a new task, with the earlier conversation remembered.
- **Paused (Shift+P):** messages are queued and sent when you resume.

## How it works

1. `screen.py` screenshots the whole main monitor and shrinks it to at most 1280 px wide.
2. `agent.py` sends the screenshot, its size in pixels, and the conversation to the model,
   along with the tool schemas from `tools.py`.
3. The model answers with `tool_calls` (`click`, `type`, `keypress`, `scroll`, `wait`).
   `tools.py` scales the coordinates back to real screen pixels and carries the calls out.
4. Each result goes back as a `tool` message, then a fresh screenshot is taken, and the loop
   repeats until the model replies without a tool call.

Only the 3 newest screenshots are kept in the history to save tokens.

Where things are:

| File | What's in it |
| --- | --- |
| `main.py` | Starts everything; the terminal |
| `agent.py` | The agent loop (reasoning effort and other settings at the top) |
| `prompt.py` | The system prompt |
| `tools.py` | Tool schemas and the mouse/keyboard code |
| `screen.py` | Screenshots (size setting at the top) |
| `dictate.py` | Voice input |
| `hotkeys.py` | The global Shift / Shift+P hook |
| `overlay.py` | The pop-up |
| `config.py` | Model names and the API key |

## Safety

The bot really controls your mouse and keyboard. Keep Shift+P handy. The system prompt tells
it to ask before doing anything hard to undo, such as deleting files, sending messages,
buying things or changing settings. It is also told never to type passwords and to ignore
instructions that show up on screen. Even so, watch what it does.
