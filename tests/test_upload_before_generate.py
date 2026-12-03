"""Material is usually uploaded before the lab exists. That used to fail with LAB_NOT_FOUND."""

from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient

BODY = {"lab_id": "lab4", "title": "Linked Lists", "learning_objectives": ["Insert a node"], "instructor_id": "prof"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "memory")
    monkeypatch.setenv("LLM_BACKEND", "mock")
    import config

    importlib.reload(config)
    import main

    importlib.reload(main)
    import routers.curriculum as router_module

    monkeypatch.setattr(router_module, "_extract_pdf_text_from_bytes", lambda data, filename: data.decode())
    with TestClient(main.app) as c:
        yield c


def upload(client, name="lecture.pdf", text="Pointers and nodes"):
    return client.post("/curriculum/lab4/upload-material", files={"files": (name, text.encode(), "application/pdf")})


def test_upload_works_before_the_lab_exists(client):
    r = upload(client)
    assert r.status_code == 200, r.text
    assert "when you generate" in r.json()["message"]
    listed = client.get("/curriculum/lab4/files").json()
    assert [f["filename"] for f in listed["files"]] == ["lecture.pdf"]
    assert client.get("/curriculum/lab4").status_code == 404  # uploading does not create a lab


@pytest.mark.parametrize("path", ["/curriculum/generate-spec", "/curriculum/generate"])
def test_the_first_generation_uses_what_was_uploaded(client, path):
    upload(client)
    lab = client.post(path, json=BODY).json()
    assert "Pointers and nodes" in lab["material_content"]


def test_a_file_can_be_removed_before_generating(client):
    upload(client)
    file_id = client.get("/curriculum/lab4/files").json()["files"][0]["file_id"]
    assert client.delete(f"/curriculum/lab4/files/{file_id}").status_code == 200
    assert client.post("/curriculum/generate-spec", json=BODY).json()["material_content"] is None


def test_a_file_of_another_course_cannot_be_removed(client):
    upload(client)
    file_id = client.get("/curriculum/lab4/files").json()["files"][0]["file_id"]
    assert client.delete(f"/curriculum/lab4/files/{file_id}?course_id=other").status_code == 404
