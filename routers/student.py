"""What a student can read with a lab key.

No instructor sign-in: the key the instructor hands out is what gives access. So only
what a student is meant to see is returned, and only once the whole lab is approved.
Expected answers, the rubric and uploaded material never leave through here.

The numbers in the ids are random, which makes a key hard to guess. A key still shows the
instructor and course names; encrypting it is left for a later version.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from services.lab_ids import lab_key

router = APIRouter(prefix="/student", tags=["student"])


class LabKeyRequest(BaseModel):
    key: str = Field(max_length=600)


class StudentQuestion(BaseModel):
    id: str
    type: str
    difficulty: str
    points: int
    question: str


class StudentLab(BaseModel):
    course_id: str
    lab_id: str
    quiz_id: str
    title: str
    version: int
    difficulty: str
    estimated_duration_min: int
    learning_objectives: list[str]
    spec_markdown: str
    quiz: list[StudentQuestion]


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail={"error": {"code": code, "message": message, "agent": "curriculum-designer"}},
    )


@router.post("/lab", response_model=StudentLab)
async def open_lab(body: LabKeyRequest, request: Request) -> StudentLab:
    """The lab a key names. A POST so that keys stay out of URLs and access logs."""
    parts = body.key.split()
    if len(parts) != 4:
        raise _error(422, "BAD_LAB_KEY", "A lab key has four parts. Paste the whole key.")
    _, course_id, lab_id, _ = parts
    material = request.app.state.store.get(lab_id, course_id)
    system = getattr(request.app.state, "system_store", None)
    course = system.get_course(course_id) if system else None
    # Every part has to match, not only the two used to find the lab.
    if material is None or parts != lab_key(course_id, lab_id, course)["key"].split():
        raise _error(404, "LAB_NOT_FOUND", "No lab matches that key. Check it with your instructor.")
    if material.approval_status != "approved":
        raise _error(409, "LAB_NOT_APPROVED", "Your instructor has not finished approving this lab yet.")
    return StudentLab(
        course_id=course_id,
        lab_id=lab_id,
        quiz_id=parts[3],
        title=material.title,
        version=material.version,
        difficulty=material.difficulty,
        estimated_duration_min=material.estimated_duration_min,
        learning_objectives=material.learning_objectives,
        spec_markdown=material.spec_markdown,
        quiz=[
            StudentQuestion(
                id=q.id, type=q.type, difficulty=q.difficulty, points=q.rubric_points, question=q.question,
            )
            for q in material.quiz
        ],
    )
