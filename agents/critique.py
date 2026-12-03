"""
The critique agent: a second reader for what the Curriculum Designer writes.

It gets the lab material and the work just generated (the spec, the quiz or the
rubric) and either passes it to the instructor or sends it back once with a list
of concrete problems. There is exactly one review and at most one rewrite: we
have no objective measure of lab quality, so looping would only spend the
instructor's credits (team decision, Nov 23 meeting).

It is a separate agent on purpose. It has its own prompt and judgement and only
needs something that can complete a prompt, so it can move into its own service
later without touching the generation code.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable, Literal, Protocol, TypeVar

from pydantic import BaseModel, Field

from models.curriculum import QuizQuestion, Rubric, Step
from services.agent_config import section
from services.llm import LLMError

logger = logging.getLogger(__name__)

#: More than this and the rewrite prompt turns into noise.
MAX_ISSUES = 6


class CompletesPrompts(Protocol):
    async def complete(self, system_prompt: str, user_content: str) -> str: ...


class Critique(BaseModel):
    """The critique agent's judgement of one piece of work."""

    verdict: Literal["pass", "revise"]
    issues: list[str] = Field(default_factory=list)


class CritiqueReport(BaseModel):
    """What happened, for the instructor.

    passed       the critique found nothing worth a rewrite
    revised      it found problems and the work was written once more
    unavailable  the critique or the rewrite failed; this is the first draft
    """

    step: Step
    outcome: Literal["passed", "revised", "unavailable"]
    issues: list[str] = Field(default_factory=list)


def _text(name: str, **values: object) -> str:
    return section("critique", name, **values)


def build_critique_prompt(
    step: str,
    *,
    objectives: list[str],
    difficulty: str,
    duration_min: int,
    material_weight: str,
    material_content: str | None,
    agent_instructions: str | None,
    spec_markdown: str,
    quiz: list[QuizQuestion] | None = None,
    rubric: Rubric | None = None,
) -> tuple[str, str]:
    """Returns (system_prompt, user_content) for reviewing one step. The wording is in
    `agent_files/critique.txt`."""
    work = [f"Lab specification{' (under review)' if step == 'spec' else ' (already approved)'}:\n{spec_markdown}"]
    if step in ("quiz", "rubric") and quiz is not None:
        label = " (under review)" if step == "quiz" else " (already approved)"
        work.append(f"Quiz{label}:\n{json.dumps([q.model_dump() for q in quiz], indent=2)}")
    if step == "rubric" and rubric is not None:
        work.append(f"Rubric (under review):\n{json.dumps(rubric.model_dump(), indent=2)}")

    weight = material_weight if material_weight in ("strict", "expansive") else "balanced"
    return _text("role"), _text(
        "instructions",
        step=step, difficulty=difficulty, duration_min=duration_min,
        objectives="\n".join(f"- {o}" for o in objectives),
        material_use=_text(f"material use: {weight}"),
        material=material_content or "None uploaded.",
        instructor_instructions=agent_instructions or "None provided.",
        work="\n\n".join(work),
        checks=_text(f"checks: {step}"),
    )


class CritiqueAgent:
    def __init__(self, llm: CompletesPrompts) -> None:
        self._llm = llm

    async def review(self, step: str, **work: Any) -> Critique:
        system, user = build_critique_prompt(step, **work)
        raw = await self._llm.complete(system, user)
        try:
            critique = Critique(**json.loads(raw))
        except Exception as exc:
            raise LLMError(f"Critique JSON parse failed: {exc}\nRaw: {raw[:500]}") from exc
        critique.issues = [i.strip() for i in critique.issues if i.strip()][:MAX_ISSUES]
        # A "revise" with nothing to fix gives the writer nothing to act on.
        if not critique.issues:
            critique.verdict = "pass"
        return critique


def revision_feedback(issues: list[str]) -> str:
    listed = "\n".join(f"- {issue}" for issue in issues)
    return f"A reviewer found these problems. Fix them and keep what already works:\n{listed}"


T = TypeVar("T")


async def critique_once(
    agent: CritiqueAgent,
    step: Step,
    draft: T,
    work: Callable[[T], dict[str, Any]],
    rewrite: Callable[[T, str], Awaitable[T]],
) -> tuple[T, CritiqueReport]:
    """Review `draft` once and rewrite it at most once.

    `work(draft)` gives the review's inputs; `rewrite(draft, feedback)` writes it again.
    A failed review or rewrite never loses the draft: the instructor still gets it.
    """
    try:
        critique = await agent.review(step, **work(draft))
    except LLMError as exc:
        logger.warning("critique: review of the %s failed: %s", step, exc)
        return draft, CritiqueReport(step=step, outcome="unavailable")

    if critique.verdict == "pass":
        logger.info("critique: %s passed", step)
        return draft, CritiqueReport(step=step, outcome="passed")

    logger.info("critique: %s sent back with %d issue(s)", step, len(critique.issues))
    try:
        revised = await rewrite(draft, revision_feedback(critique.issues))
    except LLMError as exc:
        logger.warning("critique: rewriting the %s failed: %s", step, exc)
        return draft, CritiqueReport(step=step, outcome="unavailable", issues=critique.issues)
    return revised, CritiqueReport(step=step, outcome="revised", issues=critique.issues)
