"""The "still studying?" question: when to ask it, and when never to.

A sitting that pauses the moment the mouse stops moving punishes reading a
printed page, thinking, or a phone call. The old default was two minutes of no
input, which is shorter than a single page of a book. So:

* ten minutes of real quiet is the default before the app asks anything,
* the first minute of a sitting is never questioned - he is settling in, and a
  prompt there reads as the app nagging before he has started,
* recent typing counts as presence: a keystroke is a person, even if the mouse
  has not moved, so a prompt never interrupts him mid-sentence,
* the question is asked once per quiet stretch, and an unanswered question
  pauses the sitting rather than leaving it running.

This module is the rule only: no Qt, no database, no clock of its own. The
runner calls it and does the asking.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Ten minutes of real quiet before the app asks whether he is still there.
IDLE_PROMPT_SECONDS = 600
#: The first minute of a sitting is never questioned.
FIRST_MINUTE_SECONDS = 60
#: A keystroke this recent means he is at the machine and working.
TYPING_GRACE_SECONDS = 15

__all__ = ["IDLE_PROMPT_SECONDS", "FIRST_MINUTE_SECONDS", "TYPING_GRACE_SECONDS",
           "IdleDecision", "idle_decision"]


@dataclass(frozen=True)
class IdleDecision:
    """Whether to ask, and the one reason that decided it."""

    ask: bool
    reason: str

    def __bool__(self) -> bool:  # `if idle_decision(...):` reads well
        return self.ask


def idle_decision(
    *,
    idle_seconds: float,
    sitting_elapsed_seconds: float,
    prompt_after_seconds: int = IDLE_PROMPT_SECONDS,
    typing_recently: bool = False,
    already_asked: bool = False,
) -> IdleDecision:
    """Ask, or do not, and say why - in the order the rules matter.

    `idle_seconds` is how long nobody has touched the machine, `sitting_elapsed`
    how long this sitting has been running. A `prompt_after_seconds` of 0 turns
    the question off entirely, which is what "0" means in the settings row.
    """
    if prompt_after_seconds <= 0:
        return IdleDecision(False, "off")
    if sitting_elapsed_seconds < FIRST_MINUTE_SECONDS:
        return IdleDecision(False, "first_minute")
    if typing_recently:
        return IdleDecision(False, "typing")
    if already_asked:
        return IdleDecision(False, "already_asked")
    if idle_seconds >= prompt_after_seconds:
        return IdleDecision(True, "quiet")
    return IdleDecision(False, "not_yet")
