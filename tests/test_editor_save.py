"""The editor's own Save button, driven through the real dialog (1.8.15).

He edited a sitting's start time, pressed Save, and nothing happened: the
dialog stayed open with his numbers in it and no message. The dialog hands its
values to a callback as a dictionary, and the callback passed that dictionary
straight into the service; the service did not take one of the fields, so the
call raised a TypeError inside a button's slot and died there.

The tests in this file drive the dialog the way he does - fill, press Save -
so the seam between the dialog and the service is exercised as one piece.
"""

import json

from datetime import datetime

import pytest


def _today() -> str:
    return datetime.now().date().isoformat()

PLAN = {
    "format": "instinct-study-plan/1",
    "sessions": [
        {
            "name": "فلسفة عامة · صفحة 1",
            "subject": "فلسفة عامة",
            "pdf_path": "فلسفة.pdf",
            "start_time": "13:00",
            "duration_seconds": 3000,
            "recurrence": "ONCE",
            "one_time_date": _today(),
            "allowed_apps": ["timemanagertray.exe"],
            "allowed_domains": [],
            "counted_apps": [],
            "counted_domains": [],
        },
        {
            "name": "فقه · صفحة 1",
            "subject": "فقه",
            "pdf_path": "فقه.pdf",
            "start_time": "14:10",
            "duration_seconds": 3000,
            "recurrence": "ONCE",
            "one_time_date": _today(),
            "allowed_apps": [],
            "allowed_domains": [],
            "counted_apps": [],
            "counted_domains": [],
        },
    ],
}


@pytest.fixture()
def service(tmp_path, qapp):
    from app.core.study.importer import import_study_plan
    from app.service import AgentService

    svc = AgentService(tmp_path / "t.db", concurrency_guard=False, bind_ipc=False)
    svc.start()
    result = import_study_plan(svc.db, json.dumps(PLAN, ensure_ascii=False))
    assert result.ok, [problem.describe() for problem in result.problems]
    yield svc
    svc.stop(backup=False)


def row_named(service, subject):
    return next(item for item in service.study_sessions() if item.subject == subject)


def test_saving_a_new_start_time_through_the_dialog_writes_it(service, qapp):
    """The exact thing he did: 13:00 -> 20:20, press Save."""
    from app.ui.qt.session_editor import SessionEditDialog

    sitting = row_named(service, "فلسفة عامة")
    save = _save_callback(service, sitting.id)

    dialog = SessionEditDialog(sitting, save)
    dialog.show()
    qapp.processEvents()
    dialog.time.setText("20:20")
    dialog.duration.setValue(50)
    from PySide6.QtWidgets import QDialogButtonBox

    dialog.buttons.button(QDialogButtonBox.Save).click()
    qapp.processEvents()

    assert dialog.problems == [], dialog.problems
    assert dialog.result() == SessionEditDialog.Accepted
    saved = row_named(service, "فلسفة عامة")
    assert saved.start_time == "20:20"
    assert saved.duration_seconds == 50 * 60
    assert saved.edited is True


def test_the_dialog_sends_every_field_the_service_takes(service, qapp):
    """No dictionary shape can drift: every key the dialog sends is named."""
    from app.ui.qt.session_editor import SessionEditDialog

    sitting = row_named(service, "فقه")
    values = SessionEditDialog(sitting, lambda sent: []).values()
    accepted = {
        "start_time", "duration_minutes", "name", "allowed_apps",
        "allowed_domains", "website_policy", "repeat", "weekdays",
    }
    assert set(values) == accepted
    # And the callback passes each of them on by name, which is what makes a
    # field the service does not take an error in this test.
    dialog = SessionEditDialog(sitting, _save_callback(service, sitting.id))
    assert dialog._on_save(values) == []


def test_a_website_policy_change_is_stored(service, qapp):
    from app.ui.qt.session_editor import SessionEditDialog

    sitting = row_named(service, "فقه")
    dialog = SessionEditDialog(sitting, _save_callback(service, sitting.id))
    dialog.website_policy.setCurrentData("open")
    assert dialog.website_policy.currentData() == "open"

    dialog._save()
    assert dialog.result() == SessionEditDialog.Accepted
    assert row_named(service, "فقه").website_policy == "open"


def test_a_crashing_save_shows_a_problem_instead_of_nothing(service, qapp):
    """A slot that raises must never look like a button that does nothing."""
    from app.ui.qt.session_editor import SessionEditDialog

    sitting = row_named(service, "فقه")

    def explode(values):
        raise TypeError("update_study_session() got an unexpected keyword argument")

    dialog = SessionEditDialog(sitting, explode)
    dialog.show()
    qapp.processEvents()
    dialog.time.setText("21:00")
    dialog._save()
    qapp.processEvents()

    assert dialog.result() != SessionEditDialog.Accepted
    assert dialog.problems == ["study.problem.save_failed"]
    assert dialog.message.text()  # and he can see it
    assert dialog.isVisible()


def test_the_page_shows_the_new_time_after_the_edit(service, qapp):
    """The row on the sessions page, after the refresh the window does."""
    from app.ui.viewmodel import sessions_view

    sitting = row_named(service, "فلسفة عامة")
    save = _save_callback(service, sitting.id)
    save({
        "start_time": "20:20", "duration_minutes": 50, "name": sitting.name,
        "allowed_apps": list(sitting.allowed_apps),
        "allowed_domains": list(sitting.allowed_domains),
        "website_policy": sitting.website_policy,
        "repeat": "once", "weekdays": [],
    })
    view = sessions_view(service.snapshot())
    titles = [row.time_label for row in list(view.today) + list(view.upcoming)]
    assert any("20:20" in title for title in titles), titles


def _save_callback(service, session_id):
    """MainWindow's own callback, borrowed rather than re-typed."""
    from app.ui.qt.main_window import MainWindow

    return MainWindow._study_save_callback(_Stub(service), session_id)


class _Stub:
    def __init__(self, service):
        self.service = service
