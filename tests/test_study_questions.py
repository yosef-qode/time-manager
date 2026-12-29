"""Tests for the questions a sitting asks, and the answers it keeps.

Two layers, the same split the reader uses: the parsing and matching is pure
and runs anywhere, and the database round trip proves that re-importing a file
does not move an answer to a different question.
"""

import json

import pytest

from app.core.study.questions import (
    FORMAT,
    Question,
    page_range_from_text,
    parse_questions,
    questions_for_range,
    select_for_sitting,
    subject_matches,
)


def _file(subjects: list[dict]) -> str:
    return json.dumps({"format": FORMAT, "subjects": subjects}, ensure_ascii=False)


# ------------------------------------------------------------------ parsing


def test_one_subject_at_the_top_is_enough() -> None:
    text = json.dumps({
        "format": FORMAT,
        "subject": "فقه",
        "questions": [
            {"pages": "11-20", "q": "ما تعريف الزكاة؟", "a": "إخراج جزء مخصوص"},
            {"q": "ما حكم البيع؟"},
        ],
    }, ensure_ascii=False)
    parsed = parse_questions(text)
    assert parsed.ok
    assert parsed.count == 2
    assert parsed.questions[0].page_from == 11
    assert parsed.questions[0].page_to == 20
    assert parsed.questions[0].answer == "إخراج جزء مخصوص"
    # A question with no range belongs to the whole subject.
    assert parsed.questions[1].page_from is None


def test_several_subjects_in_one_file() -> None:
    parsed = parse_questions(_file([
        {"subject": "فقه", "questions": [{"pages": "1-20", "q": "سؤال"}]},
        {"subject": "منطق", "questions": [{"pages": "١-٤", "q": "سؤال تاني"}]},
    ]))
    assert parsed.ok
    assert [q.subject for q in parsed.questions] == ["فقه", "منطق"]
    assert parsed.questions[1].page_from == 1
    assert parsed.questions[1].page_to == 4


def test_a_file_with_the_wrong_format_is_refused_whole() -> None:
    parsed = parse_questions(json.dumps({"format": "something/else", "subject": "فقه"}))
    assert not parsed.ok
    assert parsed.count == 0
    assert parsed.problems[0].key == "questions.problem.format"


def test_bad_entries_are_named_and_the_rest_are_kept() -> None:
    parsed = parse_questions(_file([{
        "subject": "فقه",
        "questions": [
            {"pages": "11-20", "q": "سؤال"},
            {"pages": "11-20"},
            {"pages": "من 11 لـ 20", "q": "سؤال بردو"},
            "not an object",
        ],
    }]))
    assert parsed.count == 2
    assert [p.key for p in parsed.problems] == [
        "questions.problem.no_text",
        "questions.problem.entry_not_object",
    ]


def test_the_bank_that_ships_with_the_build_is_valid() -> None:
    """The file in assets/ is the app's bank; a broken one must fail here."""
    from app.resources import study_questions_path

    path = study_questions_path()
    if not path.exists():
        pytest.skip("the shipped bank is not in this tree")
    parsed = parse_questions(path.read_text(encoding="utf-8"))
    assert parsed.problems == []
    assert parsed.count >= 300
    assert {"فلسفة", "فقه", "منطق", "خطابة", "شبهات الحديث", "علوم القرآن"} <= {
        q.subject for q in parsed.questions
    }


def test_a_group_without_a_subject_is_a_problem() -> None:
    parsed = parse_questions(_file([{"questions": [{"q": "سؤال"}]}]))
    assert not parsed.ok
    assert parsed.problems[0].key == "questions.problem.no_subject"


# ------------------------------------------------------------- page ranges


@pytest.mark.parametrize("text,expected", [
    ("فقه تسميع ١١-٢٠", (11, 20)),
    ("فقه تسميع 11-20", (11, 20)),
    ("صفحة 11 لصفحة 20", (11, 20)),
    ("مراجعة 21 – 27", (21, 27)),
    ("فقه تسميع 5", None),
    ("تسميع 1-8", (1, 8)),
    ("", None),
])
def test_page_range_from_a_sitting_name(text, expected) -> None:
    assert page_range_from_text(text) == expected


def test_a_range_written_backwards_is_still_a_range() -> None:
    assert page_range_from_text("تسميع 20-11") == (11, 20)


# ----------------------------------------------------------------- matching


def test_subject_names_match_through_the_extra_word() -> None:
    assert subject_matches("فلسفة عامة", "فلسفة")
    assert subject_matches("فقه", "فقه")
    assert not subject_matches("فقه", "منطق")
    # A word that merely starts the same is not the same subject.
    assert not subject_matches("فقه", "فق")


