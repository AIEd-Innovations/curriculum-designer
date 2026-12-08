"""Readable course, lab and quiz ids, and the key an instructor gives students.

Each id starts with the one it belongs to:

    instructor  pkalathas_01
    course      pkalathas_01_csc2050_01                  (the number is the section)
    lab         pkalathas_01_csc2050_01_lab_01
    quiz        pkalathas_01_csc2050_01_lab_01_quiz_01

Courses and labs made before this keep their old ids, and their keys work the same way.
"""

from __future__ import annotations

import re
from itertools import count

_COURSE_ID = re.compile(r"^([a-z0-9]+_\d{2,})_[a-z0-9]+_\d{2,}$")


def _part(text: str, fallback: str) -> str:
    """Lower-case letters and digits only: "_" is what separates the parts of an id."""
    return re.sub(r"[^a-z0-9]", "", text.lower())[:20] or fallback


def new_course_id(email: str, instructor_user_id: str, name: str, courses: list[dict]) -> str:
    """The next free course id for this instructor. `courses` is every course there is."""
    who = _part(email.split("@")[0], "instructor")
    numbered = re.compile(rf"^{who}_(\d+)_[a-z0-9]+_\d+$")
    mine: list[int] = []
    others: set[int] = set()
    for course in courses:
        match = numbered.match(course["id"])
        if match is None:
            continue
        if course["instructor_id"] == instructor_user_id:
            mine.append(int(match[1]))
        else:
            others.add(int(match[1]))
    # One number per instructor, so two people with the same name stay apart.
    number = min(mine) if mine else next(n for n in count(1) if n not in others)
    prefix = f"{who}_{number:02d}_{_part(name, 'course')}_"
    taken = {course["id"] for course in courses}
    return next(f"{prefix}{n:02d}" for n in count(1) if f"{prefix}{n:02d}" not in taken)


def lab_key(course_id: str, lab_id: str, course: dict | None) -> dict[str, str]:
    """The four ids of a lab, and the one string that holds them."""
    match = _COURSE_ID.match(course_id)
    # An older course id does not name its instructor, so the course record does.
    instructor = match[1] if match else (course or {}).get("instructor_id") or "instructor"
    quiz = f"{lab_id}_quiz_01"
    return {
        "instructor_id": instructor,
        "course_id": course_id,
        "lab_id": lab_id,
        "quiz_id": quiz,
        "key": f"{instructor} {course_id} {lab_id} {quiz}",
    }
