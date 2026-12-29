"""The questions a subject asks after a sitting, and what he answered.

One file, one format (``instinct-study-questions/1``), imported once into the
database. The file is the source he edits; the database is what the app reads,
so a question keeps its identity when the file is re-imported and an answer
never moves to a different question.

A question carries its own page range, so the sitting's own range decides which
questions it gets: a sitting called "تسميع ١١-٢٠" on فقه gets the فقه questions
whose range overlaps 11-20. Nothing here reads the reader, the clock or Qt; the
window and the runner call these functions.

Arabic-Indic digits are read wherever a number is expected, because the plan
and the questions file are written in them: ١١-٢٠ is the range 11-20.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass

__all__ = [
    "FORMAT",
    "Question",
    "QuestionProblem",
    "QuestionImport",
    "parse_questions",
    "page_range_from_text",
    "questions_for_range",
    "select_for_sitting",
    "subject_matches",
]

#: The only format this build reads. A different one is refused with the name
#: it found, never half-read.
FORMAT = "instinct-study-questions/1"

#: Arabic-Indic digits, mapped to the Western ones the database stores.
_DIGITS = {ord("٠") + i: str(i) for i in range(10)}
_DIGITS.update({ord("۰") + i: str(i) for i in range(10)})

#: A page range as it is written in a plan's sitting name or in a question:
#: "11-20", "١١-٢٠", "11 – 20", "11 إلى 20", "صفحة 11 لصفحة 20".
_RANGE = re.compile(
    r"(\d+)\s*(?:-|–|—|ـ|to|إلى|الي|لصفحة|ل)\s*(\d+)"
)
#: A single page written on its own ("صفحة 11").
_SINGLE = re.compile(r"(?:صفحة|page)\s*(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class Question:
    """One question, with the range it covers and its model answer."""

    subject: str
    text: str
    page_from: int | None = None
    page_to: int | None = None
    answer: str = ""
    id: int | None = None

    @property
    def pages(self) -> str:
        """The range as the file writes it, or "" when it covers the subject."""
        if self.page_from is None or self.page_to is None:
            return ""
        if self.page_from == self.page_to:
            return str(self.page_from)
        return f"{self.page_from}-{self.page_to}"


@dataclass(frozen=True)
class QuestionProblem:
    """Why one entry was skipped, in words a person can act on."""

    position: int
    subject: str
    message: str
    key: str = ""


@dataclass
class QuestionImport:
    """What an import did, or would do."""

    questions: list[Question]
    problems: list[QuestionProblem]

    @property
    def ok(self) -> bool:
        return bool(self.questions) and not self.problems

    @property
    def count(self) -> int:
        return len(self.questions)


def _western(text: str) -> str:
    # Tatweel is a drawing character, not part of the word: "لـ 20" is "ل 20",
    # and leaving it in would stop the range from being read at all.
    return str(text).replace("\u0640", "").translate(_DIGITS)


def page_range_from_text(text: str) -> tuple[int, int] | None:
    """The page range written in a sitting's name, or None when it has none.

    "فقه تسميع ١١-٢٠" is the normal shape, and so is "صفحة 11 لصفحة 20". A name
    with one number only is not a range: a question bank keyed on a single page
    would match half the plan by accident, so it is treated as no range.
    """
    if not text:
        return None
    western = _western(str(text))
    found = _RANGE.search(western)
    if not found:
        return None
    first, second = int(found.group(1)), int(found.group(2))
    if first <= 0 or second <= 0:
        return None
    return (min(first, second), max(first, second))


def subject_matches(stored: str, wanted: str) -> bool:
    """Whether a question's subject belongs to the sitting's subject.

    The questions file writes "فلسفة عامة" where the plan writes "فلسفة", so an
    exact match is tried first and a whole-word prefix after it. The reverse is
    allowed too: a plan that says "فقه" gets questions filed under "فقه".
    """
    a = " ".join(str(stored or "").split()).strip()
    b = " ".join(str(wanted or "").split()).strip()
    if not a or not b:
        return False
    if a == b:
        return True
    return a.startswith(b + " ") or b.startswith(a + " ")


def questions_for_range(
    questions: list[Question],
    subject: str,
    page_from: int | None,
    page_to: int | None,
) -> list[Question]:
    """The questions a sitting with this subject and range should ask.

    A question with no range covers its whole subject and is always included.
    A sitting with no range gets the whole subject, because asking nothing
    would be worse than asking everything, and the window says which range it
    could not read.
    """
    out = []
    for question in questions:
        if not subject_matches(question.subject, subject):
            continue
        if question.page_from is None or question.page_to is None:
            out.append(question)
            continue
        if page_from is None or page_to is None:
            out.append(question)
            continue
        # Any overlap counts: a question for 11-20 belongs to a sitting on
        # 15-20 as much as to one on 11-20.
        if question.page_from <= page_to and page_from <= question.page_to:
            out.append(question)
    return out


def _read_range(value: object) -> tuple[int, int] | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        page = int(value)
        return (page, page) if page > 0 else None
    return page_range_from_text(str(value))


def _read_question(
    position: int, subject: str, entry: object
) -> tuple[Question | None, QuestionProblem | None]:
    if not isinstance(entry, dict):
        return None, QuestionProblem(
            position, subject, "the entry is not an object.",
            key="questions.problem.entry_not_object",
        )
    text = str(entry.get("q") or entry.get("text") or "").strip()
    if not text:
        return None, QuestionProblem(
            position, subject, "the question is empty.",
            key="questions.problem.no_text",
        )
    answer = str(entry.get("a") or entry.get("answer") or "").strip()
    pages = _read_range(entry.get("pages"))
    if entry.get("pages") not in (None, "") and pages is None:
        return None, QuestionProblem(
            position, subject, f"the page range {entry.get('pages')!r} is not one.",
            key="questions.problem.bad_pages",
        )
    low, high = (pages if pages else (None, None))
    return Question(
        subject=subject, text=text, page_from=low, page_to=high, answer=answer,
    ), None


def parse_questions(text: str) -> QuestionImport:
    """Read a questions file into questions, or say why it is not one.

    Two shapes are accepted: one subject at the top (``subject`` + ``questions``)
    or several (``subjects``: a list of those objects). Everything else about
    the document is optional, so a file he writes by hand needs nothing but the
    format name and his questions.
    """
    try:
        document = json.loads(text)
    except (TypeError, ValueError) as exc:
        return QuestionImport([], [QuestionProblem(
            0, "", f"the file is not JSON: {exc}", key="questions.problem.json")])
    if not isinstance(document, dict):
        return QuestionImport([], [QuestionProblem(
            0, "", "the file must contain one JSON object.",
            key="questions.problem.not_object")])
    found_format = str(document.get("format") or "")
    if found_format != FORMAT:
        return QuestionImport([], [QuestionProblem(
            0, "", f"this is not a questions file: the format is {found_format or 'missing'}, "
                   f"expected {FORMAT}.",
            key="questions.problem.format")])

    groups: list[tuple[str, object]] = []
    if isinstance(document.get("subjects"), list):
        for item in document["subjects"]:
            if not isinstance(item, dict):
                groups.append(("", item))
                continue
            groups.append((str(item.get("subject") or "").strip(), item.get("questions")))
    else:
        groups.append((
            str(document.get("subject") or "").strip(),
            document.get("questions"),
        ))

    questions: list[Question] = []
    problems: list[QuestionProblem] = []
    position = 0
    for subject, entries in groups:
        if not subject:
            problems.append(QuestionProblem(
                position, "", "a group has no subject.",
                key="questions.problem.no_subject"))
            continue
        if not isinstance(entries, list) or not entries:
            problems.append(QuestionProblem(
                position, subject, "the subject has no questions.",
                key="questions.problem.no_questions"))
            continue
        for entry in entries:
            position += 1
            question, problem = _read_question(position, subject, entry)
            if question is not None:
                questions.append(question)
            if problem is not None:
                problems.append(problem)
    return QuestionImport(questions, problems)


#: How many questions one sitting asks. A sitting covers a few pages of a much
#: larger bank - philosophy alone has 65 questions over ten pages, and a
#: three-page sitting would otherwise ask a third of them - so the sitting
#: draws a short set from everything that matches.
SITTING_QUESTIONS = 10


def select_for_sitting(
    questions: list[Question],
    *,
    key: str = "",
    answered: set[int] | None = None,
    limit: int = SITTING_QUESTIONS,
) -> list[Question]:
    """The handful a sitting actually asks, chosen from everything it matches.

    Two rules make the choice useful rather than random noise:

    * it is stable for one sitting, because the draw is seeded from the
      sitting's own key. Reopening a sitting shows the same questions, so the
      answers he wrote are still attached to the questions he was asked;
    * it prefers questions he has not answered in an earlier sitting, so the
      bank rotates instead of asking the same ten every time.
    """
    if limit <= 0 or len(questions) <= limit:
        return list(questions)
    unseen = [
        question for question in questions
        if question.id is None or not answered or question.id not in answered
    ]
    pool = unseen if len(unseen) >= limit else list(questions)
    chooser = random.Random(str(key) or "sitting")
    picked = chooser.sample(pool, limit)
    # Keep the file's order in the window: a shuffled list reads as a mistake.
    order = {id(question): index for index, question in enumerate(questions)}
    picked.sort(key=lambda question: order.get(id(question), 0))
    return picked
