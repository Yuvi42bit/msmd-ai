# MSMD

### Monkey See Monkey Do!

> **About this branch (`speedy-monkey`):** on this branch, Claude was given creative freedom to
> speed up MSMD as much as possible.

Hello! This is MSMD, a computer-use tool powered by GPT-6.1 Terra, which I co-developed with
Claude.

- It uses your computer like you do, with the mouse and keyboard.
- It works right in front of you, so you can watch everything it does.
- It doesn't save your conversations.

## How to use

Run it in the terminal:

```
msmd
```

Then type what you want it to do and press Enter, for example
`open notepad and write a haiku about rain`.

| Do this | What happens |
| --- | --- |
| Type in the terminal | Give the agent a prompt, or steer it while it works |
| Hold Shift | Talk to MSMD: hold Shift, speak, then let go. It starts working while you're still talking, but waits until you let go before anything that's hard to undo, like sending or deleting. Press any key or click to cancel |
| Shift+P | Pause or unpause the agent |
| `/quit` or Ctrl+C | Close MSMD |

Other commands:

| Command | What it does |
| --- | --- |
| `msmd key` | Show your API key and change it |
| `msmd update` | Update MSMD to the newest version (keeps your API key) |
| `msmd --help` | List the commands |

MSMD controls your real mouse and keyboard, so press Shift+P if you need it to stop.

## How to set up MSMD

1. Run the install command in the terminal.

   **Windows** (10 or 11): open PowerShell and paste

   ```
   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Yuvi42bit/msmd-ai/main/install.ps1 | iex"
   ```

   **Mac**: coming soon!

2. Run it with `msmd`. The first time, it asks for an API key from
   [openrouter.ai](https://openrouter.ai/settings/keys). You must have money in your
   [OpenRouter balance](https://openrouter.ai/settings/credits).

3. Enjoy!
