"""
Azure OpenAI wrapper for the Curriculum Designer generation pipeline.

Provides AzureLLMClient (real calls) and MockLLMClient (stub data for dev/test).
Use build_llm_client(settings) as the factory — called from main.py lifespan.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from langchain_openai import AzureChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage

from models.curriculum import QuizQuestion, Rubric, RubricCriterion, TypoIssue
from services import agent_config
from services.prompts import (
    build_spec_prompt,
    build_quiz_prompt,
    build_rubric_prompt,
    build_self_review_prompt,
    build_check_typos_prompt,
)

if TYPE_CHECKING:
    from config import Settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Raised when the LLM call fails or returns unparseable output."""


class LLMAuthError(LLMError):
    """Raised when the vendor rejects the API key (HTTP 401/403)."""


def _is_auth_failure(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None) or getattr(exc, "http_status", None)
    if status in (401, 403):
        return True
    return "authentication" in type(exc).__name__.lower()


def _strip_fences(text: str) -> str:
    """Remove markdown code fences that some LLMs add despite instructions."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.split("\n")
        # drop first line (``` or ```json) and last line (```)
        text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
    return text.strip()


def _rejects_temperature(exc: Exception) -> bool:
    """Whether a provider's error says this model will not take the temperature sent."""
    text = str(exc).lower()
    return "temperature" in text and any(
        word in text for word in ("unsupported", "not support", "deprecated", "not allowed", "only the default")
    )


