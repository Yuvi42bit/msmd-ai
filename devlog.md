# Devlog

I directed Claude to build this MVP of my project, and I designed the architecture. Claude
designed things like the threading for constant steering.

---

## MVP v1.0 (`7ef6a3e`)

The first complete version: a Windows computer-use agent, built from my Minecraft bot.

- **Native tool calling:** GPT-6.1 Terra (via OpenRouter) controls the PC with 5 tools in strict
  JSON schemas: `click` (with double-click and drag), `type`, `keypress`, `scroll` and `wait`.
- **Screenshots:** the whole screen, shrunk to 1280 px wide, with the mouse cursor drawn in and
  its position given to the model. Clicks are scaled back to real pixels, with display scaling
  handled.
- **Chat or act:** it answers questions and brainstorms in plain chat, and switches to using the
  computer when asked. It states a plan when starting a task and says what it's doing at each
  step.
- **Constant steering:** a new message cancels the model's answer in progress and it re-plans
  straight away. It holds still while I type or talk, and long typing or waits stop partway.
- **Controls:** prompted from the terminal. Shift+P pauses and resumes.
- **Voice:** hold Shift, talk and release. Whisper Large v3 Turbo turns it into text and sends it
  to the bot. Capital letters, Shift-clicks, quick taps and silence are ignored.
- **Status pop-up:** a bar at the top of the screen shows its thinking (live), replies, the
  current action, and dictation or pause state. It is hidden from the AI's screenshots and lets
  clicks through.
- **Safety:** it asks before anything hard to undo, never types passwords, and ignores
  instructions that appear on screen.

Tested without a real Windows PC: the real model and Whisper, with a fake screen, mouse,
keyboard and mic (14 offline tests). Still to test on my PC: the real mouse and keyboard,
hotkeys, microphone, and the pop-up.

---

## v1.1.0

Faster, and installable by anyone with one command.

- **Speed:** terra runs on OpenRouter's fast endpoint with minimal reasoning, on 768 px
  screenshots. Steps run while the answer is still streaming, all actions go through one
  `actions` tool so the model batches 2-5 steps per answer, and the waits after each action
  adapt to when the screen stops changing. A simple task takes about 2 seconds.
- **Clipboard:** long text is pasted instead of typed, and the clipboard is put back after (1.0.1).
- **API key:** on first run MSMD asks for an OpenRouter key and saves it to
  `%APPDATA%\MSMD\API-key.txt`. It asks again if the key stops working, and asks you to add
  credits when the balance is low.
- **Install:** packaged for PyPI as `msmd-ai`, with a one-line PowerShell installer that sets up
  uv and Python 3.10+ if needed.
- **Commands:** `msmd key` shows the key and lets you change it; `msmd update` updates MSMD and
  keeps the key. If the key is rejected or the balance runs out mid-task, MSMD pauses and says
  how to fix it, and picks up a new key without restarting.

---

## v1.2.0

Choose your own model, faster turns, and it runs where Windows blocks unsigned programs.

- **`msmd model`:** asks for an OpenRouter model ID and suggests the closest one if it doesn't
  exist. It checks the model can see images, use tools, follow strict formats and hold enough
  context, asks which tier to use, then tests whether it clicks in the right places. The choice
  is saved next to the API key, so updates keep it.
- **Speed (1.1.3):** the model acts without writing a sentence first, and common steps have short
  forms without unused options.
- **Launcher (1.1.2):** `msmd` starts through Python, because Smart App Control can block the
  unsigned `msmd.exe` that uv makes.
- **Cost (1.1.1):** terra runs on the flex tier, a quarter of the fast tier's price.

---

## v1.3.0

- **`/model`:** choose the model from inside a running MSMD. The bot holds still while you
  choose, then switches without a restart and keeps the conversation.
- **Removed the click test** from `msmd model`: it added a step and was too easy to prove much.
- **`msmd update` (1.3.1):** runs in the same terminal instead of a new window, and just says
  which version it updated to.
- **Task time (1.3.2):** the terminal shows how long each task took, from the prompt to the end.
- **`/tier` (1.3.2)** changes only the tier, and **`/model default`** goes straight back to terra on flex.
- **`msmd version` (1.3.2)** replaces `msmd --version`.

---

## v1.4.0

- **Chat look:** the terminal looks like a chat app, in brown, blue and yellow, with the
  monkey at the top. `ui.py` draws it; the agent is unchanged.
- **Textual (1.4.1):** the terminal UI is now a full-window [Textual](https://textual.textualize.io)
  app with the same look. The monkey moves, the model at the top follows `/model` and `/tier`,
  clicking the yellow MSMD hides its steps, and arrow keys edit what you type.
- **Shift+P (1.4.1):** one listener for every window. It no longer depends on which window was in
  front at startup, or on Caps Lock.
