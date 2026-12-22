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


def _service(tmp_path):
    from app.core.clock import FakeClock
    from app.service import AgentService
    from app.testing.fakes import FakeProcessController
    service = AgentService(tmp_path / "tm.db", clock=FakeClock(),
                           source=FakeProcessController(None))
    service.start_background()
    return service


def test_the_service_hands_the_question_to_whoever_is_listening(qapp, tmp_path):
    service = _service(tmp_path)
    try:
        seen = []
        service.on_quiet_prompt = lambda active, quiet: seen.append(quiet)
        service._quiet_asker(object(), 600)
        assert seen == [600]
        # Nobody listening: the asker must stay silent, not raise, because the
        # runner then falls back to pausing on its own.
        service.on_quiet_prompt = None
        service._quiet_asker(object(), 600)
    finally:
        service.stop()


def test_the_window_registers_itself_as_the_asker(qapp, tmp_path):
    from app.ui.qt.main_window import MainWindow

    service = _service(tmp_path)
    try:
        window = MainWindow(service, tray=None)
        try:
            assert service.on_quiet_prompt is not None
            assert window._still_studying is None
        finally:
            window.close()
    finally:
        service.stop()
