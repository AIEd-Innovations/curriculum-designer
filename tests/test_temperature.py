"""The temperature sent to the model is a setting in each agent's file.

GPT-6 Luna answered "'temperature' does not support 0.3" to every generation.
"""

from __future__ import annotations

import asyncio

import pytest

from services import agent_config
from services.llm import ChatLLMClient, LLMError

REFUSAL = "Unsupported value: 'temperature' does not support 0.3 with this model. Only the default (1) value is supported."


@pytest.fixture(autouse=True)
def built_in_files():
    agent_config.activate({})
    yield
    agent_config.activate({})


class Model:
    def __init__(self, temperature, refuses, sent):
        self.temperature, self.refuses, self.sent = temperature, refuses, sent

    async def ainvoke(self, messages):
        self.sent.append(self.temperature)
        if self.refuses and self.temperature is not None:
            raise ValueError(REFUSAL)

        class Reply:
            content = "ok"

        return Reply()


def client(refuses=False, auto=0.3):
    sent = []
    return ChatLLMClient(None, rebuild=lambda t: Model(t, refuses, sent), auto_temperature=auto), sent


def setting(value, agent="curriculum"):
    text = agent_config.default_text(agent).replace("temperature: auto", f"temperature: {value}")
    agent_config.activate({agent: text})
    return text


def run(c):
    return asyncio.run(c._invoke("s", "u"))


def test_auto_sends_the_usual_value():
    c, sent = client()
    assert run(c) == "ok" and sent == [0.3]


def test_auto_asks_again_without_it_when_the_model_refuses():
    c, sent = client(refuses=True)
    assert run(c) == "ok" and sent == [0.3, None]


@pytest.mark.parametrize("value, expected", [("default", None), ("0.9", 0.9), ("1", 1.0)])
def test_the_file_decides(value, expected):
    setting(value)
    c, sent = client()
    run(c)
    assert sent == [expected]


def test_a_chosen_number_the_model_refuses_is_explained_not_silently_dropped():
    setting("0.9")
    c, sent = client(refuses=True)
    with pytest.raises(LLMError, match="temperature: default"):
        run(c)
    assert sent == [0.9]


def test_the_critique_agent_has_its_own_setting():
    setting("1.5", agent="critique")
    c, sent = client()
    asyncio.run(c.complete("s", "u"))
    run(c)
    assert sent == [1.5, 0.3]


@pytest.mark.parametrize("bad", ["temperature: hot", "temperature: 5", "max_tokens: 10"])
def test_a_bad_setting_cannot_be_saved(bad):
    text = agent_config.default_text("curriculum").replace("temperature: auto", bad)
    assert agent_config.problems("curriculum", text)


@pytest.mark.parametrize("agent", agent_config.AGENTS)
def test_a_copy_saved_before_the_setting_existed_still_works(agent):
    default = agent_config.default_text(agent)
    start = default.index("=== model settings ===")
    end = default.index("===", default.index("temperature: auto"))
    old = default[:start] + default[end:]
    assert agent_config.problems(agent, old) == []
    agent_config.activate({agent: old})
    assert agent_config.temperature(agent) == "auto"
