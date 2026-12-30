"""How MSMD looks in the terminal: a full-window chat, in brown, blue and yellow,
made with Textual (https://textual.textualize.io).

The monkey, the model and its tier stay at the top, the chat scrolls in the
middle, and the box to type in stays at the bottom. This file only draws and
passes on what the user types; the Console in main.py decides what to show.

Other threads never touch the app: they put things in Console.events, and
ChatApp.tick() draws them.
"""

import queue
import re
import time
import unicodedata

from rich.text import Text
from textual import events
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Static

from . import __version__, mascot

BLUE, YELLOW, BROWN, TAN = "#5dade2", "#ffd60a", "#a06937", "#d0a573"
DOTS = ("●    ", "● ●  ", "● ● ●")      # the "typing" dots while MSMD works
HINT = "Shift+P pause  ·  hold Shift to talk  ·  click MSMD to show or hide its steps  ·  /help"
PLACEHOLDER = "Message MSMD"


def clean(text):
    """Without control characters, which could move the cursor or change colors."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(text)).expandtabs(4)
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) != "Cc")


def label(text, color=None, classes=None):
    """Text exactly as it is: "[...]" in it isn't formatting."""
    widget = Static(clean(text), markup=False, classes=classes)
    if color:
        widget.styles.color = color
    return widget


def draw_sprite(grid):
    """A mascot frame as text. Each character shows two pixels, one above the other."""
    picture = Text(no_wrap=True)
    for y in range(0, mascot.HEIGHT, 2):
        for top, bottom in zip(grid[y], grid[y + 1]):
            if top == bottom == ".":
                picture.append(" ")
            elif top == ".":
                picture.append("▄", mascot.PALETTE[bottom])
            else:
                on = "" if bottom == "." else f" on {mascot.PALETTE[bottom]}"
                picture.append("▀", mascot.PALETTE[top] + on)
        picture.append("\n")
    picture.right_crop(1)
    return picture


class Monkey(Static):
    """The pop-up's monkey, with the same animations."""

    PICTURES = {state: [(draw_sprite(grid), ms / 1000) for grid, ms in frames]
                for state, frames in mascot.ANIMATIONS.items()}

    def __init__(self):
        super().__init__(id="monkey")
        self.state = None
        self.frame = 0
        self.until = 0.0      # when the next frame is due

    def animate_as(self, state):
        now = time.monotonic()
        if state != self.state:
            self.state, self.frame = state, 0
        elif now < self.until or len(self.PICTURES[state]) == 1:
            return
        else:
            self.frame = (self.frame + 1) % len(self.PICTURES[state])
        picture, seconds = self.PICTURES[state][self.frame]
        self.until = now + seconds
        self.update(picture)


class Name(Static):
    """The yellow "MSMD" over its answer: click it to show or hide what it did."""

    def on_click(self):
        self.parent.toggle()


class Entry(Vertical):
    """One entry in the chat."""


class Task(Entry):
    """What MSMD did and said for one message."""

    def __init__(self):
        self.name_line = Name("", markup=False, classes="name")
        self.steps = Vertical(classes="steps empty")
        self.count = 0            # actions done
        self.answer = None        # its last message: the answer, unless it goes on working
        super().__init__(self.name_line, self.steps)
        self._draw_name()

    def _draw_name(self):
        text = Text("● MSMD", f"bold {YELLOW}")
        if self.steps.children or self.count:
            steps = f"{self.count} step{'' if self.count == 1 else 's'}" if self.count else "details"
            text.append(f"  {'▼ hide' if self.steps.display else '► show'} {steps}", BROWN)
        self.name_line.update(text)

    def toggle(self):
        if self.count or self.steps.children:
            self.steps.display = not self.steps.display
            self._draw_name()

    def _add_step(self, widget):
        """Add to the part that can be hidden."""
        self._keep_working()
        self.steps.remove_class("empty")
        self.steps.mount(widget)

    def _keep_working(self):
        """It said something and then carried on: that wasn't the answer yet."""
        if self.answer:
            text, self.answer = self.answer, None
            text.remove()
            self.steps.remove_class("empty")
            self.steps.mount(label(text.said))

    def action(self, text):
        self._add_step(label("└ " + text, TAN))
        self.count += 1
        self._draw_name()

    def note(self, text):
        self._add_step(label("· " + text, TAN))
        self._draw_name()

    def reply(self, text, final):
        if not final:
            self._add_step(label(text))
            self._draw_name()
            return
        self._keep_working()
        self.answer = label(text, classes="answer")
        self.answer.said = text
        self.mount(self.answer)

    def done(self, time_taken):
        if not self.answer:
            self.mount(label("Task done"))
        self.mount(label(f"Done in {time_taken}", BROWN))


