"""Schedule import: JSON/CSV parsing, rule matching, and the editor's form.

The file formats are the feature's whole contract (the same ones the Android
app reads), so they are tested directly rather than through the dialogs.
"""

import os

import pytest

from app.core.rules.models import Rule
from app.core.scheduling.schedule_import import (
    ALL_RULES,
    ImportPlan,
    ScheduleImportError,
    describe,
    parse_schedule_document,
    plan_import,
)
from app.core.types import Action, RuleType

CSV_SAMPLE = """rule,day,start,end
Instagram,MON,08:00,12:00
Instagram,MON,16:00,18:00
YouTube,WED,18:00,22:00
"""


def app_rule(name: str, executable: str = "discord.exe") -> Rule:
    return Rule(
        name=name,
        type=RuleType.APPLICATION,
        target=executable,
        executable=executable,
        action=Action.CLOSE,
        daily_limit_seconds=3600,
    )


# ----------------------------------------------------------------------- CSV
def test_csv_groups_rows_into_one_schedule_per_rule():
    schedules = parse_schedule_document(CSV_SAMPLE, "study.csv")
    assert set(schedules) == {"Instagram", "YouTube"}
    instagram = schedules["Instagram"]
    assert instagram.days == frozenset({"MON"})
    assert len(instagram.windows) == 2
    assert instagram.is_active(_dt("2026-11-30", "09:00"))  # Monday morning
    assert not instagram.is_active(_dt("2026-11-30", "13:00"))  # gap between blocks


def test_csv_accepts_semicolons_and_arabic_day_names():
    text = "name;days;from;to\nInstagram;السبت;09:00;13:00\n"
    schedules = parse_schedule_document(text, "arabic.csv")
    assert schedules["Instagram"].days == frozenset({"SAT"})


def test_csv_empty_times_mean_the_whole_day():
    text = "rule,day,start,end\nInstagram,SAT,,\n"
    schedules = parse_schedule_document(text, "whole.csv")
    schedule = schedules["Instagram"]
    assert schedule.windows == ()
    assert schedule.is_active(_dt("2026-11-28", "03:00"))  # Saturday, any hour


def test_csv_star_applies_to_every_rule():
    text = "rule,day,start,end\n*,WEEKDAYS,18:00,22:00\n"
    schedules = parse_schedule_document(text, "all.csv")
    assert ALL_RULES in schedules


# ---------------------------------------------------------------------- JSON
def test_json_named_rules():
    text = """{"version": 1, "rules": {
        "Instagram": {"days": ["MON", "WED"], "windows": [["08:00", "12:00"]]},
        "TikTok": {"days": "EVERYDAY", "windows": []}}}"""
    schedules = parse_schedule_document(text, "timetable.json")
    assert schedules["Instagram"].days == frozenset({"MON", "WED"})
    assert schedules["TikTok"] is None  # every day, all day == no schedule


def test_json_single_schedule_targets_every_rule():
    text = '{"days": "WEEKDAYS", "windows": [["08:00", "10:00"], ["16:00", "18:00"]]}'
    schedules = parse_schedule_document(text, "one.json")
    assert list(schedules) == [ALL_RULES]
    assert len(schedules[ALL_RULES].windows) == 2


def test_json_single_day_name_is_accepted():
    schedules = parse_schedule_document('{"days": "MON"}', "one.json")
    assert schedules[ALL_RULES].days == frozenset({"MON"})


def test_json_rows_list_matches_the_csv_shape():
    text = """[{"rule": "Instagram", "day": "SAT", "start": "09:00", "end": "13:00"},
               {"rule": "*", "days": "WEEKENDS", "start": "20:00", "end": "23:00"}]"""
    schedules = parse_schedule_document(text, "rows.json")
    assert schedules["Instagram"].days == frozenset({"SAT"})
    assert schedules[ALL_RULES].days == frozenset({"SAT", "SUN"})


# -------------------------------------------------------------------- errors
@pytest.mark.parametrize("text,message", [
    ("", "empty"),
    ("   \n  ", "empty"),
    ("rule,day,start,end\nInstagram,FUNDAY,08:00,09:00\n", "unknown day"),
    ("rule,day,start,end\nInstagram,MON,08:00,\n", "both start and end"),
    ('{"days": "MON", "windows": [["08:00", "08:00"]]}', "Empty window"),
    ('{"rules": {}}', "no schedule entries"),
    ('{"rules": {"Instagram": {"days": "WEEKDAYS"', "Invalid JSON"),
])
def test_bad_files_raise_with_a_usable_message(text, message):
    with pytest.raises(ScheduleImportError) as excinfo:
        parse_schedule_document(text, "bad.csv")
    assert message.lower() in str(excinfo.value).lower()


