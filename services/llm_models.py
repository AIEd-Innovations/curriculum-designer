"""Models a teacher can generate with using their own API key.

The model list matches the assessment agent's (`assessment_agent/llm/models.py`)
so the instructor UI can offer one dropdown for both agents.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from services.llm import ChatLLMClient, LLMError

Vendor = Literal["anthropic", "openai", "gemini"]


@dataclass(frozen=True)
class Model:
    id: str
    vendor: Vendor
    name: str


SUPPORTED_MODELS: dict[str, Model] = {
    m.id: m
    for m in (
        Model("claude-opus-5-5", "anthropic", "Claude Opus 5.5"),
        Model("claude-sonnet-5-5", "anthropic", "Claude Sonnet 5.5"),
        Model("claude-haiku-5-5", "anthropic", "Claude Haiku 5.5"),
        Model("gpt-6-astra", "openai", "GPT-6 Astra"),
        Model("gpt-6.1-sol", "openai", "GPT-6.1 Sol"),
        Model("gpt-6-luna", "openai", "GPT-6 Luna"),
        # Removed: Google deprecated it on December 15. # Model("gemini-4-argon", "gemini", "Gemini 4 Argon"),
        Model("gemini-3.8-flash", "gemini", "Gemini 3.8 Flash"),
        Model("gemini-3.5-flash-lite", "gemini", "Gemini 3.5 Flash-Lite"),
    )
}


VENDORS = ("anthropic", "openai", "gemini")

# A model name the teacher typed is sent to the vendor's API, so keep it plain.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")


def _chat_model(model: Model, api_key: str, temperature: float | None = None):
    """Build the LangChain chat model for one vendor.

    Vendor packages are imported here so a deployment that only uses the
    server-side default does not need them installed.
    """
    extra = {} if temperature is None else {"temperature": temperature}
    try:
        if model.vendor == "openai":
            from langchain_openai import ChatOpenAI

            return ChatOpenAI(model=model.id, api_key=api_key, **extra)
        if model.vendor == "anthropic":
            from langchain_anthropic import ChatAnthropic

            return ChatAnthropic(model=model.id, api_key=api_key, **extra)
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model.id, google_api_key=api_key, **extra)
    except ImportError as exc:
        raise LLMError(
            f"The {model.vendor} client library is not installed on this server: {exc}"
        ) from None


def build_client_for_key(model_id: str, api_key: str, vendor: Vendor | None = None) -> ChatLLMClient:
    """A client that calls `model_id` with the teacher's own key.

    A model that is not in SUPPORTED_MODELS needs `vendor`, which says whose API the name belongs to.
    The vendor's API reports an error if the name does not exist.
    """
    model = SUPPORTED_MODELS.get(model_id) or Model(model_id, vendor, model_id)  # type: ignore[arg-type]
    # Claude 5.5 rejects a temperature, so "auto" sends it none.
    auto = None if model.vendor == "anthropic" else 0.3
    return ChatLLMClient(
        _chat_model(model, api_key, auto), secret=api_key,
        rebuild=lambda temperature: _chat_model(model, api_key, temperature), auto_temperature=auto,
    )