class ChatLLMClient:
    """Generation steps on top of any LangChain chat model.

    Subclasses (or callers) supply the chat model, so the same prompts run on
    Azure OpenAI, OpenAI, Anthropic or Gemini.
    """

    # Who is answering, for the lab's generation history. Set by whoever builds the client.
    model_id = "unknown"
    vendor = "unknown"
    key_source = "server"

    def __init__(self, chat_model, secret: str = "", rebuild=None, auto_temperature: float | None = None) -> None:
        """`rebuild(temperature)` makes the model with that temperature, or none for None; without
        it `chat_model` is used as it is. `auto_temperature` is what "auto" sends."""
        self._llm = chat_model
        self._rebuild = rebuild
        self._auto = auto_temperature
        # A per-request teacher key. Scrubbed from error text, never logged.
        self._secret = secret

    async def _send(self, messages, agent: str):
        """Call the model with the temperature the agent's configuration file asks for."""
        if self._rebuild is None:
            return await self._llm.ainvoke(messages)
        wanted = agent_config.temperature(agent)
        value = self._auto if wanted == "auto" else None if wanted == "default" else wanted
        try:
            return await self._rebuild(value).ainvoke(messages)
        except Exception as exc:
            if value is None or not _rejects_temperature(exc):
                raise
            if wanted != "auto":
                raise LLMError(
                    f"This model does not accept temperature {value:g}. Under Customize Agents, set "
                    '"temperature: auto" or "temperature: default".'
                ) from None
            logger.warning("The model refused temperature %s; asking again without it", value)
            return await self._rebuild(None).ainvoke(messages)

    async def _invoke(self, system_prompt: str, user_content: str, agent: str = "curriculum") -> str:
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_content),
        ]
        try:
            response = await self._send(messages, agent)
            raw = response.content
            if isinstance(raw, list):
                # Newer Claude models return a thinking block before the text;
                # keep only the text so the JSON parse sees just the answer.
                raw = "".join(
                    p if isinstance(p, str) else p.get("text", "")
                    for p in raw
                    if isinstance(p, str) or (isinstance(p, dict) and p.get("type") == "text")
                )
            logger.debug("LLM raw response (first 200 chars): %s", str(raw)[:200])
            return _strip_fences(str(raw))
        except LLMError:
            raise
        except Exception as exc:
            detail = str(exc)
            if self._secret:
                detail = detail.replace(self._secret, "[redacted]")
            if _is_auth_failure(exc):
                raise LLMAuthError(f"The model provider rejected the API key: {detail}") from None
            raise LLMError(f"LLM call failed: {detail}") from None

    async def complete(self, system_prompt: str, user_content: str) -> str:
        """One prompt, one reply: what an agent with its own prompts needs from the model."""
        return await self._invoke(system_prompt, user_content, agent="critique")

    async def generate_spec(
        self,
        title: str,
        objectives: list[str],
        difficulty: str,
        duration_min: int,
        material_content: str | None,
        agent_instructions: str | None,
        material_weight: str = "balanced",
        feedback: str | None = None,
        previous_spec: str | None = None,
    ) -> str:
        system, user = build_spec_prompt(
            title, objectives, difficulty, duration_min, material_content, agent_instructions,
            material_weight=material_weight, feedback=feedback, previous_spec=previous_spec,
        )
        return await self._invoke(system, user)

    async def generate_quiz(
        self,
        spec_markdown: str,
        objectives: list[str],
        material_content: str | None,
        agent_instructions: str | None,
        feedback: str | None = None,
        num_questions: int = 5,
    ) -> list[QuizQuestion]:
        system, user = build_quiz_prompt(
            spec_markdown, objectives, material_content, agent_instructions,
            feedback=feedback, num_questions=num_questions,
        )
        raw = await self._invoke(system, user)
        try:
            data = json.loads(raw)
            return [QuizQuestion(**item) for item in data]
        except Exception as exc:
            raise LLMError(f"Quiz JSON parse failed: {exc}\nRaw: {raw[:500]}") from exc

    async def generate_rubric(
        self,
        spec_markdown: str,
        feedback: str | None = None,
    ) -> Rubric:
        system, user = build_rubric_prompt(spec_markdown, feedback=feedback)
        raw = await self._invoke(system, user)
        try:
            data = json.loads(raw)
            return Rubric(**data)
        except Exception as exc:
            raise LLMError(f"Rubric JSON parse failed: {exc}\nRaw: {raw[:500]}") from exc

    async def self_review(
        self,
        spec_markdown: str,
        quiz: list[QuizQuestion],
        rubric: Rubric,
        objectives: list[str],
    ) -> list[str]:
        quiz_json = json.dumps([q.model_dump() for q in quiz], indent=2)
        # No criteria yet means the rubric has not been written: review the spec and quiz alone.
        rubric_json = json.dumps(rubric.model_dump(), indent=2) if rubric.criteria else None
        system, user = build_self_review_prompt(spec_markdown, quiz_json, rubric_json, objectives)
        raw = await self._invoke(system, user)
        try:
            result = json.loads(raw)
            return [str(item) for item in result]
        except Exception as exc:
            raise LLMError(f"Self-review JSON parse failed: {exc}\nRaw: {raw[:500]}") from exc

    async def check_typos(
        self,
        spec_markdown: str,
        quiz: list[QuizQuestion],
        rubric: Rubric,
    ) -> list[TypoIssue]:
        quiz_json = json.dumps([q.model_dump() for q in quiz], indent=2)
        rubric_json = json.dumps(rubric.model_dump(), indent=2)
        system, user = build_check_typos_prompt(spec_markdown, quiz_json, rubric_json)
        raw = await self._invoke(system, user)
        try:
            data = json.loads(raw)
            return [TypoIssue(**item) for item in data]
        except Exception as exc:
            raise LLMError(f"Check-typos JSON parse failed: {exc}\nRaw: {raw[:500]}") from exc


class AzureLLMClient(ChatLLMClient):

    def __init__(self, settings: "Settings") -> None:
        def build(temperature: float | None):
            extra = {} if temperature is None else {"temperature": temperature}
            return AzureChatOpenAI(
                azure_endpoint=settings.azure_openai_endpoint,
                api_key=settings.azure_openai_api_key,
                azure_deployment=settings.azure_openai_deployment_name,
                api_version=settings.azure_openai_api_version,
                **extra,
            )

        super().__init__(build(0.3), rebuild=build, auto_temperature=0.3)
        self.model_id = settings.azure_openai_deployment_name
        self.vendor = "azure-openai"
        self.key_source = "server"


