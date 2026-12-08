"""Readable course, lab and quiz ids, and the key an instructor gives students.

Each id starts with the one it belongs to:

    instructor  pkalathas_4821
    course      pkalathas_4821_csc2050_0937
    lab         pkalathas_4821_csc2050_0937_lab_5502
    quiz        pkalathas_4821_csc2050_0937_lab_5502_quiz_7316

The numbers are random, so one id does not give away the next one. The dashboard picks the
lab's number; the quiz's follows from the lab id, so it adds no protection of its own.

Courses and labs made before this keep their old ids, and their keys work the same way.
"""

from __future__ import annotations

import hashlib
import re
import secrets

_COURSE_ID = re.compile(r"^([a-z0-9]+_\d{2,})_[a-z0-9]+_\d{2,}$")


def _part(text: str, fallback: str) -> str:
    """Lower-case letters and digits only: "_" is what separates the parts of an id."""
    return re.sub(r"[^a-z0-9]", "", text.lower())[:20] or fallback


def _unused(taken) -> str:
    """A random four-digit number for which `taken(number)` is false."""
    while True:
        number = f"{secrets.randbelow(10_000):04d}"
        if not taken(number):
            return number


def new_course_id(email: str, instructor_user_id: str, name: str, courses: list[dict]) -> str:
    """An unused course id for this instructor. `courses` is every course there is."""
    who = _part(email.split("@")[0], "instructor")
    numbered = re.compile(rf"^{who}_(\d+)_[a-z0-9]+_\d+$")
    mine: list[str] = []
    others: set[str] = set()
    for course in courses:
        match = numbered.match(course["id"])
        if match is None:
            continue
        if course["instructor_id"] == instructor_user_id:
            mine.append(match[1])
        else:
            others.add(match[1])
    # One number per instructor, so two people with the same name stay apart.
    number = mine[0] if mine else _unused(others.__contains__)
    prefix = f"{who}_{number}_{_part(name, 'course')}_"
    taken = {course["id"] for course in courses}
    return prefix + _unused(lambda section: prefix + section in taken)


def lab_key(course_id: str, lab_id: str, course: dict | None) -> dict[str, str]:
    """The four ids of a lab, and the one string that holds them."""
    match = _COURSE_ID.match(course_id)
    # An older course id does not name its instructor, so the course record does.
    instructor = match[1] if match else (course or {}).get("instructor_id") or "instructor"
    # The same every time without storing it: the lab has one quiz.
    quiz = f"{lab_id}_quiz_{int(hashlib.sha256(lab_id.encode()).hexdigest(), 16) % 10_000:04d}"
    return {
        "instructor_id": instructor,
        "course_id": course_id,
        "lab_id": lab_id,
        "quiz_id": quiz,
        "key": f"{instructor} {course_id} {lab_id} {quiz}",
    }
