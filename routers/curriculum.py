"""
Curriculum Designer routes — INTERFACE_CONTRACT.md §458–554.

Stage B: LLM generation via LangGraph + Azure OpenAI.
Adds upload-material and upload-instructions endpoints for RAG context.
"""

from __future__ import annotations

import io
import json
import html
from datetime import datetime, timezone
from uuid import uuid4

import pypdf
from pydantic import BaseModel
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)

from auth import auth_enabled, current_user, owned_course, require_instructor

from models.files import (
    DeleteFileResponse,
    LabFile,
    LabFileListResponse,
    LabFileSummary,
    build_storage_key,
)
from models.curriculum import (
    ApproveRequest,
    CheckTyposResponse,
    FeedbackEntry,
    GenerateRequest,
    LabMaterial,
    RequestChangesRequest,
    STEP_NEEDS,
    STEPS,
    Rubric,
    StepRequest,
    UploadAckResponse,
    UploadInstructionsRequest,
)

from agents.critique import CritiqueAgent, CritiqueReport, critique_once
import config
from services import agent_config
from services.lab_ids import lab_key
from services.llm_models import SUPPORTED_MODELS, build_client_for_key

# Every route here needs a signed-in instructor (401 without one) while
# AUTH_MS_CLIENT_ID is set; `/health` and `/` in main.py stay open. Routes that
# need to know *which* instructor also depend on `current_user`.
router = APIRouter(
    prefix="/curriculum",
    tags=["curriculum"],
    dependencies=[Depends(require_instructor)],
)

#: Every lab belongs to a course, and a caller may only touch their own. The
#: default keeps older clients working while sign-in is off; with sign-in on, a
#: course the caller does not own is a 403.
CourseId = Query("csc580", description="The course this lab belongs to")


def _actor(user: dict, claimed: str | None = None) -> str:
    """Who to record as having done this — `uploaded_by`, `approved_by`, `requested_by`.

    The signed-in user's email when there is one: what the browser sends about
    itself is not evidence. Falls back to the claim only with sign-in off.
    """
    if auth_enabled():
        return user["email"]
    return claimed or user.get("email", "")


# ── Error helpers ─────────────────────────────────────────────────────────────

def _not_found(lab_id: str) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "error": {
                "code": "LAB_NOT_FOUND",
                "message": f"No lab with id '{lab_id}'",
                "agent": "curriculum-designer",
            }
        },
    )



async def _extract_pdf_text(file: UploadFile) -> str:
    data = await file.read()
    return _extract_pdf_text_from_bytes(data, file.filename or "uploaded.pdf")


def _extract_pdf_text_from_bytes(data: bytes, filename: str) -> str:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error": {
                    "code": "PDF_PARSE_ERROR",
                    "message": f"Could not parse PDF: {filename}",
                    "agent": "curriculum-designer",
                }
            },
        ) from exc
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n\n".join(pages).strip()
    if not text:
        raise HTTPException(
            status_code=422,
            detail={
                "error": {
                    "code": "PDF_NO_TEXT",
                    "message": (
                        f"PDF '{filename}' appears to be image-only or empty. "
                        "No text could be extracted."
                    ),
                    "agent": "curriculum-designer",
                }
            },
        )
    return text


# ── PDF export helpers ────────────────────────────────────────────────────────

MARKDOWN_EXTENSIONS = ["fenced_code", "tables", "sane_lists", "nl2br"]

PDF_EXPORT_CSS = """
@page {
  size: A4;
  margin: 20mm 16mm;
}
body {
  font-family: Helvetica, Arial, sans-serif;
  font-size: 11pt;
  color: #1f2328;
  line-height: 1.55;
}
h1 {
  font-size: 24pt;
  margin: 0 0 10pt 0;
  border-bottom: 1px solid #d0d7de;
  padding-bottom: 6pt;
}
h2 {
  font-size: 16pt;
  margin: 18pt 0 8pt 0;
}
h3 {
  font-size: 13pt;
  margin: 14pt 0 6pt 0;
}
p {
  margin: 0 0 8pt 0;
}
ul, ol {
  margin: 0 0 8pt 18pt;
}
li {
  margin: 0 0 4pt 0;
}
code {
  font-family: Courier, monospace;
  background: #f6f8fa;
}
pre {
  font-family: Courier, monospace;
  font-size: 10pt;
  background: #f6f8fa;
  border: 1px solid #d0d7de;
  padding: 8pt;
}
table {
  width: 100%;
  border-collapse: collapse;
  margin: 6pt 0 12pt 0;
}
th, td {
  border: 1px solid #d0d7de;
  padding: 6pt;
  text-align: left;
  vertical-align: top;
}
th {
  background: #f6f8fa;
}
hr {
  border: 0;
  border-top: 1px solid #d0d7de;
  margin: 12pt 0;
}
"""


def _safe_filename_component(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in value)
    return cleaned.strip("_") or "lab"


