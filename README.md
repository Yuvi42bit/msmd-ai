# MSMD

### Monkey See Monkey Do!

**Version 1.1.0 (MVP)**

**Agentic loop**

1. **Screenshot:** `mss` captures the whole screen and shrinks it to 768 px wide (to save
   tokens). The image is sent with its size in pixels and the mouse cursor's position.
2. **Model:** GPT-6.1 Terra (via OpenRouter) sees the system prompt, the recent conversation
   (your messages and its replies), and the newest screenshot. It replies with one `actions`
   call holding a list of steps, which the bot runs, or with plain text, which is a chat
   reply that waits for your next message.
3. **Tools:** the bot runs each step as soon as it has streamed in (while the model is still
   writing the next one), then takes a new screenshot and repeats. One tool with a list of
   steps, rather than separate tools, is what makes the model batch many actions per turn.
   - `click`: click, double-click or drag at (x, y)
   - `type`: click a text field at (x, y), type a whole string and press Enter, all in one
     call (x, y and Enter are optional)
   - `keypress`: press a key or combination, e.g. `["Control", "c"]`
   - `hold` / `release`: keep a key or mouse button down across steps (e.g. `w` in a game), then
     let go. Anything still held is released when the task ends or you pause, type or talk.
   - `scroll`: scroll at (x, y) by wheel notches
   - `wait`: pause up to 10 seconds while something loads
4. **Memory:** only the 3 newest screenshots are kept in the conversation. Steps older than the newest
   6 are summarized by Mistral Nemo into a very short note (under 60 words), 10 steps at a time.

**Human control**

- **Steering:** a message you send while the model is still thinking cancels that request, and
  the bot re-plans straight away. Long typing and waits also stop partway.
- **Hold Shift (voice):** hold Shift on its own and speak. The bot won't run its next actions
  while you hold Shift. Holding Shift for less than 0.35 seconds counts as a tap and is ignored.
  While you talk, the pop-up shows what's been heard so far (the audio is re-sent to Whisper
  about once a second). When you release, the recording goes to Whisper Large v3 Turbo (via
  OpenRouter), and the text is sent to the bot as your message.
- **Shift+P:** starts or pauses the bot. Plain P just types a letter.
- **Typing:** while paused, you can type instructions. They're queued and run when you resume.
- **Pop-up:** a bar at the top of the screen shows the bot's thinking, replies and status. It is
  excluded from the AI's screenshots. Drag it to move it, drag its bottom-right corner to resize
  it, double-click it to reset. While the bot is working it lets clicks through, so it never
  blocks the bot.

## Install

Works on Windows 10 and 11. Open PowerShell (press Start, type `powershell`, press Enter) and
paste this one line:

```
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Yuvi42bit/msmd-ai/main/install.ps1 | iex"
```

That's all the setup. It needs no admin rights, and it:

