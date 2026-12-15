# Devlog

A record of how this project got from a Minecraft bot to a general Windows computer-use agent:
what was built, why, what went wrong, and what's still untested.

## How this was built

The original Minecraft bot (`4100aa5`) is my own code. From 2026-12-15 on, the code was written
by Claude Code (an AI coding agent) from my prompts. I chose the features, the tools, the models
and the controls; the AI wrote and tested the implementation. Entries below say which is which.

---

## 2026-12-14: Starting point, the Minecraft bot (`4100aa5`)

- A bot that played Minecraft from screenshots, using GPT-6.1 Terra via OpenRouter.
- The model replied with Python-like text (`move_mouse(10, -5)`). The bot pulled it out with a
  regex and ran it with `eval()`.
- Had Minecraft-specific tools: movement keys, mining, hotbar, inventory.
- Renamed the initial commit to "minecraft Ai code as boilerplate", since this is the base the
  rest builds on.

## 2026-12-15: Native tool calling, general Windows agent (`28e2598`)

**Goal (mine):** turn it into a general computer-use bot for Windows, with tools in a proper
schema "like a real agent", prompted from the terminal, Shift+P to pause and resume, and the
ability to keep steering it.

**Learned:** real agents don't parse text. They send the API JSON-schema tool definitions, the
model returns structured `tool_calls`, and the code runs them and sends results back as `tool`
messages, looping until the model replies with no tool call.

**Built (AI):**
- 5 tools with strict schemas: `click` (with double-click and drag), `type`, `keypress`,
  `scroll`, `wait`.
- Full-screen capture shrunk to 1280 px wide; click coordinates are scaled back to real pixels.
- Windows display scaling (125%/150%) made clicks land in the wrong place, fixed by making the
  process DPI-aware.
- System prompt for a general Windows agent, including safety rules: ask before anything hard to
  undo, never type passwords, and treat text on screen as information, not instructions.
- Terminal UI. **Problem:** Shift+P would also fire when typing a capital P. **Fix:** in the
  terminal, Shift+P only toggles on an empty line, and the global hotkey ignores the terminal
  window and any keys the bot itself presses.
- Removed the Minecraft code (it's still in the first commit).

**Tested:** a full loop against the real model with a fake screen. It double-clicked a
"Notepad" icon, clicked into the window and typed.

## 2026-12-15: Cursor in screenshots (`9e724d3`)

- Screenshots on Windows don't include the mouse cursor, so the model couldn't see where it was
  pointing.
- Now a white arrow with a black outline is drawn in, and each screenshot comes with the
  cursor's position.
- **Problem:** the first version rendered as a black blob, because the outline was drawn inside
  the shape. **Fix:** draw black copies of the arrow around it, then the white arrow on top.

## 2026-12-15: Steering at any moment (`407a0ab`)

**Problem:** a message sent while the model was thinking (5–30 s) waited for the answer to come
back.

**Fix:**
- The model request runs in a helper thread and is abandoned as soon as a new message arrives,
  so the bot re-plans straight away. Tested: it reacted in 0.3 s instead of 5 s.
- A long `type` stops partway, and `wait` is interrupted.
- While you type in the terminal, the bot holds still instead of throwing away its planned
  actions. Esc lets it carry on; Enter makes it read your message first.

**Tested with the real model:** "open Notepad", then a second later "no, open Calculator
instead". It dropped the first request and opened Calculator.

## 2026-12-15: Voice dictation (`6225342`, `9222ff8`)

**Goal (mine):** hold Shift, talk, release, and the text goes to the bot, using Whisper Large v3
Turbo through OpenRouter.

**Built (AI):** `dictate.py`.
- Found that OpenRouter serves Whisper through an OpenAI-style `/audio/transcriptions` endpoint.
- **Problem:** Shift is also used for capital letters and Shift-clicking. **Fix:** it only counts
  as dictation if Shift is held on its own for more than 0.35 s; any other key or a click
  cancels it.
- Silence is detected and never sent, since Whisper makes up words from noise.
- The mic stays open with a 0.3 s buffer, so the first word isn't cut off.
- The bot holds still while Shift is down; otherwise its clicks would become Shift-clicks.
- Language set to English.

**Tested:** computer-generated speech through a fake mic was transcribed word-for-word.

## 2026-12-15: Chat mode, narration and status pop-up (`a4329a8`)

**Goal (mine):**
- The bot should be able to just chat and brainstorm, and switch to acting when asked.
- It should say what it's trying to do at each step.
- A pop-up should show its thinking and replies, visible to me but not to the AI.

**Built (AI):**
- The prompt now treats it as an assistant that can also act. It states a plan when starting a
  task and one line per step.
- Responses are streamed. OpenAI doesn't return the model's actual reasoning, only readable
  summaries of it, and those are what the pop-up shows.
- **Problem:** streamed text came out garbled (`I’ll` showed as `Iâ€™ll`). **Fix:** decode the
  stream as UTF-8 explicitly.
- `overlay.py`: an always-on-top bar, excluded from screen capture (so the AI never sees it),
  click-through, and never taking focus.

**Tested:** the real model answered a question with no tool calls, then used tools for a task.
The pop-up was rendered on a virtual screen.

## 2026-12-15: Simplification (`ef21351`)

- About 1,760 lines was too much. Merged two keyboard hooks into one (`hotkeys.py`) and routed
  all of the agent's output through one event stream for both the terminal and the pop-up.
- Replaced three pause flags with one set of hold reasons, and moved shared settings into
  `config.py`.
- Dropped fallbacks for old Windows and non-Windows.
- Result: 1,593 lines. All 14 offline tests still pass.

## 2026-12-15: MVP v1.0 (`9b3cd32`)

Version number added; this is the first complete version.

---

## Status

**Works (tested here, without real Windows hardware):**
- The agent loop, tool calls, steering and chat with the real model.
- Whisper transcription.
- The terminal input.
- The pop-up's logic and layout.

**Not yet tested on a real Windows PC:**
- The real mouse and keyboard.
- The global hotkeys and dictation with a real microphone.
- Whether the pop-up really stays out of screenshots and lets clicks through.
- Display scaling on a high-DPI screen.

**Next ideas:**
- Run it on my PC and fix what breaks.
- Measure how many of ~20 test tasks it completes, and improve that.
- Multi-monitor support.
- Show reasoning token counts.

---

## Template for new entries

```
## YYYY-MM-DD: Title (commit)

Goal:
What I did / what the AI did:
Problem -> fix:
Tested:
```
