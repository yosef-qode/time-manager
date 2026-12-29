"""Whether a launch is running from a different folder than the last one.

The repair itself happens on every launch (see test_update_keeps_shortcuts);
this is only what makes a move worth saying out loud, and the comparison has to
be right or the log fills with moves that are not moves.
"""

from app.core.launch_repair import moved, same_path


def test_a_first_run_is_not_a_move() -> None:
    assert not moved("C:/apps/tm/TimeManagerTray.exe", "")


def test_the_same_folder_spelled_differently_is_not_a_move() -> None:
    assert same_path(r"C:\Users\Q\Apps\TM\TimeManagerTray.exe",
                     r"c:/users/q/apps/tm/timemanagertray.exe")
    assert not moved(r"C:\Users\Q\Apps\TM\TimeManagerTray.exe",
                     r"c:/users/q/apps/tm/timemanagertray.exe")


def test_a_new_folder_is_a_move() -> None:
    assert moved(r"C:\Apps\TM-1.8.26\TimeManagerTray.exe",
                 r"C:\Apps\TM-1.8.25\TimeManagerTray.exe")


def test_trailing_separators_and_spaces_do_not_count() -> None:
    assert same_path("C:/apps/tm/  ", "c:/apps/tm")
