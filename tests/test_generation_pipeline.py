"""The generation pipeline: the order of steps and the single retry, without LangGraph."""
import asyncio

from graphs.generation import build_generation_graph
from models.curriculum import GenerateRequest


class Recorder:
    """A client that records calls and reports review notes for the first `flawed` reviews."""

    def __init__(self, flawed=0):
        self.calls, self.flawed, self.feedbacks = [], flawed, []

    async def generate_spec(self, **kw):
        self.calls.append("spec"); return "# spec"

    async def generate_quiz(self, **kw):
        self.calls.append("quiz"); self.feedbacks.append(kw.get("feedback")); return ["q"]

    async def generate_rubric(self, **kw):
        self.calls.append("rubric"); return "r"

    async def self_review(self, **kw):
        self.calls.append("review")
        if self.flawed > 0:
            self.flawed -= 1
            return ["quiz question 2 does not match the spec"]
        return []


def run(client, **extra):
    request = GenerateRequest(lab_id="l", title="T", learning_objectives=["o"], difficulty="basic", estimated_duration_min=30, instructor_id="i")
    state = {"request": request, "material_content": None, "agent_instructions": None, "feedback": None,
             "material_weight": "balanced", "spec_markdown": None, "quiz": None, "rubric": None,
             "self_review_notes": [], "retry_count": 0, "llm_client": client, **extra}
    return state, asyncio.run(build_generation_graph().ainvoke(state))


def test_clean_review_runs_each_step_once():
    client = Recorder()
    _, out = run(client)
    assert client.calls == ["spec", "quiz", "rubric", "review"]
    assert out["spec_markdown"] == "# spec" and out["quiz"] == ["q"] and out["retry_count"] == 0


def test_review_notes_trigger_one_retry_that_carries_them_as_feedback():
    client = Recorder(flawed=1)
    _, out = run(client, feedback="make it harder")
    assert client.calls == ["spec", "quiz", "rubric", "review", "quiz", "rubric", "review"]
    assert client.feedbacks[0] == "make it harder"
    assert "make it harder" in client.feedbacks[1] and "does not match the spec" in client.feedbacks[1]
    assert out["retry_count"] == 1


def test_it_never_retries_more_than_once():
    client = Recorder(flawed=5)
    _, out = run(client)
    assert client.calls.count("quiz") == 2 and out["retry_count"] == 1


def test_a_spec_already_present_is_kept():
    client = Recorder()
    _, out = run(client, spec_markdown="# approved")
    assert "spec" not in client.calls and out["spec_markdown"] == "# approved"


def test_the_callers_state_is_not_changed():
    client = Recorder()
    state, _ = run(client)
    assert state["quiz"] is None and state["retry_count"] == 0
