"""What the user is saying right now, for acting on it while they still talk
(see Agent.hear), and what has to wait until they've finished."""

import re

WAIT_REPLY = "..."        # the model's answer when nothing is certain yet
MESSAGE_WORDS = 6         # typing this many words and pressing Enter may send a message
LABEL_CHARS = 40          # longer names are titles and texts, not buttons

_RISKY_LABEL = re.compile(
    r"\b(send|submit|post|publish|share|reply|delete|remove|erase|clear|empty|discard|don't save|"
    r"reset|format|pay|buy|purchase|order|checkout|check out|subscribe|unsubscribe|donate|transfer|"
    r"install|uninstall|confirm|accept|agree|allow|sign out|log out|shut down|restart|call)\b")
_CHANGE_OF_MIND = re.compile(
    r"\b(no|nope|wait|stop|don't|do not|actually|cancel|never mind|nevermind|instead|scratch that|"
    r"i mean|i meant|hold on|not that|sorry)\b")


class Speech:
    """One dictation, from Shift going down until the message is dealt with.
    The dictation thread writes what's heard, the agent thread what it did
    about it."""

    def __init__(self, was_busy=False):
        self.was_busy = was_busy   # the agent was working on something else
        self.text = ""             # the newest words
        self.asked = None          # the words the model was last asked about
        self.final = None          # the whole message, if it's the same words as `asked`
        self.over = False          # the whole message had other words: it's in the inbox
        self.cancelled = False     # there's no message after all
        self.settled = False       # nothing left to do about this dictation
        self.changed_mind = False  # what's being done may not be wanted any more
        self.paused = False        # new words, followed by a pause: they may be everything
        self.waiting = False       # the model has done all it can until there are more words
        self.reply = None          # what it wants to say once the user has finished
        self.acted = False         # it did something already
        self.looks = 0             # times the model was asked again about the same words

    @property
    def talking(self):
        """The user hasn't finished yet."""
        return not (self.final or self.over or self.cancelled or self.settled)


def is_wait(text):
    """True for a reply that only says there's nothing to do yet."""
    return not any(c.isalnum() for c in text)


def changes_mind(before, now):
    """True if the newer words take back what was said before, rather than
    just going on. Speech recognition may still correct the last word."""
    before, now = (re.sub(r"[^\w' ]+", " ", t.casefold().replace("\u2019", "'")).split()
                   for t in (before, now))
    kept = max(0, len(before) - 1)
    return now[:kept] != before[:kept] or bool(_CHANGE_OF_MIND.search(" ".join(now[kept:])))


def is_risky(step, label_at=lambda x, y: ""):
    """True if a step may be hard to undo, so it has to wait until the user has
    finished the sentence ("send it... to Tom, not Tim"). label_at(x, y) is the
    name of the control at a point of the screenshot."""
    tool = step.get("tool")
    if tool == "keypress":
        keys = [str(key).lower() for key in step.get("keys") or []]
        return "enter" in keys or "return" in keys or "delete" in keys or (
            "alt" in keys and "f4" in keys)
    if tool == "type":
        text = str(step.get("text", ""))
        return "\n" in text or bool(step.get("submit")) and (
            len(text.split()) >= MESSAGE_WORDS or text.rstrip().endswith((".", "!", "?")))
    if tool == "click_element":
        label = step.get("name")
    elif tool == "click" and step.get("action") != "drag":
        label = label_at(step.get("x"), step.get("y"))
    else:
        return False
    label = str(label or "").casefold().replace("\u2019", "'")
    return len(label) <= LABEL_CHARS and bool(_RISKY_LABEL.search(label))
