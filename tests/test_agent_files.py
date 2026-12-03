"""The instructor can read, edit and reset each agent's whole configuration file."""

from __future__ import annotations

import importlib

import mongomock
import pytest
from fastapi.testclient import TestClient

from services import agent_config
from services.llm import ChatLLMClient

BODY = {"lab_id": "lab9", "title": "Trees", "learning_objectives": ["Traverse a tree"], "instructor_id": "prof"}
URL = "/agent-configs/curriculum"


class Chat:
    """A chat model that records the prompts and answers with a spec."""

    def __init__(self):
        self.calls = []

    async def ainvoke(self, messages):
        self.calls.append((messages[0].content, messages[1].content))

        class Reply:
            content = "# Lab"

        return Reply()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "memory")
    monkeypatch.setenv("LLM_BACKEND", "mock")
    import config

    importlib.reload(config)
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


@pytest.mark.parametrize("agent", agent_config.AGENTS)
def test_the_built_in_files_pass_their_own_checks(agent):
    assert agent_config.problems(agent, agent_config.default_text(agent)) == []


@pytest.mark.parametrize("agent", agent_config.AGENTS)
def test_reading_gives_the_whole_built_in_file(client, agent):
    r = client.get(f"/agent-configs/{agent}").json()
    assert r["content"] == r["default_content"] == agent_config.default_text(agent)
    assert r["customized"] is False


def test_save_then_reset(client):
    text = agent_config.default_text("curriculum").replace("expert CS curriculum designer", "patient lab writer")
    saved = client.put(URL, json={"content": text}).json()
    assert saved["customized"] and "patient lab writer" in saved["content"]
    reset = client.delete(URL).json()
    assert reset["customized"] is False and reset["content"] == reset["default_content"]


def test_an_edit_is_per_course(client):
    text = agent_config.default_text("curriculum") + "\n"
    client.put(f"{URL}?course_id=a", json={"content": text})
    assert client.get(f"{URL}?course_id=a").json()["customized"] is True
    assert client.get(f"{URL}?course_id=b").json()["customized"] is False


@pytest.mark.parametrize("broken, said", [
    (lambda t: t.replace("=== quiz: role ===", ""), "quiz: role"),
    (lambda t: t.replace("Title: ${title}", "Title: none"), "${title}"),
])
def test_saving_a_file_that_lost_something_is_refused(client, broken, said):
    r = client.put(URL, json={"content": broken(agent_config.default_text("curriculum"))})
    assert r.status_code == 422
    assert said in r.json()["error"]["message"]
    assert client.get(URL).json()["customized"] is False


def test_unknown_agent(client):
    assert client.get("/agent-configs/nobody").status_code == 404


def test_generation_uses_the_courses_edited_file_and_only_there(client, monkeypatch):
    import routers.curriculum as router_module

    chat = Chat()
    monkeypatch.setattr(router_module, "_llm_for", lambda request: ChatLLMClient(chat))
    text = agent_config.default_text("curriculum").replace("expert CS curriculum designer", "patient lab writer")
    client.put(f"{URL}?course_id=csc580", json={"content": text})

    client.post("/curriculum/generate-spec", json={**BODY, "critique": False})
    assert "patient lab writer" in chat.calls[-1][0]
    client.post("/curriculum/generate-spec", json={**BODY, "course_id": "other", "critique": False})
    assert "expert CS curriculum designer" in chat.calls[-1][0]


def test_the_mongo_store_writes_one_course_setting():
    collection = mongomock.MongoClient()["aied"]["agent_configs"]
    store = agent_config.MongoConfigStore(collection)
    store.put("curriculum", "c1", "one", "u1")
    store.put("curriculum", "c1", "two", "u1")
    docs = list(collection.find({}, {"_id": 0}))
    assert len(docs) == 1 and docs[0]["value"] == "two"
    assert docs[0]["scope"] == "course" and docs[0]["key"] == "config_file"
    assert {"config_id", "set_by", "updated_at"} <= set(docs[0])
    assert store.get("critique", "c1") is None
    store.delete("curriculum", "c1")
    assert store.get("curriculum", "c1") is None