def _markdown_to_pdf_bytes(title: str, markdown_text: str) -> bytes:
    try:
        import markdown as md
        from xhtml2pdf import pisa
    except ModuleNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "code": "PDF_EXPORT_DEPENDENCY_MISSING",
                    "message": (
                        "PDF export requires 'markdown' and 'xhtml2pdf'. "
                        "Install dependencies and retry."
                    ),
                    "agent": "curriculum-designer",
                }
            },
        ) from exc

    body_html = md.markdown(markdown_text, extensions=MARKDOWN_EXTENSIONS)
    safe_title = html.escape(title)
    html_doc = f"""<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>{safe_title}</title>
    <style>{PDF_EXPORT_CSS}</style>
  </head>
  <body>{body_html}</body>
</html>
"""
    output = io.BytesIO()
    status = pisa.CreatePDF(html_doc, dest=output, encoding="utf-8")
    if status.err:
        raise HTTPException(
            status_code=500,
            detail={
                "error": {
                    "code": "PDF_EXPORT_FAILED",
                    "message": "Unable to render PDF from markdown content.",
                    "agent": "curriculum-designer",
                }
            },
        )
    return output.getvalue()


def _pdf_download_response(lab_id: str, kind: str, title: str, markdown_text: str) -> Response:
    safe_lab_id = _safe_filename_component(lab_id)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    filename = f"{safe_lab_id}_{kind}_{stamp}.pdf"
    return Response(
        content=_markdown_to_pdf_bytes(title=title, markdown_text=markdown_text),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _lab_export_markdown(material: LabMaterial) -> str:
    objective_lines = [f"- {objective}" for objective in material.learning_objectives]
    return "\n".join(
        [
            f"# {material.title}",
            "",
            "## Metadata",
            f"- **Lab ID:** `{material.lab_id}`",
            f"- **Course ID:** `{material.course_id}`",
            f"- **Version:** `{material.version}`",
            f"- **Difficulty:** `{material.difficulty}`",
            f"- **Estimated Duration:** `{material.estimated_duration_min}` minutes",
            "",
            "## Learning Objectives",
            *objective_lines,
            "",
            "## Lab Spec",
            material.spec_markdown,
        ]
    )


def _quiz_export_markdown(material: LabMaterial) -> str:
    lines = [
        f"# Quiz - {material.title}",
        "",
        "## Metadata",
        f"- **Lab ID:** `{material.lab_id}`",
        f"- **Version:** `{material.version}`",
        "",
    ]
    for question in material.quiz:
        lines.extend(
            [
                f"## {question.id}",
                f"- **Type:** `{question.type}`",
                f"- **Difficulty:** `{question.difficulty}`",
                f"- **Points:** `{question.rubric_points}`",
                (
                    f"- **Learning Objective:** `{question.learning_objective_ref}`"
                    if question.learning_objective_ref
                    else "- **Learning Objective:** _Not specified_"
                ),
                "",
                "### Question",
                question.question,
                "",
                "### Expected Answer",
                question.expected_answer,
                "",
            ]
        )
    return "\n".join(lines)


def _rubric_export_markdown(material: LabMaterial) -> str:
    rubric = material.rubric
    lines = [
        f"# Rubric - {material.title}",
        "",
        "## Metadata",
        f"- **Lab ID:** `{material.lab_id}`",
        f"- **Version:** `{material.version}`",
        "",
        "## Component Weights",
        "| Component | Weight |",
        "| --- | ---: |",
        f"| Code | {rubric.code_weight * 100:.0f}% |",
        f"| Report | {rubric.report_weight * 100:.0f}% |",
        f"| Manual | {rubric.manual_weight * 100:.0f}% |",
        "",
        "## Criteria",
    ]
    for idx, criterion in enumerate(rubric.criteria, start=1):
        lines.extend(
            [
                f"### {idx}. {criterion.name}",
                f"- **Weight:** {criterion.weight * 100:.0f}%",
                criterion.description,
                "",
            ]
        )
    return "\n".join(lines)


def _get_lab_or_404(request: Request, lab_id: str, course_id: str | None = None) -> LabMaterial:
    material = request.app.state.store.get(lab_id, course_id)
    if material is None:
        raise _not_found(lab_id)
    return material


def _owned_lab(request: Request, user: dict, lab_id: str, course_id: str) -> LabMaterial:
    """The lab, once the caller is known to own the course it is in."""
    owned_course(request, user, course_id)
    _use_course_files(request, course_id)
    return _get_lab_or_404(request, lab_id, course_id)


def _use_course_files(request: Request, course_id: str) -> None:
    """Apply the course's edited agent files to the prompts built during this request."""
    store = getattr(request.app.state, "config_store", None)
    if store is None:
        return
    saved = {agent: store.get(agent, course_id) for agent in agent_config.AGENTS}
    agent_config.activate({agent: doc["value"] for agent, doc in saved.items() if doc})


def _uploaded_text(request: Request, lab_id: str, course_id: str) -> str | None:
    """Text of the files uploaded for a lab that has not been generated yet."""
    return request.app.state.file_store.merged_text(lab_id, course_id) or None


def _export_material_pdf(material: LabMaterial, kind: str) -> Response:
    if kind == "lab":
        title = f"Lab Spec - {material.title}"
        markdown_text = _lab_export_markdown(material)
    elif kind == "quiz":
        title = f"Quiz - {material.title}"
        markdown_text = _quiz_export_markdown(material)
    elif kind == "rubric":
        title = f"Rubric - {material.title}"
        markdown_text = _rubric_export_markdown(material)
    else:
        raise ValueError(f"Unsupported export kind: {kind}")

    return _pdf_download_response(
        lab_id=material.lab_id,
        kind=kind,
        title=title,
        markdown_text=markdown_text,
    )
def _collect_uploaded_files(
    file: UploadFile | None = None,
    files: list[UploadFile] | None = None,
) -> list[UploadFile]:
    collected: list[UploadFile] = []
    if file and file.filename:
        collected.append(file)
    if files:
        collected.extend(f for f in files if f and f.filename)
    return collected


async def _extract_and_merge_pdf_text(files: list[UploadFile]) -> str:
    sections: list[str] = []
    for i, uploaded in enumerate(files, start=1):
        text = await _extract_pdf_text(uploaded)
        filename = uploaded.filename or f"document_{i}.pdf"
        sections.append(f"[Document {i}: {filename}]\n{text}")
    return "\n\n" + ("-" * 64 + "\n\n").join(sections)


async def _persist_uploaded_files(
    request: Request,
    uploaded_files: list[UploadFile],
    lab_id: str,
    course_id: str,
    uploaded_by: str | None = None,
    kind: str = "material",
    share_with_students: bool = False,
) -> list[LabFile]:
    """Record each upload in `lab_files` and return the stored documents.

    The bytes are not written here — `storage_key` points at the shared file
    storage (task 3), which owns them. What we keep is the metadata and the
    extracted text, so re-generation never has to re-parse a PDF.
    """
    file_store = request.app.state.file_store
    now = datetime.now(timezone.utc)
    stored: list[LabFile] = []

    for i, uploaded in enumerate(uploaded_files, start=1):
        data = await uploaded.read()
        filename = uploaded.filename or f"document_{i}.pdf"
        text = _extract_pdf_text_from_bytes(data, filename)

        file_id = str(uuid4())
        record = LabFile(
            file_id=file_id,
            lab_id=lab_id,
            course_id=course_id,
            filename=filename,
            content_type=uploaded.content_type or "application/pdf",
            size_bytes=len(data),
            kind=kind,
            share_with_students=share_with_students,
            uploaded_by=uploaded_by,
            uploaded_at=now,
            storage_key=build_storage_key(course_id, lab_id, file_id, filename),
            extracted_text=text,
            char_count=len(text),
        )
        file_store.add(record)
        stored.append(record)

    return stored


# ── LLM selection ─────────────────────────────────────────────────────────────

def _bad_llm_request(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail={"error": {"code": code, "message": message, "agent": "curriculum-designer"}},
    )


def _llm_for(request: Request):
    """The model client for this request.

    With an `X-LLM-API-Key` header the call uses the teacher's own key and the
    model named in `X-LLM-Model`. The key lives only for this request: it is
    never stored or logged. Without one, the server's default client is used.
    """
    api_key = (request.headers.get("X-LLM-API-Key") or "").strip()
    if not api_key:
        return request.app.state.llm_client
    model_id = (request.headers.get("X-LLM-Model") or "").strip()
    if not model_id:
        raise _bad_llm_request(
            "MODEL_REQUIRED", "X-LLM-Model is required when X-LLM-API-Key is sent."
        )
    if model_id not in SUPPORTED_MODELS:
        raise _bad_llm_request(
            "UNSUPPORTED_MODEL",
            f"Unsupported model '{model_id}'. See GET /curriculum/models.",
        )
    return build_client_for_key(model_id, api_key)


@router.get("/models")
async def list_models() -> dict:
    """Models a teacher can pick when supplying their own API key."""
    return {
        "models": [
            {"id": m.id, "vendor": m.vendor, "name": m.name}
            for m in SUPPORTED_MODELS.values()
        ]
    }


# ── Graph invocation helper ───────────────────────────────────────────────────

async def _run_graph(
    request: Request,
    req: GenerateRequest,
    material_content: str | None,
    agent_instructions: str | None,
    feedback: str | None,
    existing_spec: str | None,
    material_weight: str = "balanced",
) -> dict:
    graph = request.app.state.generation_graph
    llm_client = _llm_for(request)
    initial_state = {
        "request": req,
        "material_content": material_content,
        "agent_instructions": agent_instructions,
        "feedback": feedback,
        "spec_markdown": existing_spec,
        "quiz": None,
        "rubric": None,
        "self_review_notes": [],
        "retry_count": 0,
        "llm_client": llm_client,
        "material_weight": material_weight,
    }
    return await graph.ainvoke(initial_state)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/generate", response_model=LabMaterial)
async def generate(
    req: GenerateRequest, request: Request, user: dict = Depends(current_user),
) -> LabMaterial:
    """Generate a new lab from learning objectives.

    If a lab already exists with this lab_id, any previously uploaded
    material_content and agent_instructions are preserved and used as
    LLM context. The spec/quiz/rubric are fully regenerated.
    """
    store = request.app.state.store
    owned_course(request, user, req.course_id)
    _use_course_files(request, req.course_id)

    # Preserve RAG context from a prior upload on the same lab_id
    existing = store.get(req.lab_id, req.course_id)
    material_content = existing.material_content if existing else _uploaded_text(request, req.lab_id, req.course_id)
    agent_instructions = existing.agent_instructions if existing else None

    now = datetime.now(timezone.utc)
    final_state = await _run_graph(
        request, req,
        material_content=material_content,
        agent_instructions=agent_instructions,
        feedback=None,
        existing_spec=None,
        material_weight=req.material_weight,
    )

    material = LabMaterial(
        lab_id=req.lab_id,
        course_id=req.course_id,
        title=req.title,
        spec_markdown=final_state["spec_markdown"],
        quiz=final_state["quiz"],
        rubric=final_state["rubric"],
        learning_objectives=req.learning_objectives,
        difficulty=req.difficulty,
        estimated_duration_min=req.estimated_duration_min,
        material_content=material_content,
        agent_instructions=agent_instructions,
        material_weight=req.material_weight,
        approval_status="pending",
        version=1,
        generated_at=now,
        last_updated=now,
    )
    store.put(material)
    return material


@router.post("/generate-with-material", response_model=LabMaterial)
async def generate_with_material(
    request: Request,
    lab_id: str = Form(...),
    title: str = Form(...),
    learning_objectives: str = Form(...),  # JSON-encoded list e.g. '["obj1","obj2"]'
    difficulty: str = Form("intermediate"),
    estimated_duration_min: int = Form(90),
    instructor_id: str = Form(...),
    course_id: str = Form("csc580"),
    file: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    user: dict = Depends(current_user),
) -> LabMaterial:
    """One-shot endpoint: upload one or more PDFs + form fields → generate LabMaterial.

    If no PDF is uploaded, any previously stored material_content for this lab_id is preserved.
    learning_objectives must be a JSON-encoded list string.
    """
    store = request.app.state.store
    owned_course(request, user, course_id)
    _use_course_files(request, course_id)

    # Extract PDF text if one or more files were uploaded
    material_content: str | None = None
    uploaded_files = _collect_uploaded_files(file=file, files=files)
    if uploaded_files:
        await _persist_uploaded_files(
            request,
            uploaded_files,
            lab_id=lab_id,
            course_id=course_id,
            uploaded_by=_actor(user, instructor_id),
            kind="material",
        )
        material_content = request.app.state.file_store.merged_text(lab_id, course_id)

    # Preserve existing context when no new PDF is provided
    existing = store.get(lab_id, course_id)
    if material_content is None and existing:
        material_content = existing.material_content
    agent_instructions = existing.agent_instructions if existing else None

    # Parse learning objectives — accept JSON list or newline-separated plain text
    try:
        objectives: list[str] = json.loads(learning_objectives)
    except (json.JSONDecodeError, ValueError):
        objectives = [o.strip() for o in learning_objectives.splitlines() if o.strip()]

    req = GenerateRequest(
        lab_id=lab_id,
        course_id=course_id,
        title=title,
        learning_objectives=objectives,
        difficulty=difficulty,
        estimated_duration_min=estimated_duration_min,
        instructor_id=instructor_id,
    )

    now = datetime.now(timezone.utc)
    final_state = await _run_graph(
        request, req,
        material_content=material_content,
        agent_instructions=agent_instructions,
        feedback=None,
        existing_spec=None,
    )

    material = LabMaterial(
        lab_id=lab_id,
        course_id=course_id,
        title=title,
        spec_markdown=final_state["spec_markdown"],
        quiz=final_state["quiz"],
        rubric=final_state["rubric"],
        learning_objectives=objectives,
        difficulty=difficulty,
        estimated_duration_min=estimated_duration_min,
        material_content=material_content,
        agent_instructions=agent_instructions,
        approval_status="pending",
        version=1,
        generated_at=now,
        last_updated=now,
    )
    store.put(material)
    return material


@router.get("/{lab_id}", response_model=LabMaterial)
async def get_lab(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabMaterial:
    return _owned_lab(request, user, lab_id, course_id)


@router.get("/{lab_id}/key")
async def get_lab_key(
    lab_id: str, request: Request, course_id: str = CourseId, user: dict = Depends(current_user),
) -> dict[str, str]:
    """The key students enter to open this lab. See `routers/student.py`."""
    _owned_lab(request, user, lab_id, course_id)
    system = getattr(request.app.state, "system_store", None)
    return lab_key(course_id, lab_id, system.get_course(course_id) if system else None)


@router.get("/{lab_id}/export/lab.pdf")
async def export_lab_pdf(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> Response:
    return _export_material_pdf(_owned_lab(request, user, lab_id, course_id), kind="lab")


@router.get("/{lab_id}/export/quiz.pdf")
async def export_quiz_pdf(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> Response:
    return _export_material_pdf(_owned_lab(request, user, lab_id, course_id), kind="quiz")


@router.get("/{lab_id}/export/rubric.pdf")
async def export_rubric_pdf(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> Response:
    return _export_material_pdf(_owned_lab(request, user, lab_id, course_id), kind="rubric")


@router.post("/{lab_id}/upload-material", response_model=UploadAckResponse)
async def upload_material(
    lab_id: str,
    request: Request,
    file: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    share_with_students: bool = Form(False),
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> UploadAckResponse:
    """Upload PDFs to use as RAG context for generation.

    With `share_with_students` the files are lecture material: students who open the lab with its
    key can read their text (`POST /student/materials`). Without it only the instructor and the
    agents see them.

    Works before the lab is generated, which is the usual order: the files are kept against
    the lab id and the first generation reads them. Once the lab exists, its
    material_content is updated here and used by later generations.
    """
    store = request.app.state.store
    owned_course(request, user, course_id)
    material = store.get(lab_id, course_id)

    uploaded_files = _collect_uploaded_files(file=file, files=files)
    if not uploaded_files:
        raise HTTPException(
            status_code=422,
            detail={
                "error": {
                    "code": "FILES_REQUIRED",
                    "message": "At least one PDF file is required.",
                    "agent": "curriculum-designer",
                }
            },
        )

    await _persist_uploaded_files(
        request,
        uploaded_files,
        lab_id=lab_id,
        course_id=course_id,
        uploaded_by=_actor(user),
        kind="material",
        share_with_students=share_with_students,
    )

    # material_content is derived: every "material" file attached to this lab,
    # in upload order. Rebuilding it here keeps it correct after a delete too.
    merged_text = request.app.state.file_store.merged_text(lab_id, course_id)
    if material is not None:
        material.material_content = merged_text
        material.last_updated = datetime.now(timezone.utc)
        store.put(material)

    return UploadAckResponse(
        lab_id=lab_id,
        field="material_content",
        chars_stored=len(merged_text),
        message=f"{len(uploaded_files)} PDF(s) extracted and stored. "
                + ("Re-generate to apply." if material is not None else "They will be used when you generate the lab."),
    )


@router.post("/{lab_id}/upload-instructions", response_model=UploadAckResponse)
async def upload_instructions(
    lab_id: str,
    body: UploadInstructionsRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> UploadAckResponse:
    """Store freeform instructor instructions used as additional LLM context."""
    store = request.app.state.store
    material = _owned_lab(request, user, lab_id, course_id)

    material.agent_instructions = body.instructions
    material.last_updated = datetime.now(timezone.utc)
    store.put(material)

    return UploadAckResponse(
        lab_id=lab_id,
        field="agent_instructions",
        chars_stored=len(body.instructions),
        message="Agent instructions stored. Re-generate to apply.",
    )


@router.get("/{lab_id}/files", response_model=LabFileListResponse)
async def list_files(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabFileListResponse:
    """Files attached to this lab — what the instructor UI lists.

    Metadata only: the extracted text can be megabytes and no caller needs it.
    """
    owned_course(request, user, course_id)
    files = request.app.state.file_store.list_for_lab(lab_id, course_id)
    if not files:
        # A lab that has neither been generated nor been given files does not exist.
        _get_lab_or_404(request, lab_id, course_id)

    return LabFileListResponse(
        lab_id=lab_id,
        course_id=course_id,
        files=[LabFileSummary.from_file(f) for f in files],
        total_chars=sum(f.char_count for f in files),
    )


class SharingRequest(BaseModel):
    share_with_students: bool


@router.put("/{lab_id}/files/{file_id}/sharing", response_model=LabFileSummary)
async def set_file_sharing(
    lab_id: str,
    file_id: str,
    body: SharingRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabFileSummary:
    """Share a file with the students of this lab as lecture material, or stop sharing it."""
    owned_course(request, user, course_id)
    file_store = request.app.state.file_store
    existing = file_store.get(file_id)
    if existing is None or existing.lab_id != lab_id or existing.course_id != course_id:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "FILE_NOT_FOUND", "message": f"No file '{file_id}' on lab '{lab_id}'",
                              "agent": "curriculum-designer"}},
        )
    existing.share_with_students = body.share_with_students
    file_store.add(existing)
    return LabFileSummary.from_file(existing)


@router.delete("/{lab_id}/files/{file_id}", response_model=DeleteFileResponse)
async def delete_file(
    lab_id: str,
    file_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> DeleteFileResponse:
    """Detach a file and rebuild material_content from what is left."""
    store = request.app.state.store
    file_store = request.app.state.file_store
    owned_course(request, user, course_id)
    material = store.get(lab_id, course_id)

    existing = file_store.get(file_id)
    if existing is None or existing.lab_id != lab_id or existing.course_id != course_id:
        raise HTTPException(
            status_code=404,
            detail={
                "error": {
                    "code": "FILE_NOT_FOUND",
                    "message": f"No file '{file_id}' on lab '{lab_id}'",
                    "agent": "curriculum-designer",
                }
            },
        )

    file_store.delete(file_id)

    if material is not None:
        material.material_content = file_store.merged_text(lab_id, course_id) or None
        material.last_updated = datetime.now(timezone.utc)
        store.put(material)

    return DeleteFileResponse(
        file_id=file_id,
        deleted=True,
        message=f"'{existing.filename}' removed. Re-generate to apply.",
    )


@router.post("/{lab_id}/approve", response_model=LabMaterial)
async def approve(
    lab_id: str,
    body: ApproveRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabMaterial:
    store = request.app.state.store
    material = _owned_lab(request, user, lab_id, course_id)

    material.approval_status = "approved"
    material.spec_status = material.quiz_status = material.rubric_status = "approved"
    material.approved_by = _actor(user, body.approved_by)
    material.approval_notes = body.notes
    material.last_updated = datetime.now(timezone.utc)
    store.put(material)
    return material


@router.post("/{lab_id}/request-changes", response_model=LabMaterial)
async def request_changes(
    lab_id: str,
    body: RequestChangesRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabMaterial:
    """Record instructor feedback and regenerate quiz + rubric.

    The spec is preserved (spec-skip pattern in spec_generator_node).
    Only the quiz and rubric are regenerated with the feedback injected.
    """
    store = request.app.state.store
    material = _owned_lab(request, user, lab_id, course_id)
    requested_by = _actor(user, body.requested_by)

    now = datetime.now(timezone.utc)

    # Reconstruct a GenerateRequest from the stored material
    req = GenerateRequest(
        lab_id=material.lab_id,
        course_id=material.course_id,
        title=material.title,
        learning_objectives=material.learning_objectives,
        difficulty=material.difficulty,
        estimated_duration_min=material.estimated_duration_min,
        instructor_id=requested_by,
    )

    final_state = await _run_graph(
        request, req,
        material_content=material.material_content,
        agent_instructions=material.agent_instructions,
        feedback=body.feedback,
        existing_spec=material.spec_markdown,   # spec preserved; quiz/rubric regenerated
        material_weight=material.material_weight,
    )

    new_version = material.version + 1
    material.quiz = final_state["quiz"]
    material.rubric = final_state["rubric"]
    material.version = new_version
    material.approval_status = "needs_changes"
    material.quiz_status = material.rubric_status = "pending"
    material.approved_by = None
    material.approval_notes = None
    material.last_updated = now
    material.feedback_history.append(
        FeedbackEntry(
            feedback=body.feedback,
            requested_by=requested_by,
            requested_at=now,
            resulting_version=new_version,
        )
    )
    store.put(material)
    return material


# ── Step-by-step generation ───────────────────────────────────────────────────
#
# The rubric grades the lab, so it is written from the spec and reviewed with it; the
# quiz is written from the approved spec:
#   POST /generate-spec                    -> spec only
#   POST /{lab_id}/steps/spec/generate     -> regenerate the spec (with feedback)
#   POST /{lab_id}/steps/rubric/generate   -> (re)generate the rubric from the spec
#   POST /{lab_id}/steps/spec/approve      -> unlocks the quiz
#   POST /{lab_id}/steps/rubric/approve    -> needs the spec approved
#   POST /{lab_id}/steps/quiz/generate     -> (re)generate the quiz
#   POST /{lab_id}/steps/quiz/approve      -> the lab is approved once all three are
# Changing the spec puts the rubric and quiz back to "pending".

def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={"error": {"code": code, "message": message, "agent": "curriculum-designer"}},
    )


def _check_step(step: str) -> None:
    if step not in STEPS:
        raise HTTPException(
            status_code=404,
            detail={"error": {"code": "UNKNOWN_STEP",
                              "message": f"Unknown step '{step}'. Use one of: {', '.join(STEPS)}.",
                              "agent": "curriculum-designer"}},
        )


def _status_of(material: LabMaterial, step: str) -> str:
    return getattr(material, f"{step}_status")


def _reset_after(material: LabMaterial, step: str) -> None:
    """A changed step makes the steps written from it stale: they have to be looked at again."""
    for later, needs in STEP_NEEDS.items():
        if step in needs:
            setattr(material, f"{later}_status", "pending")


def _refresh_overall(material: LabMaterial, approved_by: str | None = None, notes: str | None = None) -> None:
    if all(_status_of(material, s) == "approved" for s in STEPS):
        material.approval_status = "approved"
        material.approved_by = approved_by
        material.approval_notes = notes
    else:
        material.approval_status = "pending"
        material.approved_by = None
        material.approval_notes = None


class StepResult(LabMaterial):
    """A lab as returned by a generation step, with what the critique agent did.

    `critique` is part of the response only: it is not stored with the lab.
    """

    critique: CritiqueReport | None = None


def _critique_wanted(requested: bool | None) -> bool:
    return config.settings.critique_enabled if requested is None else requested


def _critique_inputs(material: LabMaterial, **under_review) -> dict:
    return dict(
        objectives=material.learning_objectives,
        difficulty=material.difficulty,
        duration_min=material.estimated_duration_min,
        material_weight=material.material_weight,
        material_content=material.material_content,
        agent_instructions=material.agent_instructions,
        **{"spec_markdown": material.spec_markdown, **under_review},
    )


async def _critique_step(llm, material: LabMaterial, step: str) -> CritiqueReport:
    """Have the critique agent review the freshly written `step`, rewriting it once if asked."""
    agent = CritiqueAgent(llm)
    if step == "spec":
        async def rewrite(draft: str, feedback: str) -> str:
            return await llm.generate_spec(
                title=material.title,
                objectives=material.learning_objectives,
                difficulty=material.difficulty,
                duration_min=material.estimated_duration_min,
                material_content=material.material_content,
                agent_instructions=material.agent_instructions,
                material_weight=material.material_weight,
                feedback=feedback,
                previous_spec=draft,
            )

        material.spec_markdown, report = await critique_once(
            agent, "spec", material.spec_markdown,
            lambda draft: _critique_inputs(material, spec_markdown=draft), rewrite,
        )
    elif step == "quiz":
        async def rewrite(draft, feedback: str):
            return await llm.generate_quiz(
                spec_markdown=material.spec_markdown,
                objectives=material.learning_objectives,
                material_content=material.material_content,
                agent_instructions=material.agent_instructions,
                feedback=f"{feedback}\n\nThe quiz to revise:\n{_as_json(draft)}",
            )

        material.quiz, report = await critique_once(
            agent, "quiz", material.quiz,
            lambda draft: _critique_inputs(material, quiz=draft), rewrite,
        )
    else:
        async def rewrite(draft, feedback: str):
            return await llm.generate_rubric(
                spec_markdown=material.spec_markdown,
                feedback=f"{feedback}\n\nThe rubric to revise:\n{_as_json(draft)}",
            )

        material.rubric, report = await critique_once(
            agent, "rubric", material.rubric,
            lambda draft: _critique_inputs(material, rubric=draft), rewrite,
        )
    return report


def _as_json(work) -> str:
    if isinstance(work, list):
        return json.dumps([item.model_dump() for item in work], indent=2)
    return json.dumps(work.model_dump(), indent=2)


@router.post("/generate-spec", response_model=StepResult)
async def generate_spec_only(
    req: GenerateRequest, request: Request, user: dict = Depends(current_user),
) -> StepResult:
    """Start a lab step by step: generate only the spec and wait for the instructor.

    Uploaded material and instructions on an existing lab_id are used as context, as in /generate.
    """
    store = request.app.state.store
    owned_course(request, user, req.course_id)
    _use_course_files(request, req.course_id)
    existing = store.get(req.lab_id, req.course_id)
    material_content = existing.material_content if existing else _uploaded_text(request, req.lab_id, req.course_id)
    agent_instructions = existing.agent_instructions if existing else None

    llm = _llm_for(request)
    spec = await llm.generate_spec(
        title=req.title,
        objectives=req.learning_objectives,
        difficulty=req.difficulty,
        duration_min=req.estimated_duration_min,
        material_content=material_content,
        agent_instructions=agent_instructions,
        material_weight=req.material_weight,
    )
    now = datetime.now(timezone.utc)
    material = LabMaterial(
        lab_id=req.lab_id,
        course_id=req.course_id,
        title=req.title,
        spec_markdown=spec,
        quiz=[],
        rubric=Rubric(criteria=[]),
        learning_objectives=req.learning_objectives,
        difficulty=req.difficulty,
        estimated_duration_min=req.estimated_duration_min,
        material_content=material_content,
        agent_instructions=agent_instructions,
        material_weight=req.material_weight,
        approval_status="pending",
        version=1,
        generated_at=now,
        last_updated=now,
    )
    report = await _critique_step(llm, material, "spec") if _critique_wanted(req.critique) else None
    store.put(material)
    return StepResult(**material.model_dump(), critique=report)


@router.post("/{lab_id}/steps/{step}/generate", response_model=StepResult)
async def generate_step(
    lab_id: str,
    step: str,
    body: StepRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> StepResult:
    """Generate or regenerate one step, optionally addressing instructor feedback.

    The quiz needs an approved spec; the rubric only needs the spec to exist. Without
    instructor feedback, the critique agent reviews the result once before it is returned.
    """
    _check_step(step)
    store = request.app.state.store
    material = _owned_lab(request, user, lab_id, course_id)
    if step == "quiz" and material.spec_status != "approved":
        raise _conflict("STEP_NOT_READY", "Approve the spec before generating the quiz.")
    if step == "rubric" and not material.spec_markdown:
        raise _conflict("STEP_NOT_READY", "Generate the spec before the rubric.")

    feedback = (body.feedback or "").strip() or None
    llm = _llm_for(request)
    if step == "spec":
        material.spec_markdown = await llm.generate_spec(
            title=material.title,
            objectives=material.learning_objectives,
            difficulty=material.difficulty,
            duration_min=material.estimated_duration_min,
            material_content=material.material_content,
            agent_instructions=material.agent_instructions,
            material_weight=material.material_weight,
            feedback=feedback,
            previous_spec=material.spec_markdown,
        )
    elif step == "quiz":
        quiz_args = dict(
            spec_markdown=material.spec_markdown,
            objectives=material.learning_objectives,
            material_content=material.material_content,
            agent_instructions=material.agent_instructions,
        )
        material.quiz = await llm.generate_quiz(**quiz_args, feedback=feedback)
        if body.self_review:
            # The reflection pattern, once: review the quiz against the approved spec and, if
            # the review found problems, write it again with those problems as feedback.
            notes = await llm.self_review(
                spec_markdown=material.spec_markdown,
                quiz=material.quiz,
                rubric=Rubric(criteria=[]),
                objectives=material.learning_objectives,
            )
            if notes:
                review = "Fix these problems found by a self-review:\n" + "\n".join(notes)
                material.quiz = await llm.generate_quiz(
                    **quiz_args, feedback=f"{feedback}\n{review}" if feedback else review,
                )
    else:
        material.rubric = await llm.generate_rubric(
            spec_markdown=material.spec_markdown,
            feedback=feedback,
        )

    # One reflection only, and never over the top of a change the instructor asked for:
    # then the instructor is the reviewer.
    report = None
    if feedback is None and not (step == "quiz" and body.self_review) and _critique_wanted(body.critique):
        report = await _critique_step(llm, material, step)

    now = datetime.now(timezone.utc)
    setattr(material, f"{step}_status", "needs_changes" if feedback else "pending")
    _reset_after(material, step)
    _refresh_overall(material)
    if feedback:
        material.version += 1
        material.feedback_history.append(
            FeedbackEntry(
                feedback=feedback,
                requested_by=_actor(user, body.requested_by),
                requested_at=now,
                resulting_version=material.version,
                step=step,
            )
        )
    material.last_updated = now
    store.put(material)
    return StepResult(**material.model_dump(), critique=report)


@router.post("/{lab_id}/steps/{step}/approve", response_model=LabMaterial)
async def approve_step(
    lab_id: str,
    step: str,
    body: ApproveRequest,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> LabMaterial:
    """Approve one step. When all three are approved the lab itself is approved."""
    _check_step(step)
    store = request.app.state.store
    material = _owned_lab(request, user, lab_id, course_id)
    for earlier in STEP_NEEDS[step]:
        if _status_of(material, earlier) != "approved":
            raise _conflict("STEP_NOT_READY", f"Approve the {earlier} first.")
    if step == "quiz" and not material.quiz:
        raise _conflict("STEP_NOT_GENERATED", "There is no quiz to approve yet.")
    if step == "rubric" and not material.rubric.criteria:
        raise _conflict("STEP_NOT_GENERATED", "There is no rubric to approve yet.")

    setattr(material, f"{step}_status", "approved")
    _refresh_overall(material, approved_by=_actor(user, body.approved_by), notes=body.notes)
    material.last_updated = datetime.now(timezone.utc)
    store.put(material)
    return material


@router.post("/{lab_id}/check-typos", response_model=CheckTyposResponse)
async def check_typos(
    lab_id: str,
    request: Request,
    course_id: str = CourseId,
    user: dict = Depends(current_user),
) -> CheckTyposResponse:
    """Run LLM proofreading across spec, quiz, and rubric."""
    material = _owned_lab(request, user, lab_id, course_id)

    llm = _llm_for(request)
    issues = await llm.check_typos(
        spec_markdown=material.spec_markdown,
        quiz=material.quiz,
        rubric=material.rubric,
    )
    return CheckTyposResponse(issues_found=len(issues), issues=issues)