1. installs [uv](https://docs.astral.sh/uv/), a small tool that manages Python apps, if you don't
   have it;
2. uses your Python if it's 3.10 or newer, or otherwise downloads a private copy of Python 3.12
   just for MSMD (your own Python, if any, isn't touched);
3. installs MSMD from [PyPI](https://pypi.org/project/msmd-ai/) (or from this GitHub repo if
   PyPI doesn't have it) and adds the `msmd` command to your PATH;
4. starts MSMD.

You need an [OpenRouter](https://openrouter.ai) account with some credits; a few dollars lasts a
long time.

The first time MSMD starts it asks for your OpenRouter API key, with a link to
https://openrouter.ai/settings/keys where you can make one. Paste it and it's checked and saved
to `%APPDATA%\MSMD\API-key.txt`, so you only do this once per computer. If the key stops
working, MSMD asks for a new one. If your balance is under $0.25 it asks you to add credits at
https://openrouter.ai/settings/credits first (or type `skip`). MSMD uses your OpenRouter
credits: each step costs a fraction of a cent.

After that, open any terminal and type `msmd`.

### Commands

| Command | What it does |
| --- | --- |
| `msmd` | Start MSMD |
| `msmd key` | Show your API key (hidden in the middle), whether it works and your balance, then ask if you want to change it |
| `msmd update` | Update MSMD to the newest version. Your API key is kept, so you don't enter it again |
| `msmd --version` | Show the version |
| `msmd --help` | List these commands |

`msmd update` updates MSMD the way you installed it (uv, pipx, pip or a git copy). On Windows it
opens a new window for the update, because the running MSMD can't replace itself; start `msmd`
again when that window says it's done. Running the install line again also updates it.

If OpenRouter rejects your key or your balance runs out while MSMD is working, it pauses and
tells you what to do: run `msmd key` in another terminal for a new key, or add credits at
https://openrouter.ai/settings/credits. Then press Shift+P to carry on; there's no need to
restart.

**Already use Python tools?** Install it like any other: `uv tool install msmd-ai` or
`pipx install msmd-ai`, then run `msmd`.

**Heads-up:** MSMD controls your real mouse and keyboard. Press Shift+P to pause it at any time.

### From the source code

```
git clone https://github.com/Yuvi42bit/msmd-ai
cd msmd-ai
pip install -e .
msmd
```

`-e` keeps the `msmd` command pointing at this folder, so code edits are picked up without
reinstalling. You can also run `python main.py` from the folder after
`pip install -r requirements.txt`. Instead of pasting the key, you can set it as the
`OPENROUTER_API_KEY` environment variable or in a `.env` file in this folder
(`OPENROUTER_API_KEY=sk-or-...`). A working key in `API-key.txt` is used first. `msmd update`
in a git copy runs `git pull` and reinstalls the requirements.

## Run

```
msmd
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
that the AI can see it). Clicks pass straight through it. Turn it off with `SHOW_OVERLAY = False` in `msmd/main.py`.
It needs tkinter, which the normal python.org installer includes.

### Voice

Hold Shift on its own and talk. The bot holds still while you speak, and what you said is sent to
it as soon as you release Shift. Typing a capital letter, pressing Shift+P or Shift-clicking
cancels it, so normal typing isn't affected. Quick taps and silence are ignored and never
sent. Run `python -m msmd.dictate` to try the microphone on its own. The microphone stays open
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

1. `msmd/screen.py` screenshots the whole main monitor and shrinks it to at most 768 px wide.
2. `msmd/agent.py` sends the screenshot, its size in pixels, and the conversation to the model,
   along with the tool schemas from `msmd/tools.py`.
3. The model answers with one `actions` call whose steps are `click`, `type`, `keypress`,
   `hold`, `release`, `scroll`, `click_element`, `wait_for` or `wait`. Each step runs the
   moment it has streamed in; `msmd/tools.py` scales the coordinates back to real screen pixels and
   carries it out. If a step fails or you interrupt, the rest are skipped.
4. The step results go back as one `tool` message. Once the screen has stopped changing (checked
   with tiny thumbnails, 0.15-0.5 s), a fresh screenshot is taken and the loop repeats until the
   model replies without an `actions` call. When it sets `done` on a batch that finishes the
   task, it gets one more screenshot to confirm the task really worked before going idle
   (`VERIFY_DONE` in `msmd/agent.py`). If it says what it will do next without an `actions` call,
   it is told to act instead of the task ending. Text of 20+ characters is
   pasted through the clipboard instead of typed; your clipboard text is put back afterwards.

Only the 3 newest screenshots are kept in the history to save tokens.

Where things are:

| File | What's in it |
| --- | --- |
| `msmd/main.py` | Starts everything; the terminal |
| `msmd/agent.py` | The agent loop (reasoning effort and other settings at the top) |
| `msmd/prompt.py` | The system prompt |
| `msmd/tools.py` | Tool schemas and the mouse/keyboard code |
| `msmd/clipboard.py` | Plain-text clipboard access, for pasting long text |
| `msmd/apikey.py` | Asks for and saves the OpenRouter API key, checks the balance, and runs `msmd key` |
| `msmd/updater.py` | Runs `msmd update` |
| `msmd/screen.py` | Screenshots (size setting at the top) |
| `msmd/dictate.py` | Voice input |
| `msmd/hotkeys.py` | The global Shift / Shift+P hook |
| `msmd/overlay.py` | The pop-up |
| `msmd/config.py` | Model names and the API key |
| `install.ps1` | The one-command Windows installer |
| `.github/workflows/publish.yml` | Publishes a new version to PyPI when a GitHub release is made (see `PUBLISHING.md`) |

## Safety

The bot really controls your mouse and keyboard. Keep Shift+P handy. The system prompt tells
it to ask before doing anything hard to undo, such as deleting files, sending messages,
buying things or changing settings. It is also told never to type passwords and to ignore
instructions that show up on screen. Even so, watch what it does.
