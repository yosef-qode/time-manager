"""When the app asks "still studying?", and the three times it must not."""

import pytest

from app.core.study.idle_prompt import (IDLE_PROMPT_SECONDS, idle_decision)


def test_ten_minutes_of_quiet_is_the_default():
    assert IDLE_PROMPT_SECONDS == 600
    assert idle_decision(idle_seconds=599, sitting_elapsed_seconds=1800).ask is False
    decision = idle_decision(idle_seconds=600, sitting_elapsed_seconds=1800)
    assert decision.ask is True and decision.reason == "quiet"


def test_the_first_minute_of_a_sitting_is_never_questioned():
    decision = idle_decision(idle_seconds=900, sitting_elapsed_seconds=59)
    assert decision.ask is False and decision.reason == "first_minute"
    # One second later, long quiet does count.
    assert idle_decision(idle_seconds=900, sitting_elapsed_seconds=60).ask is True


def test_typing_is_presence_even_with_a_still_mouse():
    decision = idle_decision(idle_seconds=900, sitting_elapsed_seconds=1800,
                             typing_recently=True)
    assert decision.ask is False and decision.reason == "typing"


def test_it_asks_once_per_quiet_stretch():
    decision = idle_decision(idle_seconds=900, sitting_elapsed_seconds=1800,
                             already_asked=True)
    assert decision.ask is False and decision.reason == "already_asked"


def test_zero_turns_the_question_off():
    decision = idle_decision(idle_seconds=99999, sitting_elapsed_seconds=99999,
                             prompt_after_seconds=0)
    assert decision.ask is False and decision.reason == "off"


def test_a_truthy_decision_reads_as_a_yes():
    assert bool(idle_decision(idle_seconds=700, sitting_elapsed_seconds=700))
    assert not bool(idle_decision(idle_seconds=1, sitting_elapsed_seconds=700))


def test_the_prompt_pauses_by_default_and_asks_once(qapp):
    from app.ui.qt.still_studying import StillStudyingPrompt

    prompt = StillStudyingPrompt(quiet_minutes=10, seconds_left=3)
    try:
        assert prompt.pause_button.isDefault() is True
        assert prompt.still_button.isDefault() is False
        assert prompt.accepted_by_user is False
        # The countdown ends in a pause, not in silence.
        for _ in range(4):
            prompt._tick()
        assert prompt.result() == 0  # rejected
        assert prompt.accepted_by_user is False
    finally:
        prompt.close()


def test_answering_yes_keeps_the_sitting_running(qapp):
    from app.ui.qt.still_studying import StillStudyingPrompt

    prompt = StillStudyingPrompt(seconds_left=30)
    try:
        prompt._answered_yes()
        assert prompt.accepted_by_user is True
        assert prompt.result() == 1  # accepted
    finally:
        prompt.close()
