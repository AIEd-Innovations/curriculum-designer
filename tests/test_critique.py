"""The critique agent: one review of what was just written, and at most one rewrite."""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest
from fastapi.testclient import TestClient

from agents.critique import MAX_ISSUES, CritiqueAgent, build_critique_prompt
from services.llm import LLMError, MockLLMClient

BODY = {
    "lab_id": "lab9",
    "title": "Trees",
    "learning_objectives": ["Traverse a tree"],
    "instructor_id": "prof",
}

WORK = dict(
    objectives=["Traverse a tree"], difficulty="basic", duration_min=60,
    material_weight="balanced", material_content="Lecture 4: trees", agent_instructions=None,
    spec_markdown="# Lab",
)


class Reply:
    def __init__(self, text):
        self.text = text

    async def complete(self, system, user):
        return self.text


def review(text, step="spec"):
    return asyncio.run(CritiqueAgent(Reply(text)).review(step, **WORK))


# ── The agent on its own ─────────────────────────────────────────────────────

def test_prompt_carries_the_material_and_says_what_is_under_review():
    _, user = build_critique_prompt("quiz", **WORK, quiz=[])
    assert "Lecture 4: trees" in user
    assert "Quiz (under review)" in user
    assert "Lab specification (already approved)" in user


def test_strict_material_rule_reaches_the_critic():
    _, user = build_critique_prompt("spec", **{**WORK, "material_weight": "strict"})
    assert "Only concepts found in the lab material" in user


def test_revise_without_any_issue_counts_as_a_pass():
    assert review('{"verdict": "revise", "issues": ["  "]}').verdict == "pass"


def test_issues_are_capped():
    many = json.dumps({"verdict": "revise", "issues": [f"i{n}" for n in range(20)]})
    assert len(review(many).issues) == MAX_ISSUES


@pytest.mark.parametrize("bad", ["not json", '{"verdict": "maybe"}', "[]"])
def test_an_unreadable_reply_is_an_llm_error(bad):
    with pytest.raises(LLMError):
        review(bad)


# ── In the step flow ─────────────────────────────────────────────────────────

class Scripted:
    """The mock model, with a scripted critic and a record of every call."""

    def __init__(self, verdict="revise", fail_review=False, fail_rewrite=False):
        self.inner = MockLLMClient()
        self.verdict, self.fail_review, self.fail_rewrite = verdict, fail_review, fail_rewrite
        self.reviews, self.writes = [], []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def complete(self, system, user):
        self.reviews.append(user)
        if self.fail_review:
            raise LLMError("critic down")
        issues = ["Q1 has the wrong answer"] if self.verdict == "revise" else []
        return json.dumps({"verdict": self.verdict, "issues": issues})

    async def _write(self, step, kwargs):
        self.writes.append((step, kwargs.get("feedback")))
        if self.fail_rewrite and kwargs.get("feedback"):
            raise LLMError("rewrite failed")

    async def generate_spec(self, **kwargs):
        await self._write("spec", kwargs)
        return await self.inner.generate_spec(**kwargs)

    async def generate_quiz(self, **kwargs):
        await self._write("quiz", kwargs)
        return await self.inner.generate_quiz(**kwargs)

    async def generate_rubric(self, **kwargs):
        await self._write("rubric", kwargs)
        return await self.inner.generate_rubric(**kwargs)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "memory")
    monkeypatch.setenv("LLM_BACKEND", "mock")
    monkeypatch.delenv("CRITIQUE_ENABLED", raising=False)
    import config

    importlib.reload(config)
    import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def use(monkeypatch, llm):
    import routers.curriculum as router_module

    monkeypatch.setattr(router_module, "_llm_for", lambda request: llm)
    return llm


def start(client, **extra):
    r = client.post("/curriculum/generate-spec", json={**BODY, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def generate(client, step, **extra):
    r = client.post(f"/curriculum/lab9/steps/{step}/generate", json={"requested_by": "prof", **extra})
    assert r.status_code == 200, r.text
    return r.json()


def approve(client, step):
    assert client.post(f"/curriculum/lab9/steps/{step}/approve", json={"approved_by": "prof"}).status_code == 200


def test_work_that_passes_is_not_rewritten(client, monkeypatch):
    llm = use(monkeypatch, Scripted(verdict="pass"))
    lab = start(client)
    assert lab["critique"] == {"step": "spec", "outcome": "passed", "issues": []}
    assert len(llm.reviews) == 1 and len(llm.writes) == 1


def test_work_sent_back_is_rewritten_exactly_once(client, monkeypatch):
    llm = use(monkeypatch, Scripted())  # would send everything back, every time
    lab = start(client)
    assert lab["critique"]["outcome"] == "revised"
    assert len(llm.reviews) == 1 and len(llm.writes) == 2
    assert "Q1 has the wrong answer" in llm.writes[1][1]
    # the critique is not the instructor's feedback: no version bump, nothing logged
    assert lab["version"] == 1 and lab["feedback_history"] == []


def test_the_critique_is_not_stored_with_the_lab(client, monkeypatch):
    use(monkeypatch, Scripted())
    start(client)
    assert "critique" not in client.get("/curriculum/lab9").json()


def test_quiz_and_rubric_are_each_reviewed_and_rewritten_with_the_draft(client, monkeypatch):
    llm = use(monkeypatch, Scripted())
    start(client)
    approve(client, "spec")
    assert generate(client, "quiz")["critique"]["step"] == "quiz"
    assert "The quiz to revise" in llm.writes[-1][1]
    approve(client, "quiz")
    assert generate(client, "rubric")["critique"]["step"] == "rubric"
    assert "The rubric to revise" in llm.writes[-1][1]
    assert "Rubric (under review)" in llm.reviews[-1]
    assert len(llm.reviews) == 3


@pytest.mark.parametrize("failure", ["fail_review", "fail_rewrite"])
def test_a_failure_still_returns_the_first_draft(client, monkeypatch, failure):
    use(monkeypatch, Scripted(**{failure: True}))
    lab = start(client)
    assert lab["critique"]["outcome"] == "unavailable"
    assert lab["spec_markdown"].startswith("# Lab: Trees")


def test_instructor_feedback_is_never_second_guessed(client, monkeypatch):
    llm = use(monkeypatch, Scripted())
    start(client, critique=False)
    lab = generate(client, "spec", feedback="shorter")
    assert lab["critique"] is None and llm.reviews == []


def test_self_review_replaces_the_critique_on_the_quiz(client, monkeypatch):
    llm = use(monkeypatch, Scripted())
    start(client, critique=False)
    approve(client, "spec")

    async def no_notes(**kwargs):
        return []

    llm.self_review = no_notes
    assert generate(client, "quiz", self_review=True)["critique"] is None
    assert llm.reviews == []


def test_it_can_be_turned_off_for_the_server_and_back_on_for_a_request(client, monkeypatch):
    import config

    llm = use(monkeypatch, Scripted(verdict="pass"))
    monkeypatch.setattr(config.settings, "critique_enabled", False)
    assert start(client)["critique"] is None
    assert start(client, critique=True)["critique"]["outcome"] == "passed"
    assert len(llm.reviews) == 1