class ChatApp(App):
    ENABLE_COMMAND_PALETTE = False
    VERTICAL_BREAKPOINTS = [(0, "-short"), (24, "-tall")]     # a small window: no monkey
    BINDINGS = [
        Binding("ctrl+c", "copy_or_quit", priority=True),
        Binding("ctrl+q", "leave", priority=True),
        Binding("escape", "cancel", priority=True),
        Binding("pageup", "scroll_chat(-1)", priority=True),
        Binding("pagedown", "scroll_chat(1)", priority=True),
    ]
    CSS = f"""
    Screen {{ background: #0c0c0c; color: #e8e8e8; }}
    #top {{ height: 9; padding: 0 2; }}
    #monkey {{ width: 23; }}
    #about {{ padding-top: 2; height: auto; }}
    .-short #top {{ height: 1; }}
    .-short #monkey {{ display: none; }}
    .-short #about {{ padding-top: 0; }}
    #chat {{ height: 1fr; padding: 0 2; background: #0c0c0c;
             scrollbar-size-vertical: 1; scrollbar-color: {BROWN}; scrollbar-background: #0c0c0c;
             scrollbar-color-hover: {TAN}; scrollbar-color-active: {YELLOW};
             scrollbar-background-hover: #0c0c0c; scrollbar-background-active: #0c0c0c; }}
    Entry {{ height: auto; border-top: solid {TAN}; padding: 0 1; }}
    Entry Static {{ height: auto; }}
    .you {{ align-horizontal: right; }}
    .you Static {{ width: auto; max-width: 75%; color: {BLUE}; }}
    .name {{ width: auto; }}
    .name:hover {{ background: #2a2118; }}
    .steps {{ height: auto; padding-left: 2; }}
    Task > Static {{ padding-left: 2; }}
    Task > .name {{ padding-left: 0; }}
    .steps {{ margin-bottom: 1; }}
    .empty {{ display: none; }}
    #status {{ height: 1; padding: 0 3; margin-top: 1; }}
    #frame {{ border: round {BROWN}; height: 3; margin: 0 1; padding: 0 1; }}
    #frame Static {{ width: 2; color: {YELLOW}; text-style: bold; }}
    #box, #box:focus {{ border: none; height: 1; width: 1fr; padding: 0;
                       background: #0c0c0c; background-tint: transparent; }}
    #box > .input--placeholder {{ color: {BROWN}; }}
    #box > .input--cursor {{ background: {YELLOW}; color: #0c0c0c; text-style: none; }}
    #hint {{ height: 1; padding: 0 3; color: {BROWN}; }}
    """

    def __init__(self, bot):
        super().__init__()
        self.bot = bot
        self.current = None          # the Task that MSMD's actions and answers go into
        self.questions = None     # the entry for /model's or /tier's questions
        self.shown = {}           # what the changing lines say now

    def compose(self):
        yield Horizontal(Monkey(), Static(id="about"), id="top")
        chat = VerticalScroll(id="chat")
        chat.can_focus = False    # typing always goes to the box
        yield chat
        yield Static(id="status")
        yield Horizontal(Static("›"), Input(placeholder=PLACEHOLDER, id="box"), id="frame")
        yield Static(HINT, id="hint", markup=False)

    async def on_mount(self):
        self.chat = self.query_one("#chat")
        self.box = self.query_one("#box")
        self.monkey = self.query_one(Monkey)
        self.box.focus()
        await self.tick()
        self.set_interval(0.05, self.tick)

    # --- drawing ---
    async def tick(self):
        """Draw what other threads reported, and move what moves."""
        bot = self.bot
        if not bot.running:
            self.exit()
            return
        while True:
            try:
                what, args = bot.events.get_nowait()
            except queue.Empty:
                break
            await getattr(self, "show_" + what)(*args)
        # Stay at the newest message, unless the user scrolls up. Not before the
        # chat fills the window: Textual would push it down to the bottom.
        if (self.chat.max_scroll_y > 0) != self.chat.is_anchored:
            self.chat.anchor(not self.chat.is_anchored)
            if not self.chat.is_anchored:
                self.chat.scroll_y = 0
        if not self.box.has_focus:
            self.box.focus()

        key, status, dots = bot.status()
        self.monkey.animate_as(mascot.FOR_STATUS[key])
        line = Text(no_wrap=True, overflow="ellipsis")
        if dots:
            line.append(DOTS[int(time.monotonic() * 2.5) % len(DOTS)] + "  ", YELLOW)
        line.append(clean(status), TAN)
        self._set("#status", line)

        model, tier = bot.model()
        about = Text(no_wrap=True, overflow="ellipsis")
        about.append("MSMD", f"bold {YELLOW}").append(f"  {__version__}", BROWN)
        about.append("  " if self.size.height < 24 else "\nMonkey See Monkey Do\n\n", TAN)
        about.append(clean(model), BLUE).append(f"  {clean(tier)}", BROWN)
        self._set("#about", about)

    def _set(self, selector, text):
        """Update a line only if it changed."""
        if self.shown.get(selector) != (text.plain):
            self.shown[selector] = text.plain
            self.query_one(selector).update(text)

    def _entry(self, *widgets, classes=None):
        self.chat.mount(Entry(*widgets, classes=classes))

    async def _current(self):
        if self.current is None:
            self.current = Task()
            await self.chat.mount(self.current)   # it must be there before anything goes into it
        return self.current

    # Each of these draws one kind of event from Console.show().
    async def show_user(self, text):
        self.current = None
        self._entry(label(text), classes="you")
        if self.chat.is_anchored:
            self.chat.anchor()    # you sent something: go back to the newest message

    async def show_action(self, text):
        (await self._current()).action(text)

    async def show_reply(self, text, final):
        (await self._current()).reply(text, final)

    async def show_done(self, time_taken):
        (await self._current()).done(time_taken)
        self.current = None

    async def show_note(self, text, important):
        text = clean(text).strip()
        if text.startswith("[") and text.endswith("]"):
            text = text[1:-1]
        if important:             # stays visible when the steps are hidden
            where = self.current or self.chat
            where.mount(label("! " + text, YELLOW) if self.current else Entry(label("! " + text, YELLOW)))
        elif self.current:
            self.current.note(text)
        else:
            self._entry(label("· " + text, TAN))

    async def show_help(self, text):
        self._entry(label(text, TAN))

    async def show_said(self, text):
        """Something /model or /tier says."""
        if self.questions is None:
            self.questions = Entry()
            await self.chat.mount(self.questions)
        self.questions.mount(label(text, TAN))

    async def show_answered(self, text):
        self.questions.mount(label("› " + text, BLUE))

    async def show_asking(self, prompt):
        await self.show_said(prompt)
        self.box.placeholder = "Type your answer (Esc to cancel)"
        self.box.value = ""

    async def show_asked(self, summary):
        """The questions are over: show only `summary` instead, if there is one."""
        if summary:
            if self.questions is not None:
                await self.questions.remove_children()
            await self.show_said(summary)
        self.questions = None
        self.box.placeholder = PLACEHOLDER

    async def show_remove_pause_key(self):
        """The "p" of Shift+P got into the box: take it out."""
        if self.box.value in ("p", "P"):
            self.box.value = ""

    # --- typing ---
    async def on_event(self, event):
        if isinstance(event, (events.Key, events.Paste)) and self.bot.ignore_keys():
            return                # the bot is pressing keys; don't treat them as the user's
        if isinstance(event, events.Key) and event.character:
            if event.character in "pP" and self.bot.is_pause_key(self.box.value):
                return
            if event.is_printable:
                self.bot.typed_here()
        if isinstance(event, events.Paste):   # the box has one line, and would drop the others
            event = events.Paste(" ".join(event.text.split("\n")).replace("\r", ""))
        await super().on_event(event)

    def on_input_changed(self, event):
        self.bot.typing_changed(event.value)

    def on_input_submitted(self, event):
        line, self.box.value = event.value, ""
        self.bot.entered(line)

    def action_cancel(self):
        """Esc: throw away the line, or leave the questions if it's empty."""
        if self.box.value:
            self.box.value = ""
        else:
            self.bot.cancel_question()

    def action_copy_or_quit(self):
        """Ctrl+C: copy the selected text. With nothing selected, leave."""
        text = self.screen.get_selected_text() or self.box.selected_text
        if text:
            self.copy_to_clipboard(text)
            self.screen.clear_selection()
        elif not self.bot.cancel_question():
            self.exit()

    def copy_to_clipboard(self, text):
        self.bot.copy(text)

    def action_leave(self):
        self.exit()

    def action_scroll_chat(self, direction):
        if direction < 0:
            self.chat.release_anchor()   # reading back: new messages don't scroll it
            self.chat.scroll_page_up(animate=False)
        else:
            self.chat.scroll_page_down(animate=False, on_complete=self._at_the_end)

    def _at_the_end(self):
        """Back at the newest message: follow new ones again."""
        if self.chat.is_vertical_scroll_end:
            self.chat.anchor()