def test_csv_without_headers_is_rejected():
    with pytest.raises(ScheduleImportError):
        parse_schedule_document("Instagram,08:00,12:00\n", "headerless.csv")


# --------------------------------------------------------------------- plans
def test_plan_matches_by_name_case_insensitively_and_by_executable():
    rules = [app_rule("Instagram", "instagram.exe"), app_rule("Discord", "discord.exe")]
    schedules = parse_schedule_document(
        "rule,day,start,end\ninstagram,MON,08:00,12:00\ndiscord.exe,MON,20:00,22:00\n",
        "s.csv",
    )
    plan = plan_import(rules, schedules)
    assert plan.count == 2
    assert plan.unmatched == ()
    assert {rule.name for rule, _ in plan.applied} == {"Instagram", "Discord"}


def test_plan_reports_names_that_do_not_exist():
    rules = [app_rule("Instagram")]
    schedules = parse_schedule_document(
        "rule,day,start,end\nInstagram,MON,08:00,12:00\nSteam,MON,20:00,22:00\n", "s.csv"
    )
    plan = plan_import(rules, schedules)
    assert plan.count == 1
    assert plan.unmatched == ("Steam",)


def test_plan_star_covers_every_rule_and_an_empty_install_is_harmless():
    rules = [app_rule("Instagram"), app_rule("Discord")]
    schedules = parse_schedule_document('{"days": "WEEKENDS"}', "all.json")
    plan = plan_import(rules, schedules)
    assert isinstance(plan, ImportPlan)
    assert plan.every_rule and plan.count == 2
    assert plan_import([], schedules).count == 0


def test_describe_summarises_a_schedule():
    schedules = parse_schedule_document(CSV_SAMPLE, "study.csv")
    assert describe(schedules["YouTube"]) == "WED 18:00-22:00"
    assert describe(None) == "always"


# --------------------------------------------------------------- the editor
def test_rule_editor_loads_every_window_and_saves_them_back(qapp):
    from app.core.scheduling.schedule import parse_schedule
    from app.ui.qt.rule_editor import RuleDialog

    dialog = RuleDialog(None)
    dialog._apply_schedule(parse_schedule(
        {"days": ["MON", "WED"], "windows": [["08:00", "10:00"], ["16:00", "18:00"]]}
    ))
    assert dialog.always.isChecked() is False
    assert dialog.days_combo.currentData() == "CUSTOM"
    assert dialog.day_boxes["MON"].isChecked() and dialog.day_boxes["WED"].isChecked()
    assert len(dialog.window_rows) == 2

    dialog.name.setText("Instagram")
    dialog.target.setText("instagram.exe")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(30)
    payload = dialog._schedule_payload()
    assert payload == {
        "days": ["MON", "WED"],
        "windows": [["08:00", "10:00"], ["16:00", "18:00"]],
    }
    rebuilt = dialog.rule().schedule
    assert rebuilt.days == frozenset({"MON", "WED"})
    assert len(rebuilt.windows) == 2
    dialog.close()


def test_rule_editor_saves_a_weekday_schedule_without_crashing(qapp):
    """The days combo used to be read as text, which raised on every save."""
    from app.ui.qt.rule_editor import RuleDialog

    dialog = RuleDialog(None)
    dialog.name.setText("YouTube")
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(RuleType.WEBSITE))
    dialog.target.setText("youtube.com")
    dialog.daily_enabled.setChecked(True)
    dialog.daily_minutes.setValue(20)
    dialog.always.setChecked(False)
    dialog._select_days("WEEKDAYS")
    dialog.window_enabled.setChecked(True)
    rule = dialog.rule()
    assert rule.schedule.days == frozenset({"MON", "TUE", "WED", "THU", "FRI"})
    assert len(rule.schedule.windows) == 1
    dialog.close()


def test_rule_editor_imports_from_a_file(qapp, tmp_path):
    from app.ui.qt.rule_editor import RuleDialog

    path = tmp_path / "study.csv"
    path.write_text("rule,day,start,end\nInstagram,SAT,09:00,13:00\n", encoding="utf-8")
    dialog = RuleDialog(None)
    dialog.name.setText("Instagram")
    schedules = parse_schedule_document(path.read_text(encoding="utf-8"), os.path.basename(path))
    dialog._apply_schedule(dialog._pick_schedule(schedules))
    assert dialog.days_combo.currentData() == "CUSTOM"
    assert dialog.day_boxes["SAT"].isChecked()
    assert dialog.window_rows[0][1].time().toString("HH:mm") == "09:00"
    dialog.close()


def _dt(day: str, hm: str):
    from datetime import datetime

    return datetime.fromisoformat(f"{day}T{hm}:00").astimezone()
