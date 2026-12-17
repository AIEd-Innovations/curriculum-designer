"""Roles: who may use the instructor dashboard's endpoints (issue #16).

Same forged tokens and memory stores as test_auth.py. Roles are off by default, so
the first test shows nothing changes until `ENFORCE_ROLES` is switched on.
"""

from __future__ import annotations

import pytest

from .test_auth import ALICE, BOB, app, bearer, client  # noqa: F401  (fixtures)

CAROL = ("carol@calpoly.edu", "Carol Chen", "oid-carol")  # listed as admin
DAN = ("dan@calpoly.edu", "Dan Diaz", "oid-dan")  # added by an admin before signing in


@pytest.fixture
def roles(monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "enforce_roles", True)
    monkeypatch.setattr(settings, "admin_emails", "carol@calpoly.edu")
    monkeypatch.setattr(settings, "instructor_emails", "bob@calpoly.edu, Other@calpoly.edu")


def make_course(client, who):
    return client.post("/courses", json={"name": "CSC 580"}, headers=bearer(who))


def test_without_enforcement_everyone_who_signs_in_is_an_instructor(client):
    body = client.get("/me", headers=bearer(ALICE)).json()
    assert body["user"]["role"] == "instructor"
    assert make_course(client, ALICE).status_code == 201


def test_an_unlisted_user_is_a_student_and_cannot_use_the_dashboard(client, roles):
    me = client.get("/me", headers=bearer(ALICE))
    assert me.status_code == 200  # the dashboard can still tell them why
    assert me.json()["user"]["role"] == "student"
    resp = make_course(client, ALICE)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "NOT_AN_INSTRUCTOR"
    assert client.get("/curriculum/lab1", headers=bearer(ALICE)).status_code == 403


def test_a_listed_instructor_can_create_a_course(client, roles):
    assert client.get("/me", headers=bearer(BOB)).json()["user"]["role"] == "instructor"
    assert make_course(client, BOB).status_code == 201


def test_a_listed_admin_is_an_admin_and_an_instructor(client, roles):
    assert client.get("/me", headers=bearer(CAROL)).json()["user"]["role"] == "admin"
    assert make_course(client, CAROL).status_code == 201


def test_an_admin_can_make_a_student_an_instructor(client, roles):
    client.get("/me", headers=bearer(ALICE))
    assert make_course(client, ALICE).status_code == 403
    resp = client.put("/admin/users/role", json={"email": "Alice@calpoly.edu", "role": "instructor"}, headers=bearer(CAROL))
    assert resp.status_code == 200
    assert resp.json()["role"] == "instructor"
    assert make_course(client, ALICE).status_code == 201


def test_only_an_admin_can_change_roles(client, roles):
    for who in (ALICE, BOB):
        resp = client.put("/admin/users/role", json={"email": "alice@calpoly.edu", "role": "admin"}, headers=bearer(who))
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "NOT_AN_ADMIN"
    assert client.get("/me", headers=bearer(ALICE)).json()["user"]["role"] == "student"


def test_a_person_added_before_their_first_sign_in_gets_the_role(client, roles):
    added = client.put("/admin/users/role", json={"email": "dan@calpoly.edu", "role": "instructor"}, headers=bearer(CAROL)).json()
    body = client.get("/me", headers=bearer(DAN)).json()
    assert body["user"]["id"] == added["id"]  # the same row, now linked to their account
    assert body["user"]["role"] == "instructor"
    assert make_course(client, DAN).status_code == 201


def test_an_admin_cannot_change_their_own_role(client, roles):
    resp = client.put("/admin/users/role", json={"email": "carol@calpoly.edu", "role": "student"}, headers=bearer(CAROL))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "OWN_ROLE"
    assert client.get("/me", headers=bearer(CAROL)).json()["user"]["role"] == "admin"


@pytest.mark.parametrize("body, code", [
    ({"email": "alice@calpoly.edu", "role": "owner"}, "BAD_ROLE"),
    ({"email": "not-an-email", "role": "student"}, "BAD_EMAIL"),
])
def test_bad_role_requests_are_422(client, roles, body, code):
    resp = client.put("/admin/users/role", json=body, headers=bearer(CAROL))
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == code


def test_a_demoted_instructor_loses_access_but_keeps_their_course_record(client, roles):
    assert make_course(client, BOB).status_code == 201
    client.put("/admin/users/role", json={"email": "bob@calpoly.edu", "role": "student"}, headers=bearer(CAROL))
    assert make_course(client, BOB).status_code == 403
    assert client.get("/me", headers=bearer(BOB)).json()["courses"]  # still owns it; only access is gone
