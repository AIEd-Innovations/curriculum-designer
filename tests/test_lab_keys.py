"""Readable ids, the lab key, and what a student can open with it."""

from __future__ import annotations

import re

import pytest

from services.lab_ids import lab_key, new_course_id

from tests.test_auth import ALICE, BOB, app, bearer, client  # noqa: F401  (fixtures)


def _course(course_id: str, owner: str = "u1") -> dict:
    return {"id": course_id, "instructor_id": owner}


def test_course_ids_keep_the_instructors_number_and_never_repeat():
    first = new_course_id("pkalathas@calpoly.edu", "u1", "CSC 2050", [])
    assert re.fullmatch(r"pkalathas_\d{4}_csc2050_\d{4}", first)
    number = first.split("_")[1]
    # Another section, then a different course: same instructor number, new course number.
    again = new_course_id("pkalathas@calpoly.edu", "u1", "CSC 2050", [_course(first)])
    assert again != first and again.startswith(f"pkalathas_{number}_csc2050_")
    other = new_course_id("pkalathas@calpoly.edu", "u1", "CSC 580", [_course(first)])
    assert other.startswith(f"pkalathas_{number}_csc580_")
    # Someone else with the same name does not share the number.
    theirs = new_course_id("pkalathas@calpoly.edu", "u2", "CSC 2050", [_course(first)])
    assert theirs.split("_")[1] != number


def test_numbers_are_random_not_counted(monkeypatch):
    rolls = iter([4821, 937])
    monkeypatch.setattr("services.lab_ids.secrets.randbelow", lambda _limit: next(rolls))
    assert new_course_id("pkalathas@calpoly.edu", "u1", "CSC 2050", []) == "pkalathas_4821_csc2050_0937"


def test_id_parts_never_contain_the_separator():
    assert re.fullmatch(r"jtperey_\d{4}_introclab_\d{4}", new_course_id("j.t_perey@calpoly.edu", "u1", "Intro: C++ (lab)", []))
    assert re.fullmatch(r"instructor_\d{4}_course_\d{4}", new_course_id("@calpoly.edu", "u1", "!!!", []))


def test_lab_key_holds_all_four_ids():
    course, lab = "pkalathas_4821_csc2050_0937", "pkalathas_4821_csc2050_0937_lab_5502"
    key = lab_key(course, lab, None)
    assert key["key"] == f"pkalathas_4821 {course} {lab} {key['quiz_id']}"
    assert re.fullmatch(rf"{lab}_quiz_\d{{4}}", key["quiz_id"])
    # Stable: students are given it once.
    assert lab_key(course, lab, None) == key


def test_an_older_course_takes_the_instructor_from_the_course_record():
    key = lab_key("0b8e2c1a-1111", "lab4", {"instructor_id": "user-9"})
    assert key["key"] == f"user-9 0b8e2c1a-1111 lab4 {key['quiz_id']}"


def _approved_lab(client, who=ALICE) -> tuple[str, str]:
    headers = bearer(who)
    course_id = client.post("/courses", json={"name": "CSC 2050"}, headers=headers).json()["id"]
    lab_id = f"{course_id}_lab_5502"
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
    assert re.fullmatch(r"alice_\d{4}_csc2050_\d{4}", course_id)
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


# ── Lecture material: the files an instructor shares with students ────────────

def _upload(client, course_id, lab_id, name, text, share, who=ALICE):
    return client.post(
        f"/curriculum/{lab_id}/upload-material", params={"course_id": course_id}, headers=bearer(who),
        files={"files": (name, text.encode(), "application/pdf")}, data={"share_with_students": str(share).lower()},
    )


@pytest.fixture
def pdf_text(monkeypatch):
    import routers.curriculum as router_module

    monkeypatch.setattr(router_module, "_extract_pdf_text_from_bytes", lambda data, filename: data.decode())


def test_a_student_gets_only_the_files_the_instructor_shared(client, pdf_text):
    course_id, lab_id = _approved_lab(client)
    assert _upload(client, course_id, lab_id, "notes.pdf", "Pointers hold addresses.", share=True).status_code == 200
    assert _upload(client, course_id, lab_id, "answer.pdf", "SECRET reference solution", share=False).status_code == 200
    _approve(client, course_id, lab_id)
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]

    resp = client.post("/student/materials", json={"key": key})
    assert resp.status_code == 200
    body = resp.json()
    assert [f["filename"] for f in body["files"]] == ["notes.pdf"]
    assert body["files"][0]["text"] == "Pointers hold addresses."
    assert "SECRET" not in resp.text and body["truncated"] is False


def test_nothing_is_shared_until_the_instructor_says_so(client, pdf_text):
    course_id, lab_id = _approved_lab(client)
    _upload(client, course_id, lab_id, "answer.pdf", "SECRET", share=False)
    _approve(client, course_id, lab_id)
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]
    assert client.post("/student/materials", json={"key": key}).json()["files"] == []


def test_lecture_material_needs_the_key_and_an_approved_lab(client, pdf_text):
    course_id, lab_id = _approved_lab(client)
    _upload(client, course_id, lab_id, "notes.pdf", "notes", share=True)
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]
    assert client.post("/student/materials", json={"key": key}).status_code == 409  # not approved yet
    _approve(client, course_id, lab_id)
    parts = key.split()
    parts[2] += "9"
    assert client.post("/student/materials", json={"key": " ".join(parts)}).status_code == 404
    assert client.post("/student/materials", json={"key": "one two"}).status_code == 422


def test_the_instructor_can_change_what_is_shared_and_only_for_their_own_course(client, pdf_text):
    course_id, lab_id = _approved_lab(client)
    _upload(client, course_id, lab_id, "notes.pdf", "notes", share=False)
    listed = client.get(f"/curriculum/{lab_id}/files", params={"course_id": course_id}, headers=bearer(ALICE)).json()
    file_id = listed["files"][0]["file_id"]
    assert listed["files"][0]["share_with_students"] is False

    url = f"/curriculum/{lab_id}/files/{file_id}/sharing"
    assert client.put(url, params={"course_id": course_id}, headers=bearer(BOB), json={"share_with_students": True}).status_code == 403
    assert client.put(url, params={"course_id": course_id}, headers=bearer(ALICE), json={"share_with_students": True}).json()["share_with_students"] is True
    assert client.put(f"/curriculum/{lab_id}/files/nope/sharing", params={"course_id": course_id}, headers=bearer(ALICE),
                      json={"share_with_students": True}).status_code == 404

    _approve(client, course_id, lab_id)
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]
    assert len(client.post("/student/materials", json={"key": key}).json()["files"]) == 1
    client.put(url, params={"course_id": course_id}, headers=bearer(ALICE), json={"share_with_students": False})
    assert client.post("/student/materials", json={"key": key}).json()["files"] == []


def test_a_very_long_shared_file_is_cut_and_marked(client, pdf_text, monkeypatch):
    import routers.student as student

    monkeypatch.setattr(student, "MAX_LECTURE_CHARS", 10)
    course_id, lab_id = _approved_lab(client)
    _upload(client, course_id, lab_id, "long.pdf", "0123456789ABCDEF", share=True)
    _approve(client, course_id, lab_id)
    key = client.get(f"/curriculum/{lab_id}/key", params={"course_id": course_id}, headers=bearer(ALICE)).json()["key"]
    body = client.post("/student/materials", json={"key": key}).json()
    assert body["files"][0]["text"] == "0123456789" and body["truncated"] is True
