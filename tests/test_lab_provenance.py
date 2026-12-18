"""Each generated version of a lab records which model, instructions and agent file produced it."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from pymongo.errors import WriteError

from models.curriculum import LabMaterial, Rubric
from services import agent_config
from services.llm import ChatLLMClient, MockLLMClient
from services.llm_models import build_client_for_key
from services.provenance import record_generation, sha256

from tests.test_auth import ALICE, app, bearer, client  # noqa: F401  (fixtures)
from tests.test_lab_keys import _approve, _approved_lab


def _lab() -> LabMaterial:
    now = datetime.now(timezone.utc)
    return LabMaterial(
        lab_id="l", course_id="c", title="T", spec_markdown="s", quiz=[], rubric=Rubric(),
        learning_objectives=["o"], agent_instructions="Be brief.", material_content="lecture text",
        generated_at=now, last_updated=now,
    )


def _history(client, course_id, lab_id):
    return client.get(f"/curriculum/{lab_id}", params={"course_id": course_id}, headers=bearer(ALICE)).json()["generation_history"]


def test_each_step_adds_a_record_that_names_the_model_and_hashes_the_inputs(client):
    course_id, lab_id = _approved_lab(client)
    history = _history(client, course_id, lab_id)
    assert [h["action"] for h in history] == ["step:spec"]
    entry = history[0]
    assert (entry["model"], entry["vendor"], entry["key_source"]) == ("mock", "mock", "mock")
    assert entry["agent_files_sha256"] == sha256(agent_config.default_text("curriculum"))
    assert entry["version"] == 1 and entry["feedback"] is None

    _approve(client, course_id, lab_id)
    assert [h["action"] for h in _history(client, course_id, lab_id)] == ["step:spec", "step:rubric", "step:quiz"]


def test_feedback_and_the_new_version_are_recorded(client):
    course_id, lab_id = _approved_lab(client)
    _approve(client, course_id, lab_id)
    r = client.post(
        f"/curriculum/{lab_id}/steps/quiz/generate", params={"course_id": course_id}, headers=bearer(ALICE),
        json={"requested_by": "me", "feedback": "Make question 2 harder"},
    )
    r.raise_for_status()
    last = _history(client, course_id, lab_id)[-1]
    assert last["action"] == "step:quiz" and last["feedback"] == "Make question 2 harder"
    assert last["version"] == r.json()["version"] == 2


def test_regenerating_a_lab_keeps_its_earlier_history(client):
    course_id, lab_id = _approved_lab(client)
    body = {"lab_id": lab_id, "course_id": course_id, "title": "Linked Lists", "learning_objectives": ["Insert"], "instructor_id": "me"}
    client.post("/curriculum/generate", headers=bearer(ALICE), json=body).raise_for_status()
    assert [h["action"] for h in _history(client, course_id, lab_id)] == ["step:spec", "generate"]


def test_the_edited_agent_file_changes_the_hash():
    lab = _lab()
    record_generation(lab, MockLLMClient(), "generate")
    agent_config.activate({"curriculum": agent_config.default_text("curriculum") + "\nExtra rule."})
    try:
        record_generation(lab, MockLLMClient(), "generate")
    finally:
        agent_config.activate({})
    first, second = lab.generation_history
    assert first.agent_files_sha256 != second.agent_files_sha256
    assert first.agent_instructions_sha256 == sha256("Be brief.") and first.material_sha256 == sha256("lecture text")


def test_a_teachers_client_is_recorded_as_theirs_and_the_key_is_not_kept():
    secret = "sk-teacher-secret-123"
    lab = _lab()
    record_generation(lab, build_client_for_key("gpt-6-astra", secret), "generate")
    entry = lab.generation_history[0]
    assert (entry.model, entry.vendor, entry.key_source) == ("gpt-6-astra", "openai", "teacher")
    assert secret not in json.dumps(lab.model_dump(mode="json"))


def test_an_unlabelled_client_is_recorded_as_unknown_not_rejected():
    lab = _lab()
    record_generation(lab, object(), "generate")
    assert lab.generation_history[0].model == "unknown"


def test_a_student_never_sees_the_history(client):
    course_id, lab_id = _approved_lab(client)
    _approve(client, course_id, lab_id)
    from services.lab_ids import lab_key

    lab = client.post("/student/lab", json={"key": lab_key(course_id, lab_id, None)["key"]}).json()
    assert "generation_history" not in lab and "agent_files_sha256" not in json.dumps(lab)


def test_old_labs_without_history_still_load():
    data = _lab().model_dump(mode="json")
    data.pop("generation_history")
    assert LabMaterial(**data).generation_history == []


# ---- a database whose validator predates the field -----------------------------

mongomock = pytest.importorskip("mongomock")


def test_a_lab_is_still_saved_when_the_database_validator_is_old(monkeypatch, caplog):
    from services.storage import MongoStore

    store = MongoStore(uri="", db_name="aied_test", client=mongomock.MongoClient())
    lab = _lab()
    record_generation(lab, MockLLMClient(), "generate")

    real = store._labs.replace_one
    calls = []

    def strict(key, document, **kw):
        calls.append("generation_history" in document)
        if "generation_history" in document:
            raise WriteError("Document failed validation", code=121, details={})
        return real(key, document, **kw)

    monkeypatch.setattr(store._labs, "replace_one", strict)
    store.put(lab)
    assert calls == [True, False]
    saved = store.get("l", "c")
    assert saved.title == "T" and saved.generation_history == []
    assert "init_db.py" in caplog.text


def test_other_write_errors_are_not_swallowed(monkeypatch):
    from services.storage import MongoStore

    store = MongoStore(uri="", db_name="aied_test", client=mongomock.MongoClient())
    monkeypatch.setattr(store._labs, "replace_one", lambda *a, **k: (_ for _ in ()).throw(WriteError("disk", code=2, details={})))
    with pytest.raises(WriteError):
        store.put(_lab())


def test_the_history_round_trips_through_mongo():
    from services.storage import MongoStore

    store = MongoStore(uri="", db_name="aied_test", client=mongomock.MongoClient())
    lab = _lab()
    record_generation(lab, MockLLMClient(), "generate", feedback="x")
    store.put(lab)
    assert store.get("l", "c").generation_history[0].feedback == "x"