def test_questions_for_range_takes_overlaps_and_unranged() -> None:
    questions = [
        Question("فقه", "q1", 11, 20),
        Question("فقه", "q2", 21, 30),
        Question("فقه", "q3"),          # whole subject
        Question("منطق", "q4", 11, 20),  # other subject
    ]
    picked = questions_for_range(questions, "فقه", 15, 20)
    assert [q.text for q in picked] == ["q1", "q3"]
    # A sitting with no range gets the whole subject rather than nothing.
    assert [q.text for q in questions_for_range(questions, "فقه", None, None)] == [
        "q1", "q2", "q3",
    ]


# --------------------------------------------------------------- database


def test_import_keeps_the_answers_that_stay(tmp_path) -> None:
    from app.database.db import Database

    db = Database(tmp_path / "tm.db").connect()
    try:
        first = json.dumps({
            "format": FORMAT,
            "subject": "فقه",
            "questions": [
                {"pages": "11-20", "q": "سؤال أول", "a": "إجابة"},
                {"pages": "11-20", "q": "سؤال تاني"},
            ],
        }, ensure_ascii=False)
        from app.core.study.questions import parse_questions as parse

        rows = [
            {"page_from": q.page_from, "page_to": q.page_to, "text": q.text, "answer": q.answer}
            for q in parse(first).questions
        ]
        db.replace_study_questions("فقه", rows)
        stored = db.study_questions("فقه")
        assert len(stored) == 2
        first_id = stored[0]["id"]
        db.save_study_answer(
            first_id, "2026-12-29|13:00|فقه|تسميع 11-20", "ما كتبه هو",
            date="2026-12-29", start="13:00", subject="فقه", name="تسميع 11-20",
        )

        # The same two questions, one word changed in the second: the first
        # keeps its row and its answer, the second keeps its id too.
        second = json.dumps({
            "format": FORMAT,
            "subject": "فقه",
            "questions": [
                {"pages": "11-20", "q": "سؤال أول", "a": "إجابة"},
                {"pages": "11-20", "q": "سؤال تاني معدّل"},
            ],
        }, ensure_ascii=False)
        rows = [
            {"page_from": q.page_from, "page_to": q.page_to, "text": q.text, "answer": q.answer}
            for q in parse(second).questions
        ]
        db.replace_study_questions("فقه", rows)
        assert db.study_answers("2026-12-29|13:00|فقه|تسميع 11-20") == {first_id: "ما كتبه هو"}

        # A question the file drops takes its answers with it.
        rows = rows[:1]
        db.replace_study_questions("فقه", rows)
        assert len(db.study_questions("فقه")) == 1
        assert db.study_answers("2026-12-29|13:00|فقه|تسميع 11-20") == {first_id: "ما كتبه هو"}
    finally:
        db.close()


# ------------------------------------------------------------- the sitting


def _many(count: int, subject: str = "فلسفة") -> list:
    return [Question(subject, f"q{i}", 1, 10, id=i + 1) for i in range(count)]


def test_a_sitting_asks_a_short_set_from_a_long_bank() -> None:
    picked = select_for_sitting(_many(65), key="2026-12-30|13:00|فلسفة|تسميع 1-4", limit=10)
    assert len(picked) == 10
    assert len({q.id for q in picked}) == 10


def test_the_same_sitting_draws_the_same_questions() -> None:
    key = "2026-12-30|13:00|فلسفة|تسميع 1-4"
    first = [q.id for q in select_for_sitting(_many(65), key=key, limit=10)]
    again = [q.id for q in select_for_sitting(_many(65), key=key, limit=10)]
    assert first == again


def test_a_different_sitting_draws_a_different_set() -> None:
    a = [q.id for q in select_for_sitting(_many(65), key="sitting-a", limit=10)]
    b = [q.id for q in select_for_sitting(_many(65), key="sitting-b", limit=10)]
    assert a != b


def test_questions_he_already_answered_are_left_for_later() -> None:
    answered = {1, 2, 3, 4, 5}
    picked = select_for_sitting(_many(20), key="s", answered=answered, limit=10)
    assert len(picked) == 10
    assert not ({q.id for q in picked} & answered)


def test_a_bank_that_fits_is_asked_whole() -> None:
    questions = _many(6)
    assert select_for_sitting(questions, key="s", limit=10) == questions


def test_the_window_keeps_the_files_order() -> None:
    picked = select_for_sitting(_many(40), key="s", limit=10)
    assert [q.id for q in picked] == sorted(q.id for q in picked)
