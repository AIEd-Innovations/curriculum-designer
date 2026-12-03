"""Read, edit and reset an agent's configuration file for a course."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from auth import current_user, owned_course, require_instructor
from services import agent_config

router = APIRouter(prefix="/agent-configs", tags=["agent configuration"],
                   dependencies=[Depends(require_instructor)])


class ConfigFile(BaseModel):
    agent: str
    course_id: str
    content: str
    default_content: str
    customized: bool
    updated_by: str | None = None
    updated_at: str | None = None


class SaveConfig(BaseModel):
    content: str


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"error": {"code": code, "message": message, "agent": "curriculum-designer"}})


def _checked(request: Request, user: dict, agent: str, course_id: str):
    if agent not in agent_config.AGENTS:
        raise _error(404, "UNKNOWN_AGENT", f"No configuration for agent '{agent}'.")
    owned_course(request, user, course_id)
    return request.app.state.config_store


def _view(store, agent: str, course_id: str) -> ConfigFile:
    saved = store.get(agent, course_id)
    default = agent_config.default_text(agent)
    updated = saved["updated_at"] if saved else None
    return ConfigFile(
        agent=agent, course_id=course_id,
        content=saved["value"] if saved else default,
        default_content=default,
        customized=saved is not None,
        updated_by=saved["set_by"] if saved else None,
        updated_at=updated.isoformat() if updated else None,
    )


@router.get("/{agent}", response_model=ConfigFile)
async def read_config(agent: str, request: Request, course_id: str = Query("csc580"),
                      user: dict = Depends(current_user)) -> ConfigFile:
    return _view(_checked(request, user, agent, course_id), agent, course_id)


@router.put("/{agent}", response_model=ConfigFile)
async def save_config(agent: str, body: SaveConfig, request: Request, course_id: str = Query("csc580"),
                      user: dict = Depends(current_user)) -> ConfigFile:
    store = _checked(request, user, agent, course_id)
    found = agent_config.problems(agent, body.content)
    if found:
        raise _error(422, "INVALID_CONFIG", " ".join(found))
    store.put(agent, course_id, body.content.replace("\r\n", "\n"), user.get("id") or user.get("email", ""))
    return _view(store, agent, course_id)


@router.delete("/{agent}", response_model=ConfigFile)
async def reset_config(agent: str, request: Request, course_id: str = Query("csc580"),
                       user: dict = Depends(current_user)) -> ConfigFile:
    """Throw away the course's edited copy and go back to the built-in file."""
    store = _checked(request, user, agent, course_id)
    store.delete(agent, course_id)
    return _view(store, agent, course_id)
