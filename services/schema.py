"""
MongoDB schema for the Curriculum Designer collections.

The Pydantic models in `models/` describe what the API accepts and returns.
This module is the database's own view of the same data: a `$jsonSchema`
validator per collection, so a malformed document is rejected by MongoDB even
if it arrives from somewhere other than this service.

One source of truth for three things — the validators, the indexes, and the
tables in docs/schema.md. `tests/test_schema.py` fails if a field is added to a
model and not reflected here.

Apply with:  python scripts/init_db.py
"""

from __future__ import annotations

from typing import Any

# ── Enumerations, mirroring the Literal types in models/curriculum.py ─────────

QUESTION_TYPES = ["short_answer", "multiple_choice", "code", "essay"]
DIFFICULTY_TIERS = ["basic", "intermediate", "challenge"]
APPROVAL_STATUSES = ["pending", "approved", "needs_changes"]
MATERIAL_WEIGHTS = ["strict", "balanced", "expansive"]
FILE_KINDS = ["material", "instructions"]
FEEDBACK_STEPS = ["spec", "quiz", "rubric", "all"]


def _nullable(bson_type: str) -> list[str]:
    return [bson_type, "null"]


# ── Embedded documents ───────────────────────────────────────────────────────

QUIZ_QUESTION_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": ["id", "question", "type", "expected_answer", "rubric_points", "difficulty"],
    "additionalProperties": False,
    "properties": {
        "id": {"bsonType": "string", "description": "q1, q2, … unique within the quiz"},
        "question": {"bsonType": "string"},
        "type": {"enum": QUESTION_TYPES},
        "expected_answer": {"bsonType": "string"},
        "rubric_points": {"bsonType": "int", "minimum": 0},
        "difficulty": {"enum": DIFFICULTY_TIERS},
        "learning_objective_ref": {
            "bsonType": _nullable("string"),
            "description": "Matches one entry of labs.learning_objectives, by string",
        },
    },
}

RUBRIC_CRITERION_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": ["name", "weight", "description"],
    "additionalProperties": False,
    "properties": {
        "name": {"bsonType": "string"},
        "weight": {"bsonType": "double", "minimum": 0, "maximum": 1},
        "description": {"bsonType": "string"},
    },
}

RUBRIC_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": ["code_weight", "report_weight", "manual_weight", "criteria"],
    "additionalProperties": False,
    "properties": {
        "code_weight": {"bsonType": "double", "minimum": 0, "maximum": 1},
        "report_weight": {"bsonType": "double", "minimum": 0, "maximum": 1},
        "manual_weight": {"bsonType": "double", "minimum": 0, "maximum": 1},
        "criteria": {"bsonType": "array", "items": RUBRIC_CRITERION_SCHEMA},
    },
}

FEEDBACK_ENTRY_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": ["feedback", "requested_by", "requested_at", "resulting_version"],
    "additionalProperties": False,
    "properties": {
        "feedback": {"bsonType": "string"},
        "requested_by": {"bsonType": "string"},
        "requested_at": {"bsonType": "date"},
        "resulting_version": {
            "bsonType": "int",
            "minimum": 1,
            "description": "The version produced AFTER this feedback was applied",
        },
        "step": {
            "enum": FEEDBACK_STEPS,
            "description": "The step the feedback was about; 'all' for a whole-lab request",
        },
    },
}

# ── Collections ──────────────────────────────────────────────────────────────

GENERATION_RECORD_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": ["at", "action", "model", "vendor", "key_source", "agent_files_sha256"],
    "additionalProperties": False,
    "properties": {
        "at": {"bsonType": "date"},
        "action": {"bsonType": "string"},
        "model": {"bsonType": "string"},
        "vendor": {"bsonType": "string"},
        "key_source": {"enum": ["teacher", "server", "mock"]},
        "agent_files_sha256": {"bsonType": "string"},
        "agent_instructions_sha256": {"bsonType": _nullable("string")},
        "material_sha256": {"bsonType": _nullable("string")},
        "feedback": {"bsonType": _nullable("string")},
        "version": {"bsonType": _nullable("int")},
    },
}