class MockLLMClient:
    """Stub client for local development without Azure credentials.

    Activated when LLM_BACKEND=mock in the environment.
    Returns predictable data so all endpoints can be exercised end-to-end.
    """

    model_id = "mock"
    vendor = "mock"
    key_source = "mock"

    async def complete(self, system_prompt: str, user_content: str) -> str:
        # Only the critique agent asks this of the mock: stub work always passes.
        return '{"verdict": "pass", "issues": []}'

    async def generate_spec(self, title: str, objectives: list[str], difficulty: str,
                            duration_min: int, material_content: str | None,
                            agent_instructions: str | None, material_weight: str = "balanced",
                            feedback: str | None = None, previous_spec: str | None = None) -> str:
        obj_lines = "\n".join(f"- {o}" for o in objectives)
        note = f'_[Mock revision for the feedback: "{feedback.strip()}"]_\n\n' if feedback and feedback.strip() else ""
        return (
            f"# Lab: {title}\n\n"
            f"{note}"
            f"_[Mock] {difficulty} lab, ~{duration_min} min._\n\n"
            f"## Learning Objectives\n{obj_lines}\n\n"
            f"## Setup\n[mock placeholder]\n\n"
            f"## Tasks\n[mock placeholder]\n\n"
            f"## Submission\nSubmit code + report.\n"
        )

    async def generate_quiz(self, spec_markdown: str, objectives: list[str],
                            material_content: str | None, agent_instructions: str | None,
                            feedback: str | None = None, num_questions: int = 5) -> list[QuizQuestion]:
        obj = objectives[0] if objectives else "the topic"
        # The mock cannot rewrite questions, but it can show that the feedback arrived: without this a
        # refinement only bumps the version and nothing visible changes, which looks like a bug.
        note = f' (Mock revision for the feedback: "{feedback.strip()}")' if feedback and feedback.strip() else ""
        return [
            QuizQuestion(id="q1", question=f"[Mock] Define a key concept from: {obj}.{note}",
                         type="short_answer", expected_answer="mock answer",
                         rubric_points=10, difficulty="basic", learning_objective_ref=obj),
            QuizQuestion(id="q2", question=f"[Mock] Explain the intermediate concept.{note}",
                         type="short_answer", expected_answer="mock answer",
                         rubric_points=15, difficulty="intermediate", learning_objective_ref=obj),
            QuizQuestion(id="q3", question=f"[Mock] Implement the challenge task in pseudocode.{note}",
                         type="code", expected_answer="mock answer",
                         rubric_points=20, difficulty="challenge",
                         learning_objective_ref=objectives[-1] if objectives else obj),
        ]

    async def generate_rubric(self, spec_markdown: str,
                              feedback: str | None = None) -> Rubric:
        return Rubric(
            code_weight=0.6, report_weight=0.3, manual_weight=0.1,
            criteria=[
                RubricCriterion(name="Correctness", weight=0.5,
                                description="[Mock] Code passes all tests."),
                RubricCriterion(name="Code quality", weight=0.2,
                                description="[Mock] Readable, idiomatic code."),
                RubricCriterion(name="Report clarity", weight=0.3,
                                description="[Mock] Logically presents approach."),
            ],
        )

    async def self_review(self, spec_markdown: str, quiz: list[QuizQuestion],
                          rubric: Rubric, objectives: list[str]) -> list[str]:
        return []   # mock: no issues, no retry

    async def check_typos(self, spec_markdown: str, quiz: list[QuizQuestion],
                          rubric: Rubric) -> list[TypoIssue]:
        return []   # mock: no issues


def build_llm_client(settings: "Settings") -> AzureLLMClient | MockLLMClient:
    """Factory called from main.py lifespan."""
    if settings.llm_backend.lower() == "mock":
        logger.info("LLM backend: mock (stub data)")
        return MockLLMClient()
    logger.info(
        "LLM backend: Azure OpenAI  endpoint=%s  deployment=%s  api_version=%s",
        settings.azure_openai_endpoint,
        settings.azure_openai_deployment_name,
        settings.azure_openai_api_version,
    )
    return AzureLLMClient(settings)
