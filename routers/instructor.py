"""Who is signed in, their courses, and the labs in one of them — issue #16.

These live at the top level, not under `/curriculum`: they are about the caller
and their courses, not about one lab's materials.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request

from auth import current_admin, current_user, owned_course, signed_in_user
from models.instructor import (
    CourseOut,
    CreateCourseRequest,
    LabListResponse,
    LabSummary,
    MeResponse,
    SetRoleRequest,
    UserOut,
)
from services.lab_ids import new_course_id
from services.system import new_course

router = APIRouter(tags=["instructor"])


def _system_store(request: Request):
    system = getattr(request.app.state, "system_store", None)
    if system is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": {
                    "code": "NO_SYSTEM_STORE",
                    "message": "Users and courses are unavailable: no shared database configured.",
                    "agent": "curriculum-designer",
                }
            },
        )
    return system


@router.get("/me", response_model=MeResponse)
async def me(request: Request, user: dict = Depends(signed_in_user)) -> MeResponse:
    """The signed-in instructor and the courses they own.

    First sign-in creates the user; a brand new instructor gets an empty
    course list, not an error.
    """
    system = _system_store(request)
    courses = system.list_courses(instructor_id=user["id"])
    return MeResponse(
        user=UserOut(id=user["id"], email=user["email"], name=user.get("name") or "", role=user.get("role") or "instructor"),
        courses=[CourseOut(id=c["id"], name=c["name"]) for c in courses],
    )


@router.put("/admin/users/role", response_model=UserOut)
async def set_user_role(body: SetRoleRequest, request: Request, admin: dict = Depends(current_admin)) -> UserOut:
    """Give someone a role, by email. Admin only.

    The person does not need to have signed in yet: an admin can add an instructor
    first, and the row is matched to their Microsoft account at their first sign-in.
    An admin cannot change their own role, so the last admin cannot lock everyone out.
    """
    email = body.email.strip().lower()
    role = body.role.strip().lower()
    if role not in ("admin", "instructor", "student"):
        raise HTTPException(status_code=422, detail={"error": {
            "code": "BAD_ROLE", "message": "The role must be admin, instructor or student.", "agent": "curriculum-designer"}})
    if "@" not in email:
        raise HTTPException(status_code=422, detail={"error": {
            "code": "BAD_EMAIL", "message": "Enter the person's email address.", "agent": "curriculum-designer"}})
    system = _system_store(request)
    if not hasattr(system, "update_user_role"):
        raise HTTPException(status_code=503, detail={"error": {
            "code": "ROLE_CHANGE_UNAVAILABLE",
            "message": "This server's shared-database package is too old to change roles. Update aied-db.",
            "agent": "curriculum-designer"}})
    target = system.get_user_by_email(email)
    if target is None:
        target = {"id": str(uuid4()), "email": email, "name": "", "sso_subject": None, "role": role,
                  "created_at": datetime.now(timezone.utc).isoformat()}
        system.insert_user(target)
    else:
        if target["id"] == admin["id"] and role != target.get("role"):
            raise HTTPException(status_code=400, detail={"error": {
                "code": "OWN_ROLE", "message": "You cannot change your own role.", "agent": "curriculum-designer"}})
        system.update_user_role(target["id"], role)
    updated = system.get_user_by_email(email) or {**target, "role": role}
    return UserOut(id=updated["id"], email=updated["email"], name=updated.get("name") or "", role=updated["role"])


@router.post("/courses", response_model=CourseOut, status_code=201)
async def create_course(
    body: CreateCourseRequest, request: Request, user: dict = Depends(current_user),
) -> CourseOut:
    """Create a course owned by the caller. One owner per course."""
    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=422,
            detail={
                "error": {
                    "code": "NAME_REQUIRED",
                    "message": "A course needs a name, for example 'CSC 580'.",
                    "agent": "curriculum-designer",
                }
            },
        )
    system = _system_store(request)
    for attempt in range(3):
        course_id = new_course_id(user["email"], user["id"], name, system.list_courses())
        course = new_course(name=name, instructor_id=user["id"], course_id=course_id)
        try:
            system.insert_course(course)
            break
        except Exception as exc:
            # Someone took that id between the read and the write: pick the next one.
            if type(exc).__name__ != "DuplicateKeyError" or attempt == 2:
                raise
    return CourseOut(id=course["id"], name=course["name"])


@router.get("/courses/{course_id}/labs", response_model=LabListResponse)
async def list_course_labs(
    course_id: str, request: Request, user: dict = Depends(current_user),
) -> LabListResponse:
    """The labs in one of the caller's courses — what the dashboard lists."""
    owned_course(request, user, course_id)
    labs = request.app.state.store.list(course_id)
    return LabListResponse(
        course_id=course_id,
        labs=[
            LabSummary(
                lab_id=m.lab_id,
                course_id=m.course_id,
                title=m.title,
                approval_status=m.approval_status,
                spec_status=m.spec_status,
                quiz_status=m.quiz_status,
                rubric_status=m.rubric_status,
                version=m.version,
                last_updated=m.last_updated,
            )
            for m in sorted(labs, key=lambda m: m.last_updated, reverse=True)
        ],
    )
