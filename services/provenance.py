"""The generation history kept on each lab: which model, instructions and files produced each version.

An instructor (or the next team) can answer "what produced this quiz?" from the lab itself. Only hashes of the
instructions and material are kept, since the lab already stores their text; nothing secret is recorded.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from models.curriculum import GenerationRecord, LabMaterial
from services import agent_config


def sha256(text: str | None) -> str | None:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def record_generation(
    material: LabMaterial, llm, action: str, *, feedback: str | None = None,
) -> GenerationRecord:
    """Append what `llm` just did to the lab's history, and return it. Call after `material.version` is final."""
    entry = GenerationRecord(
        at=datetime.now(timezone.utc),
        action=action,
        model=str(getattr(llm, "model_id", "unknown")),
        vendor=str(getattr(llm, "vendor", "unknown")),
        key_source=getattr(llm, "key_source", "server"),
        agent_files_sha256=sha256(agent_config.in_force("curriculum")),
        agent_instructions_sha256=sha256(material.agent_instructions),
        material_sha256=sha256(material.material_content),
        feedback=feedback,
        version=material.version,
    )
    material.generation_history.append(entry)
    return entry
