"""Readable ids, the lab key, and what a student can open with it."""

from __future__ import annotations

from services.lab_ids import lab_key, new_course_id

from tests.test_auth import ALICE, BOB, app, bearer, client  # noqa: F401  (fixtures)


def _course(course_id: str, owner: str = "u1") -> dict:
    return {"id": course_id, "instructor_id": owner}


def test_course_ids_count_sections_and_instructors():
    assert new_course_id("pkalathas@calpoly.edu", "u1", "CSC 2050", []) == "pkalathas_01_csc2050_01"
    taken = [_course("pkalathas_01_csc2050_01")]
    # A second section, then a different course: the instructor keeps their number.
    assert new_course_id("pkalathas@calpoly.edu", "u1", "CSC 2050", taken) == "pkalathas_01_csc2050_02"
    assert new_course_id("pkalathas@calpoly.edu", "u1", "CSC 580", taken) == "pkalathas_01_csc580_01"
    # Someone else with the same name gets the next number.
    assert new_course_id("pkalathas@calpoly.edu", "u2", "CSC 2050", taken) == "pkalathas_02_csc2050_01"


def test_id_parts_never_contain_the_separator():
    assert new_course_id("j.t_perey@calpoly.edu", "u1", "Intro: C++ (lab)", []) == "jtperey_01_introclab_01"
    assert new_course_id("@calpoly.edu", "u1", "!!!", []) == "instructor_01_course_01"


def test_lab_key_holds_all_four_ids():
    key = lab_key("pkalathas_01_csc2050_01", "pkalathas_01_csc2050_01_lab_01", None)
    assert key["key"] == (
        "pkalathas_01 pkalathas_01_csc2050_01 pkalathas_01_csc2050_01_lab_01 "
        "pkalathas_01_csc2050_01_lab_01_quiz_01"
    )


def test_an_older_course_takes_the_instructor_from_the_course_record():
    key = lab_key("0b8e2c1a-1111", "lab4", {"instructor_id": "user-9"})
    assert key["key"] == "user-9 0b8e2c1a-1111 lab4 lab4_quiz_01"


def _approved_lab(client, who=ALICE) -> tuple[str, str]:
    headers = bearer(who)
    course_id = client.post("/courses", json={"name": "CSC 2050"}, headers=headers).json()["id"]
    lab_id = f"{course_id}_lab_01"
    client.post("/curriculum/generate-spec", headers=headers, json={
        "lab_id": lab_id, "course_id": course_id, "title": "Linked Lists",
        "learning_objectives": ["Insert a node"], "instructor_id": "me",
    }).raise_for_status()
    return course_id, lab_id


def _approve(client, course_id: str, lab_id: str) -> None:
    headers = bearer(ALICE)
    base = f"/curriculum/{lab_id}/steps"
    q = {"course_id": course_id}
    client.post(f"{base}/spec/approve", params=q, headers=headers, json={"approved_by": "me"}).raise_for_status()
    for step in ("rubric", "quiz"):
        client.post(f"{base}/{step}/generate", params=q, headers=headers, json={"requested_by": "me"}).raise_for_status()
        client.post(f"{base}/{step}/approve", params=q, headers=headers, json={"approved_by": "me"}).raise_for_status()


def test_a_student_opens_an_approved_lab_without_signing_in(client):
    course_id, lab_id = _approved_lab(client)
    assert course_id == "alice_01_csc2050_01"
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]

    early = client.post("/student/lab", json={"key": key})
    assert early.status_code == 409
    assert early.json()["error"]["code"] == "LAB_NOT_APPROVED"

    _approve(client, course_id, lab_id)
    lab = client.post("/student/lab", json={"key": f"  {key}\n"}).json()
    assert lab["title"] == "Linked Lists"
    assert lab["quiz"] and lab["spec_markdown"]
    # Nothing a student should not have.
    assert "rubric" not in lab and "material_content" not in lab
    assert all("expected_answer" not in question for question in lab["quiz"])


def test_a_wrong_or_partial_key_opens_nothing(client):
    course_id, lab_id = _approved_lab(client)
    _approve(client, course_id, lab_id)
    good = lab_key(course_id, lab_id, None)["key"].split()
    for position in range(4):
        parts = list(good)
        parts[position] += "9"
        assert client.post("/student/lab", json={"key": " ".join(parts)}).status_code == 404
    assert client.post("/student/lab", json={"key": " ".join(good[1:3])}).status_code == 422


def test_only_the_owner_can_read_the_key(client):
    course_id, lab_id = _approved_lab(client)
    resp = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(BOB))
    assert resp.status_code == 403
