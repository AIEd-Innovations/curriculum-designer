"""
Prompt templates for the Curriculum Designer LLM pipeline.

All prompts demand strict JSON output so responses can be parsed directly with
json.loads() + pydantic validation.

The wording lives in `agent_files/curriculum.txt` (see services/agent_config.py), which an
instructor can read and edit; the functions here only fill it in.
"""

from __future__ import annotations


from services.agent_config import section


def _text(name: str, **values: object) -> str:
    return section("curriculum", name, **values)


def _or_none(value: str | None) -> str:
    """Optional context: say so rather than leaving a gap or printing "None"."""
    return value if value else "None provided."


def _listed(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def _material_weight_instruction(weight: str) -> str:
    return _text(f"material use: {weight if weight in ('strict', 'expansive') else 'balanced'}")


# ── Spec generation ───────────────────────────────────────────────────────────

def build_spec_prompt(
    title: str,
    objectives: list[str],
    difficulty: str,
    duration_min: int,
    material_content: str | None,
    agent_instructions: str | None,
    material_weight: str = "balanced",
    feedback: str | None = None,
    previous_spec: str | None = None,
) -> tuple[str, str]:
    """Returns (system_prompt, user_content)."""
    revision_block = ""
    if feedback:
        revision_block = f"\nInstructor feedback to address in this revision:\n{feedback}\n"
        if previous_spec:
            revision_block += f"\nThe current spec, to revise:\n{previous_spec}\n"
    return _text("spec: role"), _text(
        "spec: instructions",
        difficulty=difficulty, title=title, duration_min=duration_min,
        objectives=_listed(objectives), material=_or_none(material_content),
        instructor_instructions=_or_none(agent_instructions), revision=revision_block,
        material_use=_material_weight_instruction(material_weight),
    )


# ── Quiz generation ───────────────────────────────────────────────────────────

def build_quiz_prompt(
    spec_markdown: str,
    objectives: list[str],
    material_content: str | None,
    agent_instructions: str | None,
    feedback: str | None = None,
    num_questions: int = 5,
    material_weight: str = "balanced"
) -> tuple[str, str]:
    feedback_block = (
        f"\nInstructor feedback to address in this regeneration:\n{feedback}\n"
        if feedback else ""
    )
    return _text("quiz: role"), _text(
        "quiz: instructions",
        num_questions=num_questions, difficulty_guide=_text("difficulty guide"),
        feedback=feedback_block, spec=spec_markdown, objectives=_listed(objectives),
        material=_or_none(material_content), instructor_instructions=_or_none(agent_instructions),
        material_use=_material_weight_instruction(material_weight),
    )


# ── Rubric generation ─────────────────────────────────────────────────────────

def build_rubric_prompt(
    spec_markdown: str,
    feedback: str | None = None,
    material_weight: str = "balanced",
) -> tuple[str, str]:
    feedback_block = (
        f"\nInstructor feedback on generated lab materials that need to be revised:\n{feedback}\n"
        if feedback else ""
    )
    return _text("rubric: role"), _text(
        "rubric: instructions",
        material_use=_material_weight_instruction(material_weight), feedback=feedback_block,
        # A course's saved prompt from before the rubric stopped reading the quiz may still say ${quiz}.
        spec=spec_markdown, quiz="",
    )


# ── Self-review ───────────────────────────────────────────────────────────────

def build_self_review_prompt(
    spec_markdown: str,
    quiz_json: str,
    rubric_json: str | None,
    objectives: list[str],
) -> tuple[str, str]:
    """`rubric_json=None` reviews the spec and quiz alone, for the step-by-step flow where
    the rubric has not been written yet."""
    rubric_block = (
        f"Rubric:\n{rubric_json}"
        if rubric_json is not None
        else "Rubric: not written yet. Skip check 3."
    )
    return _text("self-review: role"), _text(
        "self-review: instructions",
        objectives=_listed(objectives), spec=spec_markdown, quiz=quiz_json, rubric=rubric_block,
    )


# ── Check typos ───────────────────────────────────────────────────────────────

def build_check_typos_prompt(
    spec_markdown: str,
    quiz_json: str,
    rubric_json: str,
) -> tuple[str, str]:
    return _text("proofreading: role"), _text(
        "proofreading: instructions", spec=spec_markdown, quiz=quiz_json, rubric=rubric_json,
    )