LAB_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": [
        "lab_id",
        "course_id",
        "title",
        "spec_markdown",
        "quiz",
        "rubric",
        "learning_objectives",
        "difficulty",
        "estimated_duration_min",
        "material_weight",
        "approval_status",
        "version",
        "generated_at",
        "last_updated",
    ],
    "additionalProperties": False,
    "properties": {
        "_id": {},
        "lab_id": {"bsonType": "string", "description": "Unique within a course"},
        "course_id": {"bsonType": "string"},
        "title": {"bsonType": "string"},
        "spec_markdown": {"bsonType": "string", "description": "The lab handout"},
        "quiz": {"bsonType": "array", "items": QUIZ_QUESTION_SCHEMA},
        "rubric": RUBRIC_SCHEMA,
        "learning_objectives": {"bsonType": "array", "items": {"bsonType": "string"}},
        "difficulty": {"bsonType": "string"},
        "estimated_duration_min": {"bsonType": "int", "minimum": 1},
        "material_weight": {"enum": MATERIAL_WEIGHTS},
        "material_content": {
            "bsonType": _nullable("string"),
            "description": "Derived: the extracted text of this lab's material files, merged",
        },
        "agent_instructions": {"bsonType": _nullable("string")},
        "approval_status": {"enum": APPROVAL_STATUSES},
        "approved_by": {"bsonType": _nullable("string")},
        "approval_notes": {"bsonType": _nullable("string")},
        "spec_status": {"enum": APPROVAL_STATUSES},
        "quiz_status": {"enum": APPROVAL_STATUSES},
        "rubric_status": {"enum": APPROVAL_STATUSES},
        "feedback_history": {"bsonType": "array", "items": FEEDBACK_ENTRY_SCHEMA},
        "generation_history": {"bsonType": "array", "items": GENERATION_RECORD_SCHEMA},
        "version": {"bsonType": "int", "minimum": 1},
        "generated_at": {"bsonType": "date"},
        "last_updated": {"bsonType": "date"},
    },
}

LAB_FILE_SCHEMA: dict[str, Any] = {
    "bsonType": "object",
    "required": [
        "file_id",
        "lab_id",
        "course_id",
        "filename",
        "content_type",
        "size_bytes",
        "kind",
        "uploaded_at",
        "storage_key",
        "extracted_text",
        "char_count",
    ],
    "additionalProperties": False,
    "properties": {
        "_id": {},
        "file_id": {"bsonType": "string", "description": "UUID4"},
        "lab_id": {"bsonType": "string"},
        "course_id": {"bsonType": "string"},
        "filename": {"bsonType": "string"},
        "content_type": {"bsonType": "string"},
        "size_bytes": {"bsonType": "int", "minimum": 0},
        "kind": {"enum": FILE_KINDS},
        "uploaded_by": {"bsonType": _nullable("string")},
        "uploaded_at": {"bsonType": "date"},
        "storage_key": {
            "bsonType": "string",
            "description": "labs/{course_id}/{lab_id}/{file_id}/{filename} in shared file storage",
        },
        "extracted_text": {"bsonType": "string"},
        "char_count": {"bsonType": "int", "minimum": 0},
    },
}

# ── Indexes ──────────────────────────────────────────────────────────────────
# (keys, unique, why)

LAB_INDEXES: list[tuple[list[tuple[str, int]], bool, str]] = [
    ([("course_id", 1), ("lab_id", 1)], True, "The real primary key"),
    ([("course_id", 1), ("approval_status", 1)], False, "Labs awaiting approval"),
]

LAB_FILE_INDEXES: list[tuple[list[tuple[str, int]], bool, str]] = [
    ([("file_id", 1)], True, "Fetch or delete one file"),
    ([("course_id", 1), ("lab_id", 1), ("uploaded_at", -1)], False, "List a lab's files"),
]

COLLECTIONS: dict[str, dict[str, Any]] = {
    "labs": {"schema": LAB_SCHEMA, "indexes": LAB_INDEXES},
    "lab_files": {"schema": LAB_FILE_SCHEMA, "indexes": LAB_FILE_INDEXES},
}


# ── Applying it ──────────────────────────────────────────────────────────────

def validator_for(collection: str) -> dict[str, Any]:
    return {"$jsonSchema": COLLECTIONS[collection]["schema"]}


def ensure_collection(db, name: str) -> str:
    """Create the collection with its validator, or update an existing one.

    Returns "created" or "updated". Idempotent — safe to run on every deploy.
    """
    validator = validator_for(name)
    existing = db.list_collection_names()

    if name in existing:
        db.command({"collMod": name, "validator": validator, "validationLevel": "moderate"})
        action = "updated"
    else:
        db.create_collection(name, validator=validator, validationLevel="moderate")
        action = "created"

    for keys, unique, _why in COLLECTIONS[name]["indexes"]:
        db[name].create_index(keys, unique=unique)

    return action


def ensure_all(db) -> dict[str, str]:
    """Apply every collection's schema and indexes."""
    return {name: ensure_collection(db, name) for name in COLLECTIONS}
