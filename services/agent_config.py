"""
Each agent's instructions as one text file the instructor can read, edit and reset.

The built-in files are in `agent_files/`. An instructor's edited copy is stored per course
and replaces the built-in one for that course's requests; resetting deletes the copy.

A file is a note followed by sections that start with `=== name ===`. `${name}` words are
filled in per request. Saving checks that no section or required `${...}` word was lost.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from string import Template
from threading import Lock
from typing import Optional
from uuid import uuid4

AGENTS = ("curriculum", "critique")
MAX_CHARS = 40_000
_FILES = Path(__file__).resolve().parent.parent / "agent_files"
_HEADING = re.compile(r"^=== (.+?) ===[ \t]*$", re.MULTILINE)

SETTINGS = "model settings"
#: Sections a saved file may leave out: copies saved before they existed stay valid, and
#: the built-in value applies.
OPTIONAL = (SETTINGS,)

#: The `${...}` words a section cannot lose without the agent losing its input.
REQUIRED: dict[str, dict[str, tuple[str, ...]]] = {
    "curriculum": {
        "spec: instructions": ("title", "objectives", "material", "instructor_instructions", "revision"),
        "quiz: instructions": ("spec", "objectives", "feedback"),
        "rubric: instructions": ("spec", "feedback"),
        "self-review: instructions": ("spec", "quiz"),
        "proofreading: instructions": ("spec", "quiz", "rubric"),
    },
    "critique": {
        "instructions": ("step", "work", "checks"),
    },
}


@lru_cache(maxsize=None)
def default_text(agent: str) -> str:
    return (_FILES / f"{agent}.txt").read_text(encoding="utf-8")


def parse(text: str) -> dict[str, str]:
    """Section name -> body. Anything above the first heading is a note."""
    parts = _HEADING.split(text.replace("\r\n", "\n"))
    return {name.strip(): body.strip("\n") for name, body in zip(parts[1::2], parts[2::2])}


def problems(agent: str, text: str) -> list[str]:
    """Why this file cannot be saved; empty when it can."""
    if len(text) > MAX_CHARS:
        return [f"The file is longer than {MAX_CHARS} characters."]
    sections = parse(text)
    found = []
    for name in parse(default_text(agent)):
        if name not in sections and name not in OPTIONAL:
            found.append(f'The section "=== {name} ===" is missing.')
    for name, words in REQUIRED[agent].items():
        if name in sections:
            lost = [w for w in words if "${" + w + "}" not in sections[name]]
            found.extend(f'The section "{name}" no longer uses ${{{w}}}.' for w in lost)
    if SETTINGS in sections:
        try:
            _temperature_in(sections[SETTINGS])
        except ValueError as exc:
            found.append(str(exc))
    return found


def _temperature_in(body: str) -> str | float:
    value: str | float = "auto"
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, raw = line.partition(":")
        raw = raw.strip().lower()
        if name.strip().lower() != "temperature":
            raise ValueError(f'Unknown model setting "{name.strip()}". The only one is "temperature".')
        if raw in ("auto", "default"):
            value = raw
            continue
        try:
            value = float(raw)
        except ValueError:
            raise ValueError('temperature must be "auto", "default" or a number from 0 to 2.') from None
        if not 0 <= value <= 2:
            raise ValueError('temperature must be "auto", "default" or a number from 0 to 2.')
    return value


def temperature(agent: str) -> str | float:
    """The temperature setting in force for this agent: "auto", "default" or a number."""
    return _temperature_in(section(agent, SETTINGS))


# ── The files in force for the current request ───────────────────────────────

_active: ContextVar[dict[str, str]] = ContextVar("agent_files", default={})


def activate(overrides: dict[str, str]) -> None:
    """Use these edited files (agent -> text) for the rest of this request."""
    _active.set(dict(overrides))


def in_force(agent: str) -> str:
    """The full text of the agent's file for the current request: the course's edited copy, else the built-in one."""
    return _active.get().get(agent) or default_text(agent)


def section(agent: str, name: str, **values: object) -> str:
    text = _active.get().get(agent)
    body = parse(text).get(name) if text else None
    if body is None:
        body = parse(default_text(agent))[name]
    return Template(body).safe_substitute({k: str(v) for k, v in values.items()})


# ── Stores ───────────────────────────────────────────────────────────────────

class MemoryConfigStore:
    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], dict] = {}
        self._lock = Lock()

    def get(self, agent: str, course_id: str) -> Optional[dict]:
        return self._docs.get((agent, course_id))

    def put(self, agent: str, course_id: str, text: str, set_by: str) -> None:
        with self._lock:
            self._docs[(agent, course_id)] = {
                "value": text, "set_by": set_by, "updated_at": datetime.now(timezone.utc),
            }

    def delete(self, agent: str, course_id: str) -> None:
        with self._lock:
            self._docs.pop((agent, course_id), None)


class MongoConfigStore:
    """Edited files in the shared `agent_configs` collection, as a course-scope setting
    with key `config_file`."""

    KEY = "config_file"

    def __init__(self, collection) -> None:
        self._collection = collection

    def _query(self, agent: str, course_id: str) -> dict:
        return {"scope": "course", "agent": agent, "key": self.KEY, "course_id": course_id,
                "assignment_id": None, "user_id": None}

    def get(self, agent: str, course_id: str) -> Optional[dict]:
        return self._collection.find_one(self._query(agent, course_id))

    def put(self, agent: str, course_id: str, text: str, set_by: str) -> None:
        self._collection.update_one(
            self._query(agent, course_id),
            {"$set": {"value": text, "set_by": set_by, "updated_at": datetime.now(timezone.utc)},
             "$setOnInsert": {"config_id": str(uuid4())}},
            upsert=True,
        )

    def delete(self, agent: str, course_id: str) -> None:
        self._collection.delete_one(self._query(agent, course_id))


def build_config_store(backend: str, uri: str, db_name: str):
    if backend.lower() != "mongo":
        return MemoryConfigStore()
    from pymongo import MongoClient

    client = MongoClient(uri, appname="curriculum-designer", tz_aware=True)
    return MongoConfigStore(client[db_name]["agent_configs"])
